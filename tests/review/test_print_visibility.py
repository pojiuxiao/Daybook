"""打印稿可见性回归（2026-11-21 修复）：普通用户的打印稿必须与中心页同口径。

Bug 背景：print_list 按事件/按周期/年度台账三处调用 query_tasks 漏传 viewer_dept，
导致普通用户在打印稿里越权看到全科室任务（中心页 4 项、打印稿 5 项）。
本测试锁死：普通用户打印稿只含责任/办理科室是自己的任务，且任务数与中心页一致。
"""
import sys
import re
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.models import Department, IncomingDoc, Staff, Task, TaskDef, User

TMP = Path(tempfile.mkdtemp(prefix="wb_printvis_"))
DB_FILE = TMP / "test.db"
engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal


def new_session():
    return dbmod.SessionLocal()


def login(c, u, p):
    return c.post("/login", data={"username": u, "password": p}, follow_redirects=False)


def check(name, cond, extra=""):
    print(("  PASS " if cond else "  FAIL ") + name + ((" — " + extra) if extra else ""))
    if not cond:
        raise AssertionError(name + " " + extra)


def seed(db):
    for d in ("医保办", "信息科"):
        if db.query(Department).filter_by(name=d).first() is None:
            db.add(Department(name=d, sort=0))
    # 普通用户：绑"医保办"人员，科室由 Staff 派生；管理员：全局，不绑人员
    staff_yb = Staff(name="小王", dept="医保办", role="handler", active=True)
    db.add(staff_yb); db.flush()
    db.add(User(username="u_yb", display_name="医保办小王", role="user", staff_id=staff_yb.id,
                password_hash=hash_password("test123")))
    db.add(User(username="admin_v", display_name="管理员", role="admin",
                password_hash=hash_password("test123")))
    db.flush()
    doc = IncomingDoc(doc_no="医保〔2026〕1号", title="关于某专项检查的通知",
                      source_org="市医保局", received_date=date(2026, 3, 1))
    defn = TaskDef(name="月度自查上报", period="month", active=True)
    db.add_all([doc, defn]); db.flush()

    # 同一事件、同一周期定义下，各放一条本科室 + 一条外科室任务
    tasks = [
        Task(title="事件-本科室", code="EV-001", dept="医保办", status="doing",
             doc_id=doc.id, issue_date=date(2026, 3, 2)),
        Task(title="事件-外科室", code="EV-002", dept="信息科", status="doing",
             doc_id=doc.id, issue_date=date(2026, 3, 3)),
        Task(title="周期-本科室", code="DF-001", dept="医保办", status="done",
             def_id=defn.id, issue_date=date(2026, 4, 1)),
        Task(title="周期-外科室", code="DF-002", dept="信息科", status="done",
             def_id=defn.id, issue_date=date(2026, 4, 2)),
        Task(title="年度-本科室", code="YR-001", dept="医保办", status="not_started",
             issue_date=date(2026, 5, 1)),
        Task(title="年度-外科室", code="YR-002", dept="信息科", status="not_started",
             issue_date=date(2026, 5, 2)),
    ]
    db.add_all(tasks); db.commit()
    return doc, defn


def codes_in(html):
    """从打印稿 HTML 里抓任务编号（表格第一列区）。"""
    return set(re.findall(r"(?:EV|DF|YR)-\d{3}", html))


def test_visibility():
    dbmod.init_db()
    db = new_session()
    doc, defn = seed(db)
    doc_id, def_id = doc.id, defn.id
    db.close()

    from fastapi.testclient import TestClient
    c = TestClient(main_mod.app)

    # ---- 普通用户（医保办）：打印稿只含本科室 ----
    check("普通用户登录", login(c, "u_yb", "test123").status_code in (302, 303))
    for label, cp, pp in [
        ("按事件", f"/print/center?mode=event&doc_id={doc_id}", f"/print/list?doc_id={doc_id}"),
        ("按周期", f"/print/center?mode=def&def_id={def_id}", f"/print/list?def_id={def_id}"),
        ("年度台账", "/print/center?year=2026", "/print/list?year=2026"),
    ]:
        ch = c.get(cp, follow_redirects=False).text
        ph = c.get(pp, follow_redirects=False).text
        # 中心页用 /tasks/{id} 链接，打印稿用编号文本；统一转成编号集合比较
        center_codes = codes_in(ch)
        print_codes = codes_in(ph)
        check(f"{label} 中心页与打印稿编号集合一致", center_codes == print_codes,
              f"center={sorted(center_codes)} print={sorted(print_codes)}")
        outsider = {c for c in print_codes if c.endswith("-002")}
        check(f"{label} 打印稿不含外科室任务", not outsider, f"外科室编号={sorted(outsider)}")

    # ---- 管理员：三种打印稿都应看到全部（6 条）----
    c2 = TestClient(main_mod.app)
    check("管理员登录", login(c2, "admin_v", "test123").status_code in (302, 303))
    for label, pp, expect in [
        ("按事件", f"/print/list?doc_id={doc_id}", {"EV-001", "EV-002"}),
        ("按周期", f"/print/list?def_id={def_id}", {"DF-001", "DF-002"}),
        ("年度台账", "/print/list?year=2026", {"EV-001", "EV-002", "DF-001", "DF-002", "YR-001", "YR-002"}),
    ]:
        ph = c2.get(pp, follow_redirects=False).text
        check(f"管理员{label}打印稿含全部任务", codes_in(ph) == expect,
              f"codes={sorted(codes_in(ph))}")

    print("\nALL PRINT-VISIBILITY CHECKS PASSED")


if __name__ == "__main__":
    test_visibility()
