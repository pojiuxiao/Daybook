# -*- coding: utf-8 -*-
"""办结后 30 天冷却期才能归档（2026-10-27 大杨要求）。

临时库，不碰正式 task.db。钉死：
  1. 办结当天归档（不强制）→ 被闸拦，状态停在已办结，提示里含"30 天/还需"
  2. 办结满 31 天归档 → 成功
  3. 办结当天 + 勾选「强制归档」→ 绕过冷却，成功并留痕
  4. archive_blockers 对刚办结的任务一定含冷却提示
  5. 无办结日期（历史/直建数据）→ 不卡冷却（放行，避免死锁）
  6. 冷却天数计算：today→30，31 天前→0，无 finish_date→None
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.models as models
from app.auth import hash_password
from app.services import task_service as svc

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_arc_cooldown_"))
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
db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("pw123456"), role="admin", active=True))
db.commit()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("管理员登录", r.status_code == 303, r.status_code)


def loc(resp) -> str:
    return unquote(resp.headers.get("location", ""))


def new_doc(title: str) -> int:
    rr = client.post("/docs/new", data={"title": title, "secrecy": "内部",
                                        "urgency": "普通", "importance": "一般"},
                     follow_redirects=False)
    assert rr.status_code == 303, rr.status_code
    return int(loc(rr).split("/docs/")[1].split("?")[0])


def make_done(code: str, finish_days_ago: int) -> int:
    t = models.Task(code=code, title=f"冷却测试 {code}", content="", relation="normal",
                    doc_id=doc1, dept="信息科", owner="张三", priority="mid",
                    issue_date=date.today(), due_date=date.today() + timedelta(days=7),
                    status="done", progress=100,
                    finish_date=date.today() - timedelta(days=finish_days_ago))
    db.add(t)
    db.flush()
    db.add(models.TaskPhase(task_id=t.id, seq=1, name="办理", status="done"))
    db.add(models.TaskFile(task_id=t.id, name="回执.pdf", stored_path="x/y.pdf", ext=".pdf"))
    db.commit()
    return t.id


doc1 = new_doc("冷却测试事件")
db.expire_all()


# ---------------------------------------------------------------- 1. 当天归档被拦
t_now = make_done("CD-1", finish_days_ago=0)
r = client.post(f"/tasks/{t_now}/status", data={"to": "archived"}, follow_redirects=False)
db.expire_all()
check("办结当天归档：状态仍停在已办结", db.get(models.Task, t_now).status == "done")
check("办结当天归档：提示含冷却期", "30 天" in loc(r) or "还需" in loc(r), loc(r))

# ---------------------------------------------------------------- 2. 满 31 天可归档
t_old = make_done("CD-2", finish_days_ago=31)
r = client.post(f"/tasks/{t_old}/status", data={"to": "archived"}, follow_redirects=False)
db.expire_all()
check("办结满 31 天归档：成功", db.get(models.Task, t_old).status == "archived", loc(r))

# ---------------------------------------------------------------- 3. 强制归档绕过冷却
t_force = make_done("CD-3", finish_days_ago=0)
r = client.post(f"/tasks/{t_force}/status", data={"to": "archived", "force": "1"}, follow_redirects=False)
db.expire_all()
row = db.get(models.Task, t_force)
logs = db.query(models.TaskLog).filter_by(task_id=t_force).all()
check("办结当天 + 强制归档：成功", row.status == "archived", loc(r))
check("强制归档：留下强制痕迹", any("强制" in (lg.content or "") for lg in logs),
      "；".join(lg.content for lg in logs))

# ---------------------------------------------------------------- 4. blockers 含冷却
t_blk = make_done("CD-4", finish_days_ago=0)
bl = svc.archive_blockers(db, db.get(models.Task, t_blk))
check("archive_blockers 对刚办结任务含冷却提示", any("30 天" in b or "还需" in b for b in bl), bl)

# ---------------------------------------------------------------- 5. 无办结日期不卡冷却
t_no = models.Task(code="CD-5", title="无办结日期", content="", relation="normal",
                   doc_id=doc1, dept="信息科", owner="张三", priority="mid",
                   status="done", progress=100, finish_date=None)
db.add(t_no)
db.flush()
db.add(models.TaskPhase(task_id=t_no.id, seq=1, name="办理", status="done"))
db.add(models.TaskFile(task_id=t_no.id, name="回执.pdf", stored_path="x/y.pdf", ext=".pdf"))
db.commit()
bl2 = svc.archive_blockers(db, t_no)
check("无办结日期：不卡冷却（只卡材料/责任人等）", not any("30 天" in b or "还需" in b for b in bl2), bl2)

# ---------------------------------------------------------------- 6. 天数计算
check("cooldown 当天 → 30 天", svc.archive_cooldown_days_left(db.get(models.Task, t_now)) == 30)
check("cooldown 31 天前 → 0 天", svc.archive_cooldown_days_left(db.get(models.Task, t_old)) == 0)
check("cooldown 无日期 → None", svc.archive_cooldown_days_left(t_no) is None)
check("常量天数为 30", svc.ARCHIVE_COOLDOWN_DAYS == 30)

# ---------------------------------------------------------------- 汇总
nfail = sum(1 for ok, _, _ in RESULTS if not ok)
print(f"\n{len(RESULTS)-nfail}/{len(RESULTS)} passed")
sys.exit(1 if nfail else 0)
