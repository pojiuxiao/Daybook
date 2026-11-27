# -*- coding: utf-8 -*-
"""后台用户 ↔ 人员关联（临时库，不碰正式数据）。

覆盖：
1. 建号时选人员 → staff_id 落库、显示名自动取人员姓名
2. 同一人员不能绑第二个账号（拒绝且不建号）
3. 不关联人员也能建号（纯管理账号）
4. 列表页显示关联人员与科室；未关联显示提示
5. 新建页只列启用人员；已被占用的标注占用人
6. 编辑页连停用人员一起列（已绑定的停用人员仍能显示）；本人绑定的不被置灰
7. 编辑可换绑、可解除关联
8. 已绑定账号的人员不能删除（引导改用停用）；解除后可删
9. 迁移 m_0003 幂等：连跑两次不报错，且唯一索引真的建出来
10. 唯一索引兜底：直接插两条同 staff_id 报 IntegrityError
11. 派生属性 staff_name / dept 正确
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.models as models
from app.auth import hash_password
from app.migrations import m_0003_users_staff_id as m3

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_user_staff_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

# ---- 人员：两个启用（不同科室）、一个启用空闲、一个停用
for name, dept, role, active in [
    ("张三", "信息科", "handler", True),
    ("李四", "医务科", "supervisor", True),
    ("王五", "护理部", "handler", True),
    ("赵六", "已撤科室", "handler", False),
]:
    db.add(models.Staff(name=name, dept=dept, role=role, active=active))
db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("pw123456"), role="admin", active=True))
db.commit()
staff = {s.name: s for s in db.query(models.Staff).all()}
sid = lambda n: staff[n].id  # noqa: E731

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("管理员登录", r.status_code == 303, r.status_code)


def post(path, **data):
    """提交表单，返回 (status, location 里的 ok/err 文案)。"""
    r = client.post(path, data=data, follow_redirects=False)
    loc = r.headers.get("location", "")
    msg = ""
    for key in ("err=", "ok="):
        if key in loc:
            from urllib.parse import unquote_plus
            msg = unquote_plus(loc.split(key, 1)[1].split("&")[0])
            break
    return r.status_code, msg, loc


# ---- 1. 建号时关联人员，显示名留空 → 用人员姓名
code, msg, _ = post("/admin/users/create", username="zhangsan", display_name="",
                    password="pw123456", role="user", staff_id=str(sid("张三")))
db.expire_all()
u_zhang = db.query(models.User).filter_by(username="zhangsan").first()
check("建号带人员 → 303", code == 303, code)
check("staff_id 已落库", u_zhang is not None and u_zhang.staff_id == sid("张三"),
      getattr(u_zhang, "staff_id", None))
check("显示名自动取人员姓名", u_zhang.display_name == "张三", u_zhang.display_name)
check("创建提示里点名人员", "张三" in msg, msg)

# 显示名自己填了就不覆盖
post("/admin/users/create", username="lisi", display_name="李医生",
     password="pw123456", role="privileged", staff_id=str(sid("李四")))
db.expire_all()
u_li = db.query(models.User).filter_by(username="lisi").first()
check("显示名填了就用填的", u_li.display_name == "李医生", u_li.display_name)

# ---- 2. 同一人员不能绑第二个账号
code, msg, _ = post("/admin/users/create", username="zhangsan2", display_name="",
                    password="pw123456", role="user", staff_id=str(sid("张三")))
db.expire_all()
check("重复占同一人 → 拒绝（err）", code == 303 and "err=" in _, f"{code} {msg}")
check("拒绝提示说明一人一号", "一个人只能绑一个账号" in msg or "已关联账号" in msg, msg)
check("被拒的账号没有建出来", db.query(models.User).filter_by(username="zhangsan2").first() is None)

# ---- 3. 不关联人员也能建号
code, msg, loc = post("/admin/users/create", username="ops", display_name="运维账号",
                      password="pw123456", role="admin", staff_id="")
db.expire_all()
u_ops = db.query(models.User).filter_by(username="ops").first()
check("不关联人员可建号", u_ops is not None and u_ops.staff_id is None,
      getattr(u_ops, "staff_id", None))

# 非法 staff_id（不存在的人）
code, msg, loc = post("/admin/users/create", username="ghost", display_name="",
                      password="pw123456", role="user", staff_id="99999")
db.expire_all()
check("不存在的人员 → 拒绝", "人员不存在" in msg, msg)
check("非法人员时不建号", db.query(models.User).filter_by(username="ghost").first() is None)

# ---- 4. 列表页
html = client.get("/admin/users").text
check("列表有「关联人员」列", "关联人员" in html)
check("列表显示人员与科室", "张三" in html and "信息科" in html)
check("未关联的标出来", "未关联" in html)

# ---- 5. 新建页下拉
html_new = client.get("/admin/users").text


def opt_block(html_text: str, staff_name: str) -> str:
    """取出某个人员对应的 <option ...>...</option> 片段（便于断言 selected/disabled）。"""
    m = re.search(r"<option[^>]*>\s*" + re.escape(staff_name) + r"[\s\S]*?</option>", html_text)
    return m.group(0) if m else ""


check("新建页列出空闲人员", "王五" in html_new)
check("新建页不列停用人员", "赵六" not in html_new)
check("已被占用的人员标注占用人", "已被 zhangsan 占用" in html_new)
check("被占用的选项置灰", "disabled" in opt_block(html_new, "张三"))

# ---- 6. 编辑页
html_edit = client.get(f"/admin/users/{u_zhang.id}").text
check("编辑页出现「关联人员」", "关联人员" in html_edit)
check("编辑页列出停用人员", "赵六" in html_edit)
check("停用人员有标注", "已停用" in html_edit)
check("本人绑定的人员不被置灰", "disabled" not in opt_block(html_edit, "张三"),
      opt_block(html_edit, "张三")[:120])
check("别人的占用仍然置灰", "disabled" in opt_block(html_edit, "李四"))

# ---- 7. 换绑 / 解除
code, msg, _ = post(f"/admin/users/{u_zhang.id}/update", display_name="张三",
                    role="user", password="", staff_id=str(sid("王五")))
db.expire_all()
check("换绑成功", db.get(models.User, u_zhang.id).staff_id == sid("王五"),
      db.get(models.User, u_zhang.id).staff_id)
check("换绑提示带新人员名", "王五" in msg, msg)

code, msg, _ = post(f"/admin/users/{u_zhang.id}/update", display_name="张三",
                    role="user", password="", staff_id="")
db.expire_all()
check("解除关联成功", db.get(models.User, u_zhang.id).staff_id is None)
check("解除提示", "解除" in msg, msg)

# 换绑到别人已占的人 → 拒绝且不改
code, msg, _ = post(f"/admin/users/{u_zhang.id}/update", display_name="张三",
                    role="user", password="", staff_id=str(sid("李四")))
db.expire_all()
check("抢别人的人员 → 拒绝", "已关联账号" in msg, msg)
check("拒绝后关联未变", db.get(models.User, u_zhang.id).staff_id is None)

# ---- 8. 已绑定账号的人员不能删
code, msg, _ = post(f"/admin/staffs/{sid('李四')}/delete")
db.expire_all()
check("已绑定的人员不能删", "已关联登录账号" in msg, msg)
check("人员仍在", db.get(models.Staff, sid("李四")) is not None)

# 解除后可删（王五此刻没人绑定）
wangwu_id = sid("王五")  # 先存 id：删完就取不出来了
code, msg, _ = post(f"/admin/staffs/{wangwu_id}/delete")
db.expire_all()
check("未绑定的人员可删", db.get(models.Staff, wangwu_id) is None, msg)

# ---- 9. 迁移幂等 + 索引
with engine.begin() as conn:
    m3.up(conn)
    m3.up(conn)  # 第二次不应报错
    idx = [r[1] for r in conn.exec_driver_sql("PRAGMA index_list(users)").fetchall()]
check("迁移可重复执行", True)
check("唯一索引已建立", "uq_users_staff_id" in idx, idx)

# ---- 10. 唯一索引兜底（绕过应用层直接写）
try:
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO users (username, password_hash, display_name, role, active, staff_id) "
                          "VALUES ('dup1', '', 'dup1', 'user', 1, :s)"), {"s": sid("李四")})
    dup1_ok = True
except IntegrityError:
    dup1_ok = False
check("同一个人不能被两条 SQL 绑两次", not dup1_ok)

# ---- 11. 派生属性
u_li = db.query(models.User).filter_by(username="lisi").first()
check("staff_name 派生正确", u_li.staff_name == "李四", u_li.staff_name)
check("dept 派生正确", u_li.dept == "医务科", u_li.dept)
check("未关联时 staff_name 为空", u_ops.staff_name == "", repr(u_ops.staff_name))

db.close()
import shutil
shutil.rmtree(TMP, ignore_errors=True)

print()
n_fail = sum(1 for ok, _, _ in RESULTS if not ok)
print(f"=== 用户关联人员：{len(RESULTS) - n_fail} 通过 / {n_fail} 失败 / 共 {len(RESULTS)} 项 ===")
sys.exit(1 if n_fail else 0)
