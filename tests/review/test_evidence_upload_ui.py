# -*- coding: utf-8 -*-
"""佐证材料：拖拽上传区 + 预览（临时库，不碰正式数据）。

覆盖：
1. 任务详情页佐证材料区出现拖拽上传区（材料项 + 其他佐证各一个）
2. 拖拽区配套：pick-list、upload.js 引入、UPLOAD_MAX_MB
3. 真实走一遍上传 → 文件名变预览链接 + 预览按钮（材料项文件）
4. 通用佐证（不挂材料项）也有预览按钮
5. 回归：事件登记新建页的上传区（共用 upload.js）照常渲染
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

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


TMP = Path(tempfile.mkdtemp(prefix="test_evidence_ui_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("admin123"), role="admin", active=True))
db.commit()

# 造数据：period=none 定义 + 一条在办任务（照 test_def_toggle_delete 的写法）
defs.def_create(
    name="佐证UI测试定义", source="", dept="", owner="", type_id="", period="none",
    gen_day=1, duration_days=10, lead_days=1, deliverable="", content_tpl="{period}",
    phases_tpl="", start_date="", end_date="", skip_periods="",
    need_supervise="1", remark="", db=db,
)
d = db.query(models.TaskDef).filter_by(name="佐证UI测试定义").first()
task = models.Task(code="RW-UI-1", title="佐证UI验证任务", content="x", deliverable="", standard="",
                   def_id=d.id, period_label="T", relation="normal", dept="信息科", owner="大杨",
                   priority="mid", issue_date=date(2026, 1, 1), due_date=date(2026, 1, 11),
                   status="doing", progress=0)
db.add(task)
db.commit()
db.refresh(task)
tid = task.id

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
check("登录成功", r.status_code == 303, f"status={r.status_code}")

# 1. 详情页初始渲染：两个拖拽区（材料项还没有 → 其他佐证 1 个 + 材料项 0 个）
html = client.get(f"/tasks/{tid}").text
check("页面有拖拽上传区", "upload-zone compact" in html, "no compact zone")
check("页面有待传清单容器", 'class="pick-list"' in html)
check("页面引入 upload.js", "/static/js/upload.js" in html)
check("页面设置 UPLOAD_MAX_MB", "UPLOAD_MAX_MB" in html)
check("拖拽区有提示文案", "把佐证文件拖到这里" in html)

# 2. 加材料项后再渲染：材料项拖拽区出现（共 2 个）
r = client.post(f"/tasks/{tid}/attachment", data={"names": "退费凭证扫描件"}, follow_redirects=False)
check("材料项创建 303", r.status_code == 303, f"status={r.status_code}")
html = client.get(f"/tasks/{tid}").text
check("材料项拖拽区出现（2 个 compact 区）", html.count("upload-zone compact") == 2,
      f"count={html.count('upload-zone compact')}")

# 3. 真实上传一个 txt 到材料项 → 页面出现预览链接 + 预览按钮
r = client.post(
    f"/tasks/{tid}/files",
    data={"attachment_id": "0", "uploader": "大杨"},
    files=[("files", ("退费凭证.txt", b"scan content", "text/plain"))],
    follow_redirects=False,
)
loc = r.headers.get("location", "")
check("上传返回 303 且 up_ok=1", r.status_code == 303 and "up_ok=1" in loc, f"loc={loc}")

html = client.get(f"/tasks/{tid}").text
check("页面显示文件名", "退费凭证.txt" in html)
check("文件名变成预览链接", "files/1?mode=inline" in html.replace("&amp;", "&") or "?mode=inline" in html)
check("有预览按钮", ">预览</a>" in html)

# 4. 上传通用佐证（不挂材料项）→ 同样可预览
r = client.post(
    f"/tasks/{tid}/files",
    data={"uploader": ""},
    files=[("files", ("现场照片.txt", b"photo", "text/plain"))],
    follow_redirects=False,
)
check("通用佐证上传 303", r.status_code == 303, f"status={r.status_code}")
html = client.get(f"/tasks/{tid}").text
seg = html.split("其他佐证（未归入材料项）", 1)[-1]
check("其他佐证区块含文件名", "现场照片.txt" in seg)
check("其他佐证也有预览按钮", "?mode=inline" in seg and ">预览</a>" in seg)

# 5. 回归：事件登记新建页（共用 _file_picker + upload.js）照常渲染拖拽区
html = client.get("/docs/new").text
check("事件登记页有 upload-zone", 'class="upload-zone"' in html)
check("事件登记页有 pick-list", 'id="pickList"' in html)
check("事件登记页引入 upload.js", "/static/js/upload.js" in html)

# 清理
db.close()
import shutil
shutil.rmtree(TMP, ignore_errors=True)

print()
n_fail = sum(1 for ok, _, _ in RESULTS if not ok)
print("RESULT:", "ALL PASS" if n_fail == 0 else f"{n_fail} FAILED")
sys.exit(1 if n_fail else 0)
