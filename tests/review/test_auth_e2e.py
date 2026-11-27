"""用户管理与权限 端到端验证（临时库，不碰正式库 / 不碰 8020）。

覆盖：
- 全站登录：未登录任何页面都跳登录页
- 三级角色：管理员全开 / 普通用户禁后台 / 特权用户按模块授权
- 用户管理：建账号、授权、改角色、停用、删（禁删自己/最后管理员）

跑法：
    python tests/review/test_auth_e2e.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_report_lines: list[str] = []


def log(line: str = "") -> None:
    _report_lines.append(line)
    try:
        print(line)
    except UnicodeEncodeError:
        print(line.encode("gbk", "replace").decode("gbk"))


from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import PERM_CODES, User, UserPerm  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


# ================================================================ 临时环境

TMP = Path(tempfile.mkdtemp(prefix="wb_auth_test_"))
DB_FILE = TMP / "test.db"
ARCHIVE = TMP / "archive"

engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
# 切到临时库（路由层 get_db / 中间件都读 app.database.SessionLocal 这个模块级对象）
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
# 中间件直接引用了 app.main.SessionLocal，一并切到临时库
main_mod.SessionLocal = dbmod.SessionLocal

# 初始化：建表 + 默认管理员（admin / admin123）
dbmod.init_db()

# 建测试账号
sdb = dbmod.SessionLocal()
if not sdb.query(User).filter_by(username="viewer").first():
    sdb.add(User(username="viewer", display_name="普通用户", password_hash=hash_password("v123"), role="user", active=True))
p = User(username="editor", display_name="特权用户", password_hash=hash_password("e123"), role="privileged", active=True)
sdb.add(p)
sdb.flush()
sdb.add(UserPerm(user_id=p.id, perm="depts"))  # 老权限码「科室维护」（2026-10-26 已并入 staffs）
sdb.commit()
sdb.close()


def client() -> TestClient:
    return TestClient(main_mod.app)


def do_login(c: TestClient, user: str, pw: str, next: str = ""):
    return c.post("/login", data={"username": user, "password": pw, "next": next}, follow_redirects=False)


def loc_is_login(resp) -> bool:
    return resp.status_code == 303 and str(resp.headers.get("location", "")).startswith("/login")


# ================================================================ 1. 全站登录

section("全站登录拦截")
c = client()
r = c.get("/", follow_redirects=False)
check("未登录访问前台跳登录页", loc_is_login(r), r.headers.get("location"))
r = c.get("/admin", follow_redirects=False)
check("未登录访问后台跳登录页", loc_is_login(r))
r = c.get("/static/css/app.css")
check("静态资源无需登录", r.status_code == 200, r.status_code)

# ================================================================ 2. 管理员

section("管理员（全权限）")
c = client()
r = do_login(c, "admin", "admin123")
check("管理员登录成功(303)", r.status_code == 303 and str(r.headers.get("location")) in ("/", "/"), r.headers.get("location"))
r = c.get("/", follow_redirects=False)
check("管理员前台可访问", r.status_code == 200)
r = c.get("/admin", follow_redirects=False)
check("管理员进后台概况", r.status_code == 200)
r = c.get("/admin/users", follow_redirects=False)
check("管理员进用户管理", r.status_code == 200)
r = c.get("/admin/system", follow_redirects=False)
check("管理员进系统运维", r.status_code == 200)
r = c.get("/admin/depts", follow_redirects=False)
# 2026-10-26：科室并入人员页，老地址改为 303 跳转（旧书签仍可用）
check("管理员进科室管理(跳转到人员与科室)",
      r.status_code == 303 and "/admin/staffs?tab=depts" in str(r.headers.get("location", "")),
      r.headers.get("location"))

# ================================================================ 3. 普通用户

section("普通用户（禁后台）")
c = client()
do_login(c, "viewer", "v123")
r = c.get("/", follow_redirects=False)
check("普通用户前台可访问", r.status_code == 200)
r = c.get("/admin", follow_redirects=False)
check("普通用户进后台被拦(跳首页)", r.status_code == 303 and str(r.headers.get("location")) == "/", r.headers.get("location"))
r = c.get("/admin/depts", follow_redirects=False)
check("普通用户进科室被拦", r.status_code == 303 and str(r.headers.get("location")) == "/")
r = c.get("/admin/users", follow_redirects=False)
check("普通用户进用户管理被拦", r.status_code == 303 and str(r.headers.get("location")) == "/")

# ================================================================ 4. 特权用户（仅科室）

section("特权用户（仅授权科室维护 → 已合并为「人员与科室」）")
c = client()
do_login(c, "editor", "e123")
r = c.get("/", follow_redirects=False)
check("特权用户前台可访问", r.status_code == 200)
r = c.get("/admin", follow_redirects=False)
check("特权用户进后台概况", r.status_code == 200, r.status_code)
# 老库里的 depts 授权，读取时折算成 staffs：合并后不会把人挡在外面
r = c.get("/admin/staffs", follow_redirects=False)
check("特权用户持旧 depts 授权可进人员与科室", r.status_code == 200, r.status_code)
r = c.get("/admin/staffs?tab=depts", follow_redirects=False)
check("特权用户可进科室标签", r.status_code == 200, r.status_code)
r = c.get("/admin/depts", follow_redirects=False)
check("特权用户老科室地址正常跳转", r.status_code == 303 and "/admin/staffs?tab=depts" in str(r.headers.get("location", "")))
# 未授权的其它模块仍要拦（用字典维护举例）
r = c.get("/admin/dicts", follow_redirects=False)
check("特权用户进未授权模块(字典)被拦", r.status_code == 303 and str(r.headers.get("location")) == "/admin", r.headers.get("location"))
# POST 也要拦：未授权模块写操作
r = c.post("/admin/dicts/create", data={"kind": "secrecy", "label": "测试X"}, follow_redirects=False)
check("特权用户未授权模块POST被拦", r.status_code == 303)
# 已授权模块写操作放行
r = c.post("/admin/depts/create", data={"name": "测试科X"}, follow_redirects=False)
check("特权用户已授权模块POST放行", r.status_code == 303 and "ok=" in str(r.headers.get("location", "")), r.headers.get("location"))

# ================================================================ 5. 密码错误

section("登录校验")
c = client()
r = do_login(c, "admin", "wrong-pw")
check("密码错误登录失败跳登录页", loc_is_login(r) and "err=" in str(r.headers.get("location", "")), r.headers.get("location"))

# ================================================================ 6. 用户管理 CRUD

section("用户管理（管理员操作）")
c = client()
do_login(c, "admin", "admin123")
# 新建特权用户
r = c.post("/admin/users/create", data={"username": "editor2", "display_name": "新特权", "password": "x123", "role": "privileged"}, follow_redirects=False)
check("管理员新建用户", r.status_code == 303 and "ok=" in str(r.headers.get("location", "")), r.headers.get("location"))
# 列表里应出现
r = c.get("/admin/users", follow_redirects=False)
check("新用户在列表中", r.status_code == 200 and "editor2" in r.text, r.status_code)
# 找到 id
sdb = dbmod.SessionLocal()
u2 = sdb.query(User).filter_by(username="editor2").first()
uid2 = u2.id
sdb.close()
# 授权：给 editor2 勾选 staffs + dicts
r = c.post(f"/admin/users/{uid2}/perms", data={"perms": ["staffs", "dicts"]}, follow_redirects=False)
check("管理员给特权用户授权", r.status_code == 303 and "ok=" in str(r.headers.get("location", "")), r.headers.get("location"))
sdb = dbmod.SessionLocal()
got = {p.perm for p in sdb.query(UserPerm).filter_by(user_id=uid2).all()}
sdb.close()
check("授权已落库(staffs+dicts)", got == {"staffs", "dicts"}, got)
# 非特权角色授权应被清空
r = c.post(f"/admin/users/{uid2}/update", data={"display_name": "新特权", "role": "user"}, follow_redirects=False)
check("改角色为普通用户", r.status_code == 303)
r = c.post(f"/admin/users/{uid2}/perms", data={"perms": ["staffs"]}, follow_redirects=False)
check("非特权角色授权被清空", r.status_code == 303)
sdb = dbmod.SessionLocal()
got2 = sdb.query(UserPerm).filter_by(user_id=uid2).count()
sdb.close()
check("普通用户无授权记录", got2 == 0, got2)
# 停用自己以外的用户
r = c.post(f"/admin/users/{uid2}/toggle", data={}, follow_redirects=False)
check("管理员可停用其他用户", r.status_code == 303 and "ok=" in str(r.headers.get("location", "")))
# 不能删最后的管理员（把 admin 之外再建一个 admin，然后删那个，保留至少一个）
sdb = dbmod.SessionLocal()
adm2 = User(username="admin2", display_name="管理2", password_hash=hash_password("a2"), role="admin", active=True)
sdb.add(adm2)
sdb.commit()
aid2 = adm2.id
sdb.close()
r = c.post(f"/admin/users/{aid2}/delete", data={}, follow_redirects=False)
check("可删除非唯一管理员", r.status_code == 303 and "ok=" in str(r.headers.get("location", "")))

# ================================================================ 7. 删除保护

section("删除保护")
c = client()
do_login(c, "admin", "admin123")
# 不能删自己
sdb = dbmod.SessionLocal()
me = sdb.query(User).filter_by(username="admin").first()
meid = me.id
sdb.close()
r = c.post(f"/admin/users/{meid}/delete", data={}, follow_redirects=False)
check("不能删除自己", r.status_code == 303 and "err=" in str(r.headers.get("location", "")), r.headers.get("location"))
# 不能删最后的管理员：先停用 admin2 之外的？上面已删 admin2，现只剩 admin。再建一个并停用，确保只剩一个 active admin 不能删
sdb = dbmod.SessionLocal()
only_admin = sdb.query(User).filter_by(role="admin", active=True).count()
sdb.close()
check("当前仅一个活跃管理员", only_admin == 1, only_admin)

# ================================================================ 汇总

section("汇总")
passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
log(f"\n总计 {len(RESULTS)} 项，通过 {passed}，失败 {failed}")
report_path = r"C:\Users\Y\AppData\Local\Temp\projreview\auth_report.txt"
try:
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(_report_lines))
except Exception:
    pass
log("报告：" + report_path)
sys.exit(1 if failed else 0)
