# -*- coding: utf-8 -*-
"""打印中心「按责任科室 / 责任人汇总」回归测试（临时库，不碰正式数据）。

覆盖：
1. /print/center?mode=summary 返回200，含统计表（科室小计 + 责任人行）+ 入口按钮
2. 统计口径正确：分组计数、合计、逾期
3. /print/summary 打印稿 200，含统计表 + 分组明细两部分
4. /export/summary.xlsx 返回 xlsx，含两个 Sheet
5. 空任务时不报错
6. 普通用户仅看到本科室任务（可见性过滤沿用现有规则）
"""
from __future__ import annotations

import io
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.models import Department, IncomingDoc, Staff, Task, User

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_summary_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

YEAR = 2026
# 基础数据
db.add(Department(name="医保办", sort=1, active=True))
db.add(Department(name="信息科", sort=2, active=True))
db.add_all([
    Staff(name="张三", dept="医保办", role="handler", active=True),
    Staff(name="李四", dept="医保办", role="handler", active=True),
    Staff(name="王五", dept="信息科", role="handler", active=True),
])
db.add_all([
    User(username="admin", display_name="管理员", password_hash=hash_password("admin123"), role="admin", active=True),
    User(username="u1", display_name="医保办用户", password_hash=hash_password("admin123"), role="user",
         staff_id=1, active=True),
])
doc = IncomingDoc(doc_no="医保〔2026〕1号", title="专项检查", source_org="市医保局",
                  received_date=date(YEAR, 3, 1))
db.add(doc)
db.flush()

overdue_due = date.today() - timedelta(days=5)
tasks = [
    Task(code="RW-2026-0001", title="任务A", dept="医保办", owner="张三", status="done",
         doc_id=doc.id, issue_date=date(YEAR, 3, 2), finish_date=date(YEAR, 3, 20)),
    Task(code="RW-2026-0002", title="任务B", dept="医保办", owner="张三", status="doing",
         doc_id=doc.id, issue_date=date(YEAR, 3, 3), due_date=overdue_due),  # 逾期
    Task(code="RW-2026-0003", title="任务C", dept="医保办", owner="李四", status="reviewing",
         doc_id=doc.id, issue_date=date(YEAR, 3, 4)),
    Task(code="RW-2026-0004", title="任务D", dept="信息科", owner="王五", status="not_started",
         issue_date=date(YEAR, 4, 1)),
    Task(code="RW-2026-0005", title="无责任人任务", dept="医保办", owner="", status="done",
         issue_date=date(YEAR, 4, 2)),
]
db.add_all(tasks)
db.commit()

# 2026-12-06 全站模块授权：测试库不跑迁移，按 m_0020 口径全开（否则普通用户首页降级、打印稿被拦）
from app.models import MODULE_CODES, DeptModule, StaffModule  # noqa: E402

for _d in ("医保办", "信息科"):
    for _m in MODULE_CODES:
        db.add(DeptModule(dept=_d, module=_m))
for _sid in (1, 2, 3):
    for _m in MODULE_CODES:
        db.add(StaffModule(staff_id=_sid, module=_m))
db.commit()
db.close()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
check("登录成功", r.status_code in (302, 303), str(r.status_code))

# ---- 1. center summary 模式 ----
r = client.get(f"/print/center?mode=summary&year={YEAR}", follow_redirects=False)
check("center summary 200", r.status_code == 200, str(r.status_code))
h = r.text
check("含模式切换按钮", "按科室/个人汇总" in h)
check("含统计表科室小计", "科室小计" in h)
check("含责任人张三", "张三" in h)
check("含责任人李四", "李四" in h)
check("含打印汇总表入口", "/print/summary?" in h)
check("含导出Excel入口", "/export/summary.xlsx?" in h)

# ---- 2. 统计口径：从 print_views 直接算 ----
from app.routers.print_views import _group_by_dept_owner, _status_counts
db2 = dbmod.SessionLocal()
all_tasks = db2.query(Task).all()
groups = _group_by_dept_owner(all_tasks, db2)
check("分组科室数=2", len(groups) == 2, str([g["dept"] for g in groups]))
yb = next((g for g in groups if g["dept"] == "医保办"), None)
check("医保办存在", yb is not None)
if yb:
    owners = {o["owner"]: o for o in yb["owners"]}
    check("张三 2 项", owners.get("张三", {}).get("counts", {}).get("合计") == 2,
          str(owners.get("张三", {}).get("counts")))
    check("张三含1逾期", owners["张三"]["counts"]["逾期"] == 1, str(owners["张三"]["counts"]))
    check("未指定责任人 1 项", owners.get("未指定责任人", {}).get("counts", {}).get("合计") == 1)
    check("医保办科室小计=4", yb["counts"]["合计"] == 4, str(yb["counts"]))
info = next((g for g in groups if g["dept"] == "信息科"), None)
check("信息科科室小计=1", info is not None and info["counts"]["合计"] == 1)
tot = _status_counts(all_tasks)
check("总计=5", tot["合计"] == 5, str(tot))
db2.close()

# ---- 3. 打印稿 ----
r = client.get(f"/print/summary?year={YEAR}", follow_redirects=False)
check("print summary 200", r.status_code == 200, str(r.status_code))
ph = r.text
check("打印稿含统计表区", "一、按责任科室 / 责任人统计汇总" in ph)
check("打印稿含明细区", "二、分组明细清单" in ph)
check("打印稿含科室分组标题", "医保办" in ph and "信息科" in ph)
check("打印稿含任务明细", "RW-2026-0002" in ph)
check("打印稿含逾期标记", "⚠" in ph)
check("打印稿A4横向", "A4 landscape" in ph)

# ---- 4. Excel 导出 ----
r = client.get(f"/export/summary.xlsx?year={YEAR}", follow_redirects=False)
check("导出 200", r.status_code == 200, str(r.status_code))
check("导出为xlsx", "spreadsheetml.sheet" in r.headers.get("content-type", ""))
from openpyxl import load_workbook
wb = load_workbook(io.BytesIO(r.content))
check("含两个Sheet", set(wb.sheetnames) == {"汇总统计", "分组明细"}, str(wb.sheetnames))
ws = wb["汇总统计"]
check("统计表含表头", ws.cell(row=2, column=1).value == "责任科室")
check("统计表有科室小计行", any(c.value == "科室小计" for c in ws["B"]))
check("统计表有总计行", any(c.value == "总计" for c in ws["A"]))
ws2 = wb["分组明细"]
check("明细表行数=5+表头", ws2.max_row == 6, str(ws2.max_row))

# ---- 5. 空任务不报错 ----
r = client.get("/print/summary?year=1999", follow_redirects=False)
check("空年份打印稿 200", r.status_code == 200, str(r.status_code))
check("空年份显示暂无", "暂无符合条件的任务" in r.text)

# ---- 7. 普通用户可见性：u1=医保办，只看医保办4项 ----
client2 = TestClient(main_mod.app)
r = client2.post("/login", data={"username": "u1", "password": "admin123"}, follow_redirects=False)
check("普通用户登录", r.status_code in (302, 303), str(r.status_code))
r = client2.get(f"/print/summary?year={YEAR}&view=all", follow_redirects=False)
check("普通用户打印稿 200", r.status_code == 200, str(r.status_code))
uh = r.text
check("普通用户看不到信息科任务", "RW-2026-0004" not in uh)
check("普通用户看得到医保办任务", "RW-2026-0001" in uh)

print("\n" + "=" * 50)
ok = sum(1 for x in RESULTS if x[0])
print(f"RESULT: {ok}/{len(RESULTS)} passed")
if ok != len(RESULTS):
    for passed, name, detail in RESULTS:
        if not passed:
            print(f"  FAILED: {name} [{detail}]")
    sys.exit(1)
print("ALL SUMMARY E2E CHECKS PASSED")
