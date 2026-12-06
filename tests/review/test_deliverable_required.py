# -*- coding: utf-8 -*-
"""拆解多交付物（含必交）+ 办结校验端到端测试（临时库，不碰正式数据）。

覆盖：
1. 拆解页渲染交付物清单编辑器（deliv_json / 必交勾选 / JS 引入）
2. 提交拆解：多个交付物落成材料项，required 标记正确，deliverable 文本兼容
3. 办理页展示必交标签、设为必交/取消必交入口
4. 缺必交项：提交审核与办结都被拦，带提示文案
5. 补传佐证后可办结；管理员强制可跳过并留痕
6. 老材料项默认选交，历史任务不被新校验卡住
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date
from urllib.parse import unquote

from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.config as cfg
import app.database as dbmod
import app.main as main_mod
import app.models as models
import app.routers.defs as defs
import app.services.archive as arch
from app.auth import hash_password

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_deliv_req_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
cfg.ARCHIVE_DIR = TMP / "archive"
arch.ARCHIVE_DIR = TMP / "archive"
db = dbmod.SessionLocal()

db.add(models.User(username="admin", display_name="管理员", role="admin", active=True,
                   password_hash=hash_password("admin123")))
db.add(models.Department(name="信息科", active=True, can_issue=False))
db.add(models.Department(name="医保办", active=True, can_issue=False))
db.add(models.Staff(name="大杨", dept="信息科", active=True))
db.commit()

client = TestClient(main_mod.app, raise_server_exceptions=False)
r = client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
check("登录成功", r.status_code == 303, f"status={r.status_code}")

# 造一个事件（拆解入口依赖它）
doc = models.IncomingDoc(title="交付物测试事件", doc_no="TEST-001",
                         deadline=date(2026, 12, 31), created_by="admin")
db.add(doc)
db.commit()
db.refresh(doc)
doc_id = doc.id

# ---- 1. 拆解页渲染 ----
html = client.get(f"/docs/{doc_id}").text
check("拆解页引入 deliverables.js", "/static/js/deliverables.js" in html)
check("拆解行有 deliv_json 字段", 'name="deliv_json"' in html)
check("拆解行有必交说明", "必交" in html)
check("拆解行有添加交付物按钮", "deliv-add" in html)

# ---- 2. 提交拆解：两个交付物，一个必交 ----
deliv = [
    {"name": "月度自查表", "required": True},
    {"name": "整改照片", "required": False},
]
r = client.post(
    f"/docs/{doc_id}/tasks",
    data={
        "title": ["交付物验证任务"],
        "dept": ["信息科"],
        "handle_dept": ["信息科"],
        "owner": ["大杨"],
        "due": ["2026-12-31"],
        "priority": ["mid"],
        "deliv_json": [json.dumps(deliv, ensure_ascii=False)],
        "deliverable": ["月度自查表、整改照片"],
        "content": [""],
        "type_id": [""],
    },
    follow_redirects=False,
)
check("拆解提交 303", r.status_code == 303, f"status={r.status_code} loc={r.headers.get('location')}")
task = db.query(models.Task).filter_by(title="交付物验证任务").first()
check("任务已生成", task is not None)
tid = task.id if task else 0
atts = db.query(models.TaskAttachment).filter_by(task_id=tid).order_by(models.TaskAttachment.id).all()
check("生成 2 个材料项", len(atts) == 2, f"count={len(atts)}")
check("第一项必交", len(atts) > 0 and atts[0].required is True,
      str(atts[0].required if atts else "none"))
check("第二项选交", len(atts) > 1 and atts[1].required is False,
      str(atts[1].required if len(atts) > 1 else "none"))
check("deliverable 文本兼容", task and "月度自查表" in task.deliverable, task.deliverable if task else "")

# ---- 3. 办理页展示 ----
r = client.post(f"/tasks/{tid}/status", data={"to": "doing", "operator": "大杨"}, follow_redirects=False)
check("开始办理 303", r.status_code == 303, f"status={r.status_code}")
html = client.get(f"/tasks/{tid}").text
check("页面标出必交", 'class="tag danger"' in html and "必交" in html)
check("页面标出选交", "选交" in html)
check("有切换必交入口", f"/attachment/{atts[0].id}/required" in html)
check("有未交提示条", "必交交付物未上传佐证" in html)
check("下拉框标出必交", "（必交）" in html)

# ---- 4. 缺必交项：提交审核被拦 ----
r = client.post(f"/tasks/{tid}/status", data={"to": "reviewing", "operator": "大杨"}, follow_redirects=False)
loc = unquote(r.headers.get("location", ""))
check("缺必交时提交审核被拦", r.status_code == 303 and "err=" in loc and "必交交付物" in loc, loc[:200])
db.refresh(task)
check("状态仍在进行中", task.status == "doing", task.status)

# ---- 4b. 缺必交项：直接办结也被拦 ----
r = client.post(f"/tasks/{tid}/status", data={"to": "done", "operator": "大杨"}, follow_redirects=False)
loc = unquote(r.headers.get("location", ""))
check("缺必交时办结被拦", r.status_code == 303 and "err=" in loc and "必交交付物" in loc, loc[:200])

# ---- 4c. 只传选交项仍被拦 ----
r = client.post(
    f"/tasks/{tid}/files",
    data={"attachment_id": str(atts[1].id), "uploader": "大杨"},
    files=[("files", ("整改照片.txt", b"x", "text/plain"))],
    follow_redirects=False,
)
check("选交项上传 303", r.status_code == 303)
r = client.post(f"/tasks/{tid}/status", data={"to": "done", "operator": "大杨"}, follow_redirects=False)
loc = unquote(r.headers.get("location", ""))
check("只传选交项仍被拦", r.status_code == 303 and "err=" in loc and "必交交付物" in loc, loc[:200])

# ---- 5. 补传必交项后可办结 ----
r = client.post(
    f"/tasks/{tid}/files",
    data={"attachment_id": str(atts[0].id), "uploader": "大杨"},
    files=[("files", ("月度自查表.txt", b"x", "text/plain"))],
    follow_redirects=False,
)
check("必交项上传 303", r.status_code == 303)
r = client.post(f"/tasks/{tid}/status", data={"to": "done", "operator": "大杨"}, follow_redirects=False)
check("补齐后办结 303", r.status_code == 303, f"status={r.status_code}")
db.refresh(task)
check("状态已办结", task.status == "done", task.status)

# ---- 6. 新增材料项可设必交 + 切换 ----
task2 = models.Task(code="RW-TEST-2", title="第二任务", content="", deliverable="",
                    status="doing", priority="mid", dept="信息科", handle_dept="信息科",
                    issue_date=date.today(), due_date=date(2026, 12, 31))
db.add(task2)
db.commit()
db.refresh(task2)
r = client.post(f"/tasks/{task2.id}/attachment",
                data={"names": "新增必交材料", "required": "1"}, follow_redirects=False)
check("新增必交材料 303", r.status_code == 303)
a2 = db.query(models.TaskAttachment).filter_by(task_id=task2.id).first()
check("新增项带必交标记", a2 is not None and a2.required is True, str(a2.required if a2 else "none"))
r = client.post(f"/tasks/{task2.id}/attachment/{a2.id}/required", follow_redirects=False)
db.refresh(a2)
check("切换为选交", a2.required is False, str(a2.required))
# 切回必交后，无佐证办结被拦
client.post(f"/tasks/{task2.id}/attachment/{a2.id}/required", follow_redirects=False)
r = client.post(f"/tasks/{task2.id}/status", data={"to": "done", "operator": "大杨"}, follow_redirects=False)
check("新增必交项拦住办结", "err=" in unquote(r.headers.get("location", "")))
# 管理员强制跳过
r = client.post(f"/tasks/{task2.id}/status",
                data={"to": "done", "operator": "大杨", "force": "1"}, follow_redirects=False)
db.refresh(task2)
check("管理员强制办结成功", task2.status == "done", task2.status)
logs = db.query(models.TaskLog).filter_by(task_id=task2.id).all()
check("强制办结留痕", any("强制跳过" in (lg.content or "") for lg in logs),
      str([(lg.action, lg.content) for lg in logs])[:250])

# ---- 7. 老材料项默认选交 ----
task3 = models.Task(code="RW-TEST-3", title="老任务", content="", deliverable="",
                    status="doing", priority="mid", dept="信息科", issue_date=date.today())
db.add(task3)
db.commit()
db.refresh(task3)
db.add(models.TaskAttachment(task_id=task3.id, name="历史材料", status="pending"))
db.commit()
r = client.post(f"/tasks/{task3.id}/status", data={"to": "done", "operator": "大杨"}, follow_redirects=False)
db.refresh(task3)
check("老材料项不拦办结", task3.status == "done", task3.status)

print(f"\nRESULT: {sum(1 for ok, _, _ in RESULTS if ok)}/{len(RESULTS)} "
      + ("ALL PASS" if all(ok for ok, _, _ in RESULTS) else "HAS FAIL"))
sys.exit(0 if all(ok for ok, _, _ in RESULTS) else 1)
