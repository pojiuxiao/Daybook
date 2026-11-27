# -*- coding: utf-8 -*-
"""拆解任务「任务内容」字段（临时库，不碰正式数据）。

覆盖：
 1. 拆解页有任务内容输入框
 2. 拆解提交的内容落库，任务详情页能显示
 3. 一行填内容、一行不填 → 各自独立，不串行
 4. 任务项修改弹窗带原文内容
 5. 修改内容 → 落库 + 办理记录写「任务内容」+ 审计日志记前后值
 6. 老表单（不提交 content）不会把已写内容清空
 7. 超长内容审计日志截断，不会把日志撑爆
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
from app.auth import hash_password
from app.services import oplog as oplog_mod

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_split_content_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

for name in ("张三", "李四"):
    db.add(models.Staff(name=name, dept="信息科", role="handler", active=True))
db.add(models.Department(name="信息科", sort=1, active=True))
db.add(
    models.User(
        username="admin", display_name="管理员",
        password_hash=hash_password("pw123456"), role="admin", active=True,
    )
)
db.commit()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("管理员登录", r.status_code == 303, r.status_code)


def refresh() -> None:
    db.expire_all()


def loc(resp) -> str:
    return unquote(resp.headers.get("location", ""))


def new_doc(title: str) -> int:
    r = client.post(
        "/docs/new",
        data={"title": title, "secrecy": "内部", "urgency": "普通", "importance": "一般"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.status_code
    return int(loc(r).split("/docs/")[1].split("?")[0])


def rows(**over) -> dict:
    base = {
        "title": ["测试任务"],
        "content": [""],
        "dept": ["信息科"],
        "owner": ["张三"],
        "due": [""],
        "priority": ["mid"],
        "deliverable": [""],
        "type_id": [""],
    }
    base.update(over)
    return base


# ================================================================ 1. 表单有输入框
doc_id = new_doc("任务内容用事件")
refresh()
page = client.get(f"/docs/{doc_id}")
check("事件详情页 200", page.status_code == 200, page.status_code)
check("拆解行有任务内容输入框", 'name="content"' in page.text and "c-content" in page.text)
check("输入框带内容提示语", "任务内容" in page.text)

# ================================================================ 2/3. 拆解落库、逐行独立
r = client.post(
    f"/docs/{doc_id}/tasks",
    data=rows(
        title=["填了内容的", "没填内容的任务"],
        content=["核对 8 月医保结算明细，逐条比对差异金额", ""],
        owner=["张三", "李四"],
    ),
    follow_redirects=False,
)
refresh()
check("拆解提交成功", r.status_code == 303 and "created=2" in loc(r), loc(r))

t1 = db.query(models.Task).filter_by(doc_id=doc_id, title="填了内容的").first()
t2 = db.query(models.Task).filter_by(doc_id=doc_id, title="没填内容的任务").first()
check(
    "内容按行落库，不串行",
    t1 is not None and t1.content.startswith("核对 8 月医保结算明细")
    and t2 is not None and t2.content == "",
    f"{t1.content if t1 else 'None'} / {t2.content if t2 else 'None'}",
)

detail = client.get(f"/tasks/{t1.id}")
check("任务详情页显示任务内容", detail.status_code == 200 and "逐条比对差异金额" in detail.text)

# ================================================================ 4. 修改弹窗带原值
doc_page = client.get(f"/docs/{doc_id}")
check("任务项修改弹窗带原文内容", '逐条比对差异金额' in doc_page.text)

# ================================================================ 5. 修改内容留痕
r = client.post(
    f"/docs/{doc_id}/tasks/{t1.id}/update",
    data={
        "title": "填了内容的",
        "content": "改为核对 9 月明细",
        "dept": "信息科",
        "owner": "张三",
        "due": "",
        "priority": "mid",
        "deliverable": "",
        "operator": "张三",
    },
    follow_redirects=False,
)
refresh()
check("改内容成功", r.status_code == 303 and "已修改" in loc(r), loc(r))
check("内容已更新", db.get(models.Task, t1.id).content == "改为核对 9 月明细", db.get(models.Task, t1.id).content)

tlog = (
    db.query(models.TaskLog)
    .filter_by(task_id=t1.id, action="update")
    .order_by(models.TaskLog.id.desc())
    .first()
)
check("办理记录写了「任务内容」", tlog is not None and "任务内容" in (tlog.content or ""), tlog.content if tlog else "无")

olog = (
    db.query(models.OpLog)
    .filter_by(entity="task", entity_id=t1.id, action="update")
    .order_by(models.OpLog.id.desc())
    .first()
)
check(
    "审计日志记了前后值",
    olog is not None and "核对 8 月医保结算明细" in (olog.detail or "") and "改为核对 9 月明细" in (olog.detail or ""),
    olog.detail if olog else "无",
)

# ================================================================ 6. 老表单不带 content 不清空
r = client.post(
    f"/docs/{doc_id}/tasks/{t1.id}/update",
    data={
        "title": "改了个名字",
        "dept": "信息科",
        "owner": "张三",
        "due": "",
        "priority": "mid",
        "deliverable": "",
        "operator": "张三",
    },
    follow_redirects=False,
)
refresh()
check(
    "不提交 content 时内容保持原样",
    db.get(models.Task, t1.id).content == "改为核对 9 月明细",
    db.get(models.Task, t1.id).content,
)

# ================================================================ 7. 审计文本截断
long_text = "很长的内容" * 40
fitted = oplog_mod.fmt(long_text)
check("超长文本被截断", len(fitted) <= oplog_mod.MAX_FMT_LEN + 1 and fitted.endswith("…"), len(fitted))

print()
ok_n = sum(1 for ok, _, _ in RESULTS if ok)
print(f"RESULT: {ok_n}/{len(RESULTS)} PASS")
if ok_n != len(RESULTS):
    print("失败项：")
    for ok, name, detail in RESULTS:
        if not ok:
            print("  -", name, "|", detail)
    sys.exit(1)
