# -*- coding: utf-8 -*-
"""补录标签（2026-11-23 大杨要求）：办结日期早于今天的任务自动打「补录」。

临时库，不碰正式 task.db。钉死：
  1. 办结 + 办结日期在过去 → is_backfill=True，列表/详情/打印稿都显示「补录」
  2. 办结 + 办结日期=今天 → 不算补录（正常当天办结）
  3. 进行中 + 残留的过去办结日期 → 不算补录
  4. 归档 + 过去办结日期 → 算补录
  5. 无办结日期 → 不算补录
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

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

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_backfill_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

db.add(models.Department(name="信息科", sort=1, active=True))
db.add(models.Staff(name="张三", dept="信息科", role="handler", active=True))
db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("pw123456"), role="admin", active=True))
db.commit()

YEAR = date.today().year


def mk(code: str, status: str, finish) -> models.Task:
    t = models.Task(code=code, title="测试-" + code, content="", deliverable="", standard="",
                    dept="信息科", owner="张三", handle_dept="信息科", priority="mid",
                    issue_date=date(YEAR, 3, 1), due_date=date(YEAR, 12, 31),
                    status=status, progress=100 if status in ("done", "archived") else 50,
                    finish_date=finish, relation="normal")
    db.add(t)
    db.commit()
    return t


past = date.today() - timedelta(days=5)
t_past = mk("BF-PAST", "done", past)          # 补录
t_today = mk("BF-TODAY", "done", date.today())  # 当天办结
t_doing = mk("BF-DOING", "doing", past)        # 进行中残留日期
t_arch = mk("BF-ARCH", "archived", past)       # 归档补录
t_none = mk("BF-NONE", "done", None)           # 无日期

# ---- 属性边界 ----
check("办结+过去日期 → 补录", t_past.is_backfill is True)
check("办结+今天 → 不补录", t_today.is_backfill is False)
check("进行中+过去日期 → 不补录", t_doing.is_backfill is False)
check("归档+过去日期 → 补录", t_arch.is_backfill is True)
check("无办结日期 → 不补录", t_none.is_backfill is False)

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("登录", r.status_code == 303, str(r.status_code))

# ---- 列表页（按 <tr> 块判断，编号与标记在不同 td）----
import re
h = client.get(f"/?year={YEAR}").text
trs = re.findall(r"<tr>.*?</tr>", h, re.S)
row_past = [tr for tr in trs if "BF-PAST" in tr]
check("列表页：补录任务行含「补录」标记", bool(row_past) and "补录" in row_past[0],
      "row=" + (row_past[0][:100] if row_past else "未找到行"))
row_today = [tr for tr in trs if "BF-TODAY" in tr]
check("列表页：当天办结不含「补录」标记", bool(row_today) and "补录" not in row_today[0])

# ---- 详情页 ----
h2 = client.get(f"/tasks/{t_past.id}").text
check("详情页：补录任务显示「补录」标签", "补录" in h2 and "早于今天" in h2)
h3 = client.get(f"/tasks/{t_today.id}").text
check("详情页：当天办结不显示「补录」", "补录" not in h3)

# ---- 打印详情单 ----
h4 = client.get(f"/print/task/{t_past.id}").text
check("打印详情单：办结日期后标注（补录）", "（补录）" in h4, "status=" + str(h4[:0]))

passed = sum(1 for ok, _, _ in RESULTS if ok)
print(f"\nRESULT: {passed}/{len(RESULTS)} passed")
sys.exit(0 if passed == len(RESULTS) else 1)
