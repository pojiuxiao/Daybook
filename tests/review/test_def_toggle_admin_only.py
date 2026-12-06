# -*- coding: utf-8 -*-
"""周期定义停用：仅管理员可操作（临时库，不碰正式数据）。

覆盖：
1. 管理员可正常停用 / 启用
2. 非管理员（普通用户）POST 停用被拒（303 + err 红色提示），定义状态不变；启用同样被拒
3. 非管理员打开 /defs 看不到停用表单，只看到「仅管理员可操作」；管理员能看到
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.models as models
import app.routers.defs as defs
from app.auth import hash_password

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_def_toggle_admin_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

# 管理员 + 普通用户
if not db.query(models.User).filter_by(username="admin").first():
    db.add(models.User(username="admin", display_name="管理员",
                       password_hash=hash_password("admin123"), role="admin", active=True))
if not db.query(models.User).filter_by(username="pu").first():
    db.add(models.User(username="pu", display_name="普通用户",
                       password_hash=hash_password("pu123"), role="user", active=True))
db.commit()

# 2026-12-06 全站模块授权：普通用户也要能进 /defs，否则模块守卫先一步 303，
# 测不到「非管理员点开关被业务层拒绝」这件事。
if not db.query(models.Department).filter_by(name="信息科").first():
    db.add(models.Department(name="信息科", active=True))
    db.flush()
_s = db.query(models.Staff).filter_by(name="普通用户").first()
if _s is None:
    _s = models.Staff(name="普通用户", dept="信息科", role="handler", active=True)
    db.add(_s)
    db.flush()
_pu = db.query(models.User).filter_by(username="pu").first()
_pu.staff_id = _s.id
for _m in models.MODULE_CODES:
    if not db.query(models.DeptModule).filter_by(dept="信息科", module=_m).first():
        db.add(models.DeptModule(dept="信息科", module=_m))
    if not db.query(models.StaffModule).filter_by(staff_id=_s.id, module=_m).first():
        db.add(models.StaffModule(staff_id=_s.id, module=_m))
db.commit()

# 建一条 period=none 的定义（不自动生成实例）
defs.def_create(
    name="权限测试定义", source="", dept="", owner="", type_id="", period="none",
    gen_day=1, duration_days=10, lead_days=1, deliverable="", content_tpl="{period}",
    phases_tpl="", start_date="", end_date="", skip_periods="",
    need_supervise="1", remark="", db=db,
)
d = db.query(models.TaskDef).filter_by(name="权限测试定义").first()
check("定义已建", d is not None)


def fresh_active():
    dbmod.SessionLocal().expire_all()
    return dbmod.SessionLocal().query(models.TaskDef).filter_by(id=d.id).first().active


admin_client = TestClient(main_mod.app)
admin_client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
user_client = TestClient(main_mod.app)
user_client.post("/login", data={"username": "pu", "password": "pu123"}, follow_redirects=False)

# ---- 1. 管理员可停用 ----
r = admin_client.post(f"/defs/{d.id}/toggle", data={}, follow_redirects=False)
check("管理员停用 → 303", r.status_code == 303)
check("管理员停用生效（active=False）", fresh_active() is False)

# ---- 2. 非管理员被拒 ----
r = user_client.post(f"/defs/{d.id}/toggle", data={}, follow_redirects=False)
loc = unquote(r.headers.get("location", ""))
check("普通用户停用被拒 → 303", r.status_code == 303)
check("被拒提示带 err 参数", "err=" in loc, loc)
check("被拒提示文案正确", "只有管理员可以停用" in loc, loc)
check("定义状态未被改变（仍是 inactive）", fresh_active() is False)

# 非管理员尝试启用也应被拒，状态保持
r = user_client.post(f"/defs/{d.id}/toggle", data={}, follow_redirects=False)
check("普通用户启用也被拒 → 303", r.status_code == 303)
check("状态仍未被改变", fresh_active() is False)

# ---- 3. 页面渲染：普通用户看不到停用表单，管理员能看到 ----
# 先让管理员重新启用（回到 active），"同时删除未完成任务"勾选框只对 活动+管理员 出现
admin_client.post(f"/defs/{d.id}/toggle", data={}, follow_redirects=False)
check("管理员重新启用生效（active=True）", fresh_active() is True)

html = user_client.get("/defs").text
check("非管理员看不到停用表单（toggle action）", f"/defs/{d.id}/toggle" not in html)
check("非管理员看不到删除勾选框", 'name="del_incomplete"' not in html)
check("非管理员看到「仅管理员可操作」", "仅管理员可操作" in html)

html_a = admin_client.get("/defs").text
check("管理员能看到停用表单（toggle action）", f"/defs/{d.id}/toggle" in html_a)
check("管理员能看到删除勾选框", 'name="del_incomplete"' in html_a)
check("管理员看到停用按钮", '<button class="btn small" type="submit">停用' in html_a)

bad = [r for r in RESULTS if not r[0]]
print(f"\n总计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(bad)}，失败 {len(bad)}")
sys.exit(1 if bad else 0)
