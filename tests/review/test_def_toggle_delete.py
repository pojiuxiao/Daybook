# -*- coding: utf-8 -*-
"""周期定义停用：可选删除已生成未完成任务（临时库，不碰正式数据）。

覆盖：
1. 普通停用（不勾选）→ 定义 inactive，已生成任务全部保留
2. 勾选 del_incomplete 停用 → 未完成实例被删，done/archived 保留；阶段/记录/附件行级联删
3. 启用不受影响、不触发删除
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


def fresh_active(did: int):
    dbmod.SessionLocal().expire_all()
    return dbmod.SessionLocal().query(models.TaskDef).filter_by(id=did).first().active


TMP = Path(tempfile.mkdtemp(prefix="test_def_toggle_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

if not db.query(models.User).filter_by(username="admin").first():
    db.add(models.User(username="admin", display_name="管理员",
                       password_hash=hash_password("admin123"), role="admin", active=True))
    db.commit()

# ---- 建一条 period=none 的定义（不自动生成实例），再手工造 4 条不同状态 ----
defs.def_create(
    name="停用测试定义", source="", dept="", owner="", type_id="", period="none",
    gen_day=1, duration_days=10, lead_days=1, deliverable="", content_tpl="{period}",
    phases_tpl="阶段A｜科室A｜2", start_date="", end_date="", skip_periods="",
    need_supervise="1", remark="", db=db,
)
d = db.query(models.TaskDef).filter_by(name="停用测试定义").first()
check("定义已建", d is not None)
check("period=none 不自动生成实例", db.query(models.Task).filter(models.Task.def_id == d.id).count() == 0)


def _mk(code, status):
    t = models.Task(code=code, title=code, content="x", deliverable="", standard="",
                    def_id=d.id, period_label="T", relation="normal", dept="科室A", owner="",
                    priority="mid", issue_date=date(2026, 1, 1), due_date=date(2026, 1, 11),
                    status=status, progress=0)
    db.add(t)
    db.flush()
    db.add(models.TaskPhase(task_id=t.id, seq=1, name="阶段A", dept="科室A", status="not_started"))
    db.commit()
    return t


_mk("RW-O1", "doing")
_mk("RW-O2", "reviewing")
_mk("RW-D1", "done")
_mk("RW-A1", "archived")
check("4 条实例就位", db.query(models.Task).filter(models.Task.def_id == d.id).count() == 4)
check("未完成=2(open+review)",
      db.query(models.Task).filter(models.Task.def_id == d.id,
                                   models.Task.status.notin_(["done", "archived"])).count() == 2)

client = TestClient(main_mod.app)
client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)

# ---- 1. 普通停用（不勾选）----
r = client.post(f"/defs/{d.id}/toggle", data={}, follow_redirects=False)
check("停用 → 303", r.status_code == 303)
check("定义变 inactive", fresh_active(d.id) is False)
check("普通停用保留所有任务",
      db.query(models.Task).filter(models.Task.def_id == d.id).count() == 4)
check("普通停用保留阶段", db.query(models.TaskPhase).count() == 4)

# ---- 重新启用 ----
client.post(f"/defs/{d.id}/toggle", data={}, follow_redirects=False)
check("再启用后 active", fresh_active(d.id) is True)

# ---- 2. 勾选删除未完成任务 ----
r = client.post(f"/defs/{d.id}/toggle", data={"del_incomplete": "1"}, follow_redirects=False)
check("带删除停用 → 303", r.status_code == 303)
check("定义 inactive", fresh_active(d.id) is False)
remain = db.query(models.Task).filter(models.Task.def_id == d.id).all()
check("未完成(2)被删、done/archived(2)保留",
      len(remain) == 2 and {t.status for t in remain} == {"done", "archived"},
      f"{[t.code for t in remain]}")
# 被删的 doing/reviewing 两条其阶段应已级联删；保留的 done/archived 两条各带 1 阶段 → 剩 2
check("被删任务的阶段级联删（保留任务阶段剩 2）", db.query(models.TaskPhase).count() == 2,
      str(db.query(models.TaskPhase).count()))
from urllib.parse import unquote  # noqa: E402
check("消息含删除条数", "删除未完成任务 2 条" in unquote(r.headers.get("location", "")),
      unquote(r.headers.get("location", "")))

# ---- 3. 启用不受影响 ----
client.post(f"/defs/{d.id}/toggle", data={}, follow_redirects=False)
check("启用不触发删除", db.query(models.Task).filter(models.Task.def_id == d.id).count() == 2)

bad = [r for r in RESULTS if not r[0]]
print(f"\n总计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(bad)}，失败 {len(bad)}")
sys.exit(1 if bad else 0)
