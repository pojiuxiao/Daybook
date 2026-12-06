# -*- coding: utf-8 -*-
"""佐证材料：拖拽上传区 + 预览（临时库，不碰正式数据）。

覆盖：
1. 任务详情页佐证材料区左右分栏：左材料清单 / 右统一拖拽上传框（1 个）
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


TMP = Path(tempfile.mkdtemp(prefix="test_evidence_ui_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
# 上传落盘隔离到临时目录，绝不往正式 data/archive 写测试文件
cfg.ARCHIVE_DIR = TMP / "archive"
arch.ARCHIVE_DIR = TMP / "archive"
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

# 1. 详情页初始渲染：左右分栏 + 右侧 1 个统一拖拽区
html = client.get(f"/tasks/{tid}").text
check("页面有佐证左右分栏", all(x in html for x in ('class="evidence-layout"', 'class="evidence-list"', 'class="evidence-side"')),
      "no evidence layout")
check("页面有拖拽上传区", "upload-zone compact" in html, "no compact zone")
check("上传区只有 1 个", html.count("upload-zone compact") == 1,
      f"count={html.count('upload-zone compact')}")
check("页面有待传清单容器", 'class="pick-list"' in html)
check("页面引入 upload.js", "/static/js/upload.js" in html)
check("页面设置 UPLOAD_MAX_MB", "UPLOAD_MAX_MB" in html)
check("拖拽区有提示文案", "把佐证文件拖到这里" in html)
check("上传区有归入材料项下拉", 'name="attachment_id"' in html and 'value="0"' in html)

# 2. 加材料项后再渲染：材料项出现在右栏下拉，上传区仍只有 1 个
r = client.post(f"/tasks/{tid}/attachment", data={"names": "退费凭证扫描件"}, follow_redirects=False)
check("材料项创建 303", r.status_code == 303, f"status={r.status_code}")
html = client.get(f"/tasks/{tid}").text
new_aid = db.query(models.TaskAttachment).filter_by(task_id=tid).first().id
side_seg = html.split('class="evidence-side"', 1)[-1]
check("材料项出现在右栏归入下拉", f'value="{new_aid}"' in side_seg, f"aid={new_aid}")
check("加材料项后上传区仍 1 个", html.count("upload-zone compact") == 1,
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

# 4b. 材料项改名 / 删除（2026-12-02）
att = db.query(models.TaskAttachment).filter_by(task_id=tid).first()
check("材料项已建好", att is not None)
aid = att.id if att else 0
html = client.get(f"/tasks/{tid}").text
check("页面有改名入口", f"/attachment/{aid}/edit" in html)
check("页面有删除材料项入口", f"/attachment/{aid}/delete" in html)

r = client.post(f"/tasks/{tid}/attachment/{aid}/edit", data={"name": "   "}, follow_redirects=False)
check("空名称改名被拦", r.status_code == 303 and "err=" in r.headers.get("location", ""),
      r.headers.get("location", ""))
r = client.post(f"/tasks/{tid}/attachment/{aid}/edit",
                data={"name": "退费凭证扫描件（改名）"}, follow_redirects=False)
check("改名返回 303", r.status_code == 303, str(r.status_code))
db.expire_all()
att = db.get(models.TaskAttachment, aid)
check("改名已写入数据库", att and att.name == "退费凭证扫描件（改名）",
      att.name if att else "")

# 给材料项挂一个真实附件，再删材料项：附件要摘成「其他佐证」，文件不删
r = client.post(
    f"/tasks/{tid}/files",
    data={"attachment_id": str(aid), "uploader": "大杨"},
    files=[("files", ("材料项附件.txt", b"evidence", "text/plain"))],
    follow_redirects=False,
)
check("材料项附件上传成功", r.status_code == 303 and "up_ok=1" in r.headers.get("location", ""),
      r.headers.get("location", ""))
r = client.post(f"/tasks/{tid}/attachment/{aid}/delete", follow_redirects=False)
check("删除材料项返回 303", r.status_code == 303, str(r.status_code))
db.expire_all()
check("材料项已删除", db.get(models.TaskAttachment, aid) is None)
detached = db.query(models.TaskFile).filter_by(task_id=tid, attachment_id=None).all()
check("原附件保留且摘为其他佐证", any(f.name == "材料项附件.txt" for f in detached),
      str([f.name for f in detached]))
for f in detached:
    if f.name == "材料项附件.txt":
        check("附件磁盘文件仍在", (arch.ARCHIVE_DIR / f.stored_path).exists(), f.stored_path)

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
