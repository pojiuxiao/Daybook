# -*- coding: utf-8 -*-
"""事件内容修改权限：登记人本人可改，他人不可（临时库，不碰正式数据）。

覆盖：
1. 新建事件记录登记者
2. 登记者本人可改（标题/重要程度等），改动落库、列表配色跟着变
3. 非登记者（普通用户）提交被拒，内容不变
4. 管理员可改任何事件
5. 老事件（无登记者记录）只有管理员能改
6. 详情页：本人看得到「修改信息」按钮，他人看不到
7. 空标题被拒
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.models as models
from app.auth import hash_password

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_doc_edit_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

db.add(models.Department(name="信息科", active=True))
db.flush()
_s_zhang = models.Staff(name="张三", dept="信息科", role="handler", active=True)
_s_li = models.Staff(name="李四", dept="信息科", role="handler", active=True)
db.add_all([_s_zhang, _s_li])
db.flush()

for uname, disp, role, sid in [
    ("admin", "管理员", "admin", None),
    ("zhang", "张三", "user", _s_zhang.id),
    ("li", "李四", "user", _s_li.id),
]:
    db.add(models.User(username=uname, display_name=disp,
                       password_hash=hash_password("pw123456"), role=role,
                       active=True, staff_id=sid))
db.commit()

# 2026-12-06 全站模块授权：测试库不跑迁移，按 m_0020 口径全开
# （本用例测的是「事件编辑权限」，模块授权必须放行，否则 /docs 一律被拦）
for _m in models.MODULE_CODES:
    db.add(models.DeptModule(dept="信息科", module=_m))
    db.add(models.StaffModule(staff_id=_s_zhang.id, module=_m))
    db.add(models.StaffModule(staff_id=_s_li.id, module=_m))
db.commit()


def login(username):
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": username, "password": "pw123456"}, follow_redirects=False)
    assert r.status_code == 303, (username, r.status_code)
    return c


c_zhang = login("zhang")
c_li = login("li")
c_admin = login("admin")

# ---- 1. 张三登记事件 ----
r = c_zhang.post("/docs/new", data={"title": "张三登记的事件", "importance": "一般"}, follow_redirects=False)
check("登记事件 303", r.status_code == 303, r.status_code)
db.expire_all()
doc = db.query(models.IncomingDoc).filter_by(title="张三登记的事件").first()
check("事件已落库", doc is not None)
check("记录了登记者", doc.created_by == "zhang", doc.created_by)

did = doc.id

# ---- 2. 本人可改 ----
r = c_zhang.post(f"/docs/{did}/edit", data={
    "title": "张三改过的事件", "doc_no": "闽医保〔2026〕99号", "source_org": "市医保局",
    "received_date": "2026-10-01", "deadline": "2026-11-30",
    "secrecy": "秘密", "urgency": "加急", "importance": "紧急",
    "supervisor": "院办督办", "summary": "改后的摘要", "remark": "改过",
}, follow_redirects=False)
check("本人修改 303", r.status_code == 303, r.status_code)
check("重定向带成功提示", "msg=" in (r.headers.get("location") or ""), r.headers.get("location"))

db.expire_all()
doc = db.get(models.IncomingDoc, did)
check("标题已改", doc.title == "张三改过的事件", doc.title)
check("重要程度已改为紧急", doc.importance == "紧急", doc.importance)
check("密级/紧急程度已改", doc.secrecy == "秘密" and doc.urgency == "加急", (doc.secrecy, doc.urgency))
check("时限已改", str(doc.deadline) == "2026-11-30", str(doc.deadline))
check("登记人不变", doc.created_by == "zhang", doc.created_by)

html = c_zhang.get("/docs").text
check("列表配色跟随到紧急（红底）", "title-cell imp-urgent" in html)

# ---- 3. 非登记者被拒 ----
r = c_li.post(f"/docs/{did}/edit", data={"title": "李四想改的事件", "importance": "一般"},
              follow_redirects=False)
check("他人修改被拒 303", r.status_code == 303, r.status_code)
check("被拒带错误提示", "err=" in (r.headers.get("location") or ""), r.headers.get("location"))
db.expire_all()
check("内容未被他人改动", db.get(models.IncomingDoc, did).title == "张三改过的事件")

# ---- 4. 详情页按钮可见性 ----
html_zhang = c_zhang.get(f"/docs/{did}").text
html_li = c_li.get(f"/docs/{did}").text
check("本人看得到「修改信息」", "修改信息" in html_zhang)
check("他人看不到「修改信息」", "修改信息" not in html_li)
check("详情页显示登记人姓名", "张三" in html_zhang)

# ---- 5. 管理员可改 ----
r = c_admin.post(f"/docs/{did}/edit", data={"title": "管理员改的事件", "importance": "重要"},
                 follow_redirects=False)
check("管理员修改 303", r.status_code == 303, r.status_code)
db.expire_all()
check("管理员修改生效", db.get(models.IncomingDoc, did).title == "管理员改的事件")
check("管理员页有「修改信息」", "修改信息" in c_admin.get(f"/docs/{did}").text)

# ---- 6. 老事件（无登记者）只有管理员能改 ----
old = models.IncomingDoc(title="老事件-无登记者", importance="一般", created_by="")
db.add(old)
db.commit()
db.refresh(old)
r = c_zhang.post(f"/docs/{old.id}/edit", data={"title": "张三改老事件"}, follow_redirects=False)
check("老事件：普通用户被拒", "err=" in (r.headers.get("location") or ""), r.headers.get("location"))
db.expire_all()
check("老事件内容未变", db.get(models.IncomingDoc, old.id).title == "老事件-无登记者")
r = c_admin.post(f"/docs/{old.id}/edit", data={"title": "管理员改老事件"}, follow_redirects=False)
db.expire_all()
check("老事件：管理员可改", db.get(models.IncomingDoc, old.id).title == "管理员改老事件")

# ---- 7. 空标题被拒 ----
r = c_zhang.post(f"/docs/{did}/edit", data={"title": "   "}, follow_redirects=False)
check("空标题被拒", "err=" in (r.headers.get("location") or ""), r.headers.get("location"))
db.expire_all()
check("空标题未覆盖原标题", db.get(models.IncomingDoc, did).title == "管理员改的事件")

db.close()
import shutil
shutil.rmtree(TMP, ignore_errors=True)

print()
n_fail = sum(1 for ok, _, _ in RESULTS if not ok)
print("RESULT:", "ALL PASS" if n_fail == 0 else f"{n_fail} FAILED")
sys.exit(1 if n_fail else 0)
