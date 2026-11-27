# -*- coding: utf-8 -*-
"""打印中心汇总页「折叠多选 + 打印已选择」回归测试（临时库，不碰正式数据）。

覆盖：
1. summary 页左侧为折叠结构：科室复选框 + 展开箭头 + 人员行默认隐藏
2. 页面含「打印已选择」按钮、全选、清空控件
3. 从打印稿返回时勾选状态可恢复（sel_depts/sel_owners 注入到 JS）
4. /print/summary?depts=xxx 只打印所选科室任务
5. /print/summary?owners=科室|姓名 只打印所选责任人任务
6. depts + owners 并集过滤正确
7. 普通用户勾选别的科室也不能越权(query_tasks 已收紧，_filter_selected 只做收敛)
8. /export/summary.xlsx 遵循同样的勾选过滤
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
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


TMP = Path(tempfile.mkdtemp(prefix="test_pickprint_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

YEAR = 2026
db.add(Department(name="医保办", sort=1, active=True))
db.add(Department(name="信息科", sort=2, active=True))
db.add_all([
    Staff(name="张三", dept="医保办", role="handler", active=True),
    Staff(name="李四", dept="医保办", role="handler", active=True),
    Staff(name="王五", dept="信息科", role="handler", active=True),
])
db.add_all([
    User(username="admin", display_name="管理员", password_hash=hash_password("admin123"), role="admin", active=True),
    User(username="u1", display_name="医保办用户", password_hash=hash_password("admin123"), role="user", staff_id=1, active=True),
])
doc = IncomingDoc(doc_no="医保〔2026〕1号", title="专项检查", source_org="市医保局", received_date=date(YEAR, 3, 1))
db.add(doc)
db.flush()
db.add_all([
    Task(code="PP-0001", title="医保张三甲", dept="医保办", owner="张三", status="done", doc_id=doc.id, issue_date=date(YEAR,3,2)),
    Task(code="PP-0002", title="医保张三乙", dept="医保办", owner="张三", status="doing", doc_id=doc.id, issue_date=date(YEAR,3,3)),
    Task(code="PP-0003", title="医保李四", dept="医保办", owner="李四", status="reviewing", doc_id=doc.id, issue_date=date(YEAR,3,4)),
    Task(code="PP-0004", title="信息王五", dept="信息科", owner="王五", status="not_started", issue_date=date(YEAR,4,1)),
])
db.commit()
db.close()

client = TestClient(main_mod.app, raise_server_exceptions=False)


def login(u, p="admin123"):
    r = client.post("/login", data={"username": u, "password": p}, follow_redirects=False)
    return r


def codes(html: str) -> set:
    import re
    return set(re.findall(r"PP-\d{4}", html))


# ============ 管理员视角 ============
login("admin")
h = client.get(f"/print/center?mode=summary&year={YEAR}").text
check("summary页含折叠箭头 sum-toggle", "sum-toggle" in h)
check("summary页含科室复选框 sum-dept-chk", "sum-dept-chk" in h)
check("summary页含人员复选框 sum-owner-chk", "sum-owner-chk" in h)
check("人员行默认隐藏(display:none)", "sum-owner-row" in h and "display:none" in h)
check("含全选控件 sumAll", 'id="sumAll"' in h)
check("含清空控件 sumClear", 'id="sumClear"' in h)
check("含打印已选择按钮", "打印已选择" in h and 'id="sumPrintSel"' in h)
check("含打印参数构造(URLSearchParams)", "URLSearchParams" in h and "depts" in h and "owners" in h)
check("选中科室/人员恢复注入", "initDepts" in h and "initOwners" in h)

# 全部（未勾选）
h_all = client.get(f"/print/summary?year={YEAR}").text
check("未勾选打印全部4项", codes(h_all) == {"PP-0001","PP-0002","PP-0003","PP-0004"}, f"codes={sorted(codes(h_all))}")

# 只选科室：医保办
h_d = client.get(f"/print/summary?year={YEAR}&depts=" + "医保办").text
check("按科室过滤(医保办3项)", codes(h_d) == {"PP-0001","PP-0002","PP-0003"}, f"codes={sorted(codes(h_d))}")

# 只选责任人：信息科|王五
h_o = client.get(f"/print/summary?year={YEAR}&owners=" + "信息科%7C王五").text
check("按责任人过滤(王五1项)", codes(h_o) == {"PP-0004"}, f"codes={sorted(codes(h_o))}")

# 并集：医保办 + 信息科|王五 = 全部4项
h_u = client.get(f"/print/summary?year={YEAR}&depts=" + "医保办" + "&owners=" + "信息科%7C王五").text
check("科室+责任人并集(4项)", len(codes(h_u)) == 4, f"codes={sorted(codes(h_u))}")

# 页眉显示已选对象
check("打印稿页眉显示已选对象", "已选对象" in h_d and "医保办" in h_d)

# Excel 导出同样过滤
x = client.get(f"/export/summary.xlsx?year={YEAR}&depts=" + "医保办")
check("Excel导出按勾选过滤(200+xlsx)", x.status_code == 200 and x.headers.get("content-type","").find("spreadsheet") >= 0, f"status={x.status_code}")

# ============ 普通用户越权测试 ============
client2 = TestClient(main_mod.app, raise_server_exceptions=False)
login2 = client2.post("/login", data={"username":"u1","password":"admin123"}, follow_redirects=False)
h_u1 = client2.get(f"/print/center?mode=summary&year={YEAR}").text
check("普通用户列表仅本科室(无信息科任务行)", "PP-0004" not in h_u1, f"has004={'PP-0004' in h_u1}")
h_u1_d = client2.get(f"/print/summary?year={YEAR}&depts=" + "信息科").text
check("普通用户勾选信息科也看不到(越权被挡)", "PP-0004" not in h_u1_d, f"has004={'PP-0004' in h_u1_d}")

passed = sum(1 for ok, _, _ in RESULTS if ok)
print(f"\nRESULT: {passed}/{len(RESULTS)} passed")
if passed != len(RESULTS):
    sys.exit(1)
