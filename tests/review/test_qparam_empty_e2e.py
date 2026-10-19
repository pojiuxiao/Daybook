"""查询参数空值 422 修复 端到端验证（灵北星审查用）。

背景：筛选表单 GET 全量提交，空下拉框产生 `type_id=` / `year=`（空串），
而路由曾声明为 `int | None`，FastAPI 对空串直接 422 int_parsing。
修复：相关查询参数改为 str + app.qparams.qint 转换。

安全约定（同 test_rename_label_e2e.py）：
- 全程临时数据库与临时目录，不碰正式库、不碰 8020。
- TestClient 不用 with 上下文，不触发 lifespan。
- 只发 GET 请求，不写业务数据。

跑法：
    python tests/review/test_qparam_empty_e2e.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_report_lines: list[str] = []


def log(line: str = "") -> None:
    _report_lines.append(line)
    try:
        print(line)
    except UnicodeEncodeError:
        print(line.encode("gbk", "replace").decode("gbk"))


from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import Department, IncomingDoc, Staff, Task, User  # noqa: E402
from app.qparams import qint  # noqa: E402
from app.services import admin_service as adm  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


# ================================================================ 临时环境

TMP = Path(tempfile.mkdtemp(prefix="wb_qparam_test_"))
DB_FILE = TMP / "test.db"
ARCHIVE = TMP / "archive"
(ARCHIVE / "docs").mkdir(parents=True)
(ARCHIVE / "tasks").mkdir(parents=True)

engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal

adm.DATA_DIR = TMP
adm.DB_PATH = DB_FILE
adm.ARCHIVE_DIR = ARCHIVE

dbmod.Base.metadata.create_all(engine)
dbmod.init_db()

sdb = dbmod.SessionLocal()
sdb.add(Department(name="信息科", sort=0, active=True))
sdb.add(Staff(name="大杨", dept="信息科", role="handler", active=True))
sdb.add(User(username="rev", display_name="审查", password_hash=hash_password("rev123"),
             role="admin", active=True))
doc = IncomingDoc(doc_no="测〔2026〕10号", title="空参验证用事件", secrecy="内部", urgency="普通",
                  source_org="信息科", received_date=date.today())
sdb.add(doc)
sdb.flush()
task = Task(code="RW-2026-9010", title="空参验证用任务", dept="信息科", owner="大杨",
            status="doing", doc_id=doc.id, issue_date=date.today())
sdb.add(task)
sdb.commit()
DOC_ID, TASK_ID = doc.id, task.id
sdb.close()

# ================================================================ 1. qint 单元

section("qint 单元")
check("空串 → None", qint("") is None)
check("纯空格 → None", qint("  ") is None)
check("None → None", qint(None) is None)
check("非数字 'abc' → None", qint("abc") is None)
check("'2026' → 2026", qint("2026") == 2026)
check("' 7 ' → 7", qint(" 7 ") == 7)
check("'-3' → -3", qint("-3") == -3)

# ================================================================ 2. 线上实报的原始 URL

c = TestClient(main_mod.app)
r = c.post("/login", data={"username": "rev", "password": "rev123", "next": ""},
           follow_redirects=False)
check("登录成功", r.status_code == 303, r.headers.get("location"))

section("任务台账（线上实报 URL）")
BUG_URL = "/?year=2026&dept=&type_id=&status=archived&view=main&kw="
r = c.get(BUG_URL)
check("空 type_id 空串不再 422", r.status_code == 200, f"code={r.status_code}")
check("页面正常渲染（标题在）", "任务台账" in r.text)
r2 = c.get("/?year=&dept=&type_id=&status=&view=main&kw=")
check("无状态筛选时能看到测试任务", "RW-2026-9010" in r2.text)

section("任务台账其他空参组合")
for url, label in [
    ("/?year=&dept=&type_id=&status=&view=main&kw=", "全空筛选"),
    ("/?year=abc&type_id=xyz", "非数字垃圾值"),
    ("/?year=2026&type_id=1", "正常带值（type_id 不存在也不炸）"),
]:
    r = c.get(url)
    check(f"{label} → 200", r.status_code == 200, f"code={r.status_code}")

# ================================================================ 3. 档案库 / 事件登记 / 打印

section("档案库 / 事件登记 / 打印导出")
for url, label in [
    ("/archive?year=&doc_id=&kw=&category=&kind=&order=new", "档案库全空筛选"),
    (f"/archive?doc_id={DOC_ID}", "档案库按事件过滤"),
    ("/archive?year=abc&doc_id=xyz", "档案库垃圾值"),
    ("/docs?year=&kw=&has_file=", "事件登记全空筛选"),
    ("/docs?year=abc", "事件登记垃圾年份"),
    ("/print/list?year=&dept=&status=&kw=&view=main", "打印中心空年份"),
    ("/export/tasks.xlsx?year=&dept=&status=&kw=&view=main", "Excel 导出空年份"),
]:
    r = c.get(url)
    check(f"{label} → 200", r.status_code == 200, f"code={r.status_code}")

# ================================================================ 汇总

fails = [x for x in RESULTS if not x[1]]
log("\n================ 汇总 ================")
log(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(fails)}，失败 {len(fails)}")
for name, _, extra in fails:
    log(f"  失败: {name}  | {extra}")
sys.exit(1 if fails else 0)
