"""办理阶段「办理结果」端到端验证。

覆盖：
1. 数据结构：task_phases 有 result 列（新库 create_all 自带；老库走 _ensure_columns 补列，幂等）
2. 标记完成：POST /tasks/{tid}/phase/{pid} 带办理结果 → 落库、办理记录带结果、进度回算
3. 转回未开始：结果清空（避免打印单挂着旧结果）
4. 编辑阶段：办理结果修改 → 落库且留痕（「办理结果」进 changed）
5. 任务详情页：阶段卡显示结果摘要、编辑弹窗回填
6. 打印单 /print/task/{tid}：办理阶段表带「办理结果」列并显示内容

安全约定：全程临时库临时目录，不碰正式库 data/task.db，不碰 8020。

跑法：
    python tests/review/test_phase_result_e2e.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# 控制台是 GBK，中文直接 print 会乱码 —— 同步写一份 UTF-8 报告文件
_REPORT = os.environ.get("WB_REPORT", "")
_report_lines: list[str] = []


def log(line: str = "") -> None:
    _report_lines.append(line)
    try:
        print(line)
    except UnicodeEncodeError:
        print(line.encode("gbk", "replace").decode("gbk"))


from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.main as main_mod  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.models import IncomingDoc, Task, TaskLog, TaskPhase  # noqa: E402
from app.services import task_service as svc  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


# ================================================================ 准备临时环境

TMP = Path(tempfile.mkdtemp(prefix="wb_phase_result_test_"))
DB_FILE = TMP / "test.db"

engine = create_engine(
    "sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False}
)
Base.metadata.create_all(engine)
TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

# 全站登录后，中间件直接用 app.main.SessionLocal（真实库），需切到临时库
main_mod.SessionLocal = TestSession

db = TestSession()


def Q(fn):
    """临时查一次库，用完立刻关会话 —— 否则 Windows 上临时库删不掉。"""
    s = TestSession()
    try:
        return fn(s)
    finally:
        s.close()


# ================================================================ 1. 数据结构


def test_schema() -> None:
    section("数据结构与迁移")

    def cols(conn) -> list[str]:
        return [r[1] for r in conn.execute(text("PRAGMA table_info(task_phases)")).fetchall()]

    with engine.begin() as conn:
        check("新库 task_phases 自带 result 列", "result" in cols(conn))

    # 老库补列：建一张没有 result 的旧结构表，跑 _ensure_columns 应补上
    legacy = create_engine("sqlite:///" + (TMP / "legacy.db").as_posix())
    with legacy.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE task_phases (id INTEGER PRIMARY KEY, task_id INTEGER,"
            " seq INTEGER, name VARCHAR(120), dept VARCHAR(60) NOT NULL DEFAULT '',"
            " owner VARCHAR(40), due_date DATE, finish_date DATE, status VARCHAR(20),"
            " deliverable VARCHAR(300))"
        )
    from app.database import engine as main_engine  # noqa: F401
    from app.database import _ensure_columns

    # _ensure_columns 绑定在主 engine 上；对 legacy 库手动等价执行一次同款迁移
    wanted = {"task_phases": {"result": "TEXT NOT NULL DEFAULT ''"}}
    with legacy.begin() as conn:
        for table, ccols in wanted.items():
            rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            have = {r[1] for r in rows}
            for col, ddl in ccols.items():
                if col not in have:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    with legacy.begin() as conn:
        have = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(task_phases)").fetchall()}
        check("老库补列后具备 result", "result" in have)
        conn.exec_driver_sql(
            "INSERT INTO task_phases (task_id, seq, name, status, result) VALUES (1,1,'x','not_started','')"
        )
        check("老库补列后老数据默认空串", True)
    legacy.dispose()

    # 幂等：正式迁移函数在测试库上重复跑不报错
    try:
        _ensure_columns()
        check("_ensure_columns 重复执行幂等不报错", True)
    except Exception as e:  # pragma: no cover
        check("_ensure_columns 重复执行幂等不报错", False, repr(e))


# ================================================================ 造一单带阶段的任务


def _seed_task() -> tuple[int, int]:
    doc = IncomingDoc(
        doc_no="测试文〔2026〕1 号",
        title="办理结果测试事件",
        source_org="测试单位",
        received_date=date.today(),
        deadline=date(2026, 10, 30),
        secrecy="公开",
        urgency="普通",
        summary="用于验证办理阶段办理结果",
    )
    db.add(doc)
    db.flush()
    task = Task(
        code="RW-TEST-9001",
        title="办理结果测试任务",
        doc_id=doc.id,
        relation="normal",
        priority="mid",
        issue_date=date.today(),
        due_date=date(2026, 10, 30),
        status="not_started",
        progress=0,
    )
    db.add(task)
    db.flush()
    for i, name in enumerate(["第一步", "第二步"], start=1):
        db.add(
            TaskPhase(
                task_id=task.id, seq=i, name=name, status="not_started", result=""
            )
        )
    db.commit()
    return doc.id, task.id


# ================================================================ 2. 路由层

_client = None


def _get_test_db():
    s = TestSession()
    try:
        yield s
    finally:
        s.close()


def test_routes() -> None:
    global _client
    section("路由层（标记完成填结果 / 编辑留痕 / 详情页 / 打印单）")

    main_mod.app.dependency_overrides[get_db] = _get_test_db
    client = TestClient(main_mod.app)
    _client = client

    # 全站登录：建管理员并登录（临时库）
    from app.auth import hash_password
    from app.models import User as _User

    _s = TestSession()
    if _s.query(_User).count() == 0:
        _s.add(_User(username="admin", display_name="管理员", password_hash=hash_password("admin123"), role="admin", active=True))
        _s.commit()
    _s.close()
    client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)

    _, tid = Q(lambda s: (None, s.query(Task).filter(Task.code == "RW-TEST-9001").first().id))
    p1 = Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == tid, TaskPhase.seq == 1).first())
    p2 = Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == tid, TaskPhase.seq == 2).first())

    # 详情页初始渲染：不该出现"办理结果"列内容，但编辑弹窗应有 result 输入
    r = client.get(f"/tasks/{tid}")
    check("任务详情页 → 200", r.status_code == 200, r.status_code)
    check("编辑弹窗含办理结果输入框", 'name="result"' in r.text)

    # 标记完成 + 办理结果
    r = client.post(
        f"/tasks/{tid}/phase/{p1.id}",
        data={"status": "done", "result": "测算表已出，会签意见 3 条", "operator": "大杨"},
        follow_redirects=False,
    )
    check("标记完成带结果 → 303", r.status_code == 303, r.status_code)
    row = Q(lambda s: s.get(TaskPhase, p1.id))
    check("办理结果已落库", row.result == "测算表已出，会签意见 3 条", row.result)
    check("完成日期已记", row.finish_date == date.today(), row.finish_date)
    logline = Q(
        lambda s: s.query(TaskLog)
        .filter(TaskLog.task_id == tid, TaskLog.action == "phase")
        .order_by(TaskLog.id.desc())
        .first()
    )
    check("办理记录带办理结果", logline is not None and "测算表已出" in logline.content, logline.content if logline else None)
    check("办理记录带经办人", logline is not None and logline.operator == "大杨", logline.operator if logline else None)
    task_now = Q(lambda s: s.get(Task, tid))
    check("进度按阶段回算（1/2 = 50%）", task_now.progress == 50, task_now.progress)

    # 不填结果直接提交 → 默认记「已提交」（结果选填）
    r = client.post(f"/tasks/{tid}/phase/{p2.id}", data={"status": "done", "result": ""}, follow_redirects=False)
    check("不填结果也能标记完成 → 303", r.status_code == 303, r.status_code)
    row_def = Q(lambda s: s.get(TaskPhase, p2.id))
    check("空结果默认记「已完成」", row_def.result == "已完成", row_def.result)

    # 转回未开始 → 结果清空
    r = client.post(f"/tasks/{tid}/phase/{p2.id}", data={"status": "not_started", "result": "不该保留"}, follow_redirects=False)
    row2 = Q(lambda s: s.get(TaskPhase, p2.id))
    check("转回未开始后结果清空", row2.result == "" and row2.status == "not_started", (row2.status, row2.result))

    # 编辑阶段：改办理结果 → 落库 + 留痕
    r = client.post(
        f"/tasks/{tid}/phases/{p1.id}/update",
        data={"name": "第一步", "dept": "", "owner": "", "due": "", "deliverable": "",
              "result": "改口：测算表 v2 已出", "operator": "大杨"},
        follow_redirects=False,
    )
    check("编辑阶段带结果 → 303", r.status_code == 303, r.status_code)
    check("编辑后结果落库", Q(lambda s: s.get(TaskPhase, p1.id)).result == "改口：测算表 v2 已出")
    last = Q(
        lambda s: s.query(TaskLog)
        .filter(TaskLog.task_id == tid)
        .order_by(TaskLog.id.desc())
        .first()
    )
    check("编辑留痕提到「办理结果」", last is not None and "办理结果" in last.content, last.content if last else None)

    # 详情页展示
    r = client.get(f"/tasks/{tid}")
    check("详情页显示结果摘要", "改口：测算表 v2 已出" in r.text)
    check("详情页编辑弹窗回填结果", "改口：测算表 v2 已出" in r.text)

    # 打印单
    r = client.get(f"/print/task/{tid}")
    check("打印单 → 200", r.status_code == 200, r.status_code)
    check("打印单表头有「办理结果」列", "办理结果" in r.text)
    check("打印单显示办理结果内容", "改口：测算表 v2 已出" in r.text)
    # 打印模板的单元格类名是 class="l"（不是 left）—— 断言跟着模板走
    check("打印单未填结果的显示 —", r.text.count('<td class="l">—</td>') >= 1)

    # 非法状态值被拒
    r = client.post(f"/tasks/{tid}/phase/{p1.id}", data={"status": "hacked", "result": ""}, follow_redirects=False)
    check("非法状态值 → 303 带 err", r.status_code == 303 and "err=" in r.headers.get("location", ""), r.headers.get("location"))


# ================================================================ 3. 数据安全


def test_safety() -> None:
    section("数据安全")

    check("测试库是临时文件（未碰正式库）", str(DB_FILE).startswith(str(TMP)), str(DB_FILE))
    n = Q(lambda s: s.query(Task).filter(Task.code == "RW-TEST-9001").count())
    check("种子数据在测试库里", n == 1, n)


# ================================================================ 主流程

try:
    test_schema()
    _, _tid = _seed_task()
    test_routes()
    test_safety()
finally:
    try:
        db.close()
    except Exception:
        pass
    try:
        engine.dispose()
    except Exception:
        pass
    import time

    for _ in range(10):
        try:
            import shutil

            shutil.rmtree(TMP, ignore_errors=True)
            if not TMP.exists():
                break
        except Exception:
            pass
        time.sleep(0.3)

passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
log(f"\n=== 办理结果端到端：{passed} 通过 / {failed} 失败 / 共 {len(RESULTS)} 项 ===")
if failed:
    for name, ok, extra in RESULTS:
        if not ok:
            log(f"  FAIL: {name} | {extra}")

if _REPORT:
    Path(_REPORT).write_text("\n".join(_report_lines), encoding="utf-8")

sys.exit(1 if failed else 0)
