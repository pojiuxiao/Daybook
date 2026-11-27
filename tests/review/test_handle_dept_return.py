"""拆解任务「办理科室」字段 + 审核退回（必填原因 / 退回到指定阶段）端到端验证。

临时库，不碰正式库、不碰 8020。

覆盖：
- 拆解提交带 handle_dept（办理科室），落库正确、详情页可见
- 审核退回必须写明原因（空原因被拦，状态不变）
- 退回带原因 → 状态回到「办理中」
- 退回可指定阶段：该阶段及其之后重置，之前的阶段保留

跑法：
    python tests/review/test_handle_dept_return.py
    （用 envs/default 的 python，需 httpx）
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
from app.models import (  # noqa: E402
    Department,
    IncomingDoc,
    Staff,
    Task,
    TaskLog,
    TaskPhase,
    User,
)
from app.services import admin_service as adm  # noqa: E402
from app.services import task_service as svc  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


TMP = Path(tempfile.mkdtemp(prefix="wb_hdret_test_"))
DB_FILE = TMP / "test.db"

engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DB_PATH = DB_FILE


def new_session():
    return dbmod.SessionLocal()


def seed(db) -> dict:
    for name in ("信息科", "医保办"):
        if db.query(Department).filter_by(name=name).first() is None:
            db.add(Department(name=name, sort=0))
    db.flush()

    def get_staff(name, dept, role):
        s = db.query(Staff).filter_by(name=name, dept=dept).first()
        if s is None:
            s = Staff(name=name, dept=dept, role=role)
            db.add(s)
            db.flush()
        return s

    sa = get_staff("大杨", "信息科", "supervisor")
    ha = get_staff("小李", "信息科", "handler")
    sb = get_staff("王主任", "医保办", "supervisor")

    def get_user(uname, **kw):
        u = db.query(User).filter_by(username=uname).first()
        if u is None:
            u = User(username=uname, **kw)
            db.add(u)
            db.flush()
        else:
            for k, v in kw.items():
                setattr(u, k, v)
        return u

    u_admin = get_user("admin", password_hash=hash_password("admin123"), role="admin",
                       display_name="管理员", staff_id=None)
    u_hanA = get_user("xiaoli", password_hash=hash_password("pw123"), role="user",
                      display_name="小李", staff_id=ha.id)
    db.commit()

    # 一个事件（用来拆解任务）
    doc = IncomingDoc(title="测试事件-办理科室", received_date=date.today(), source_org="测试单位")
    db.add(doc)
    db.flush()
    db.commit()
    return {"admin": u_admin, "hanA": u_hanA, "sa": sa, "ha": ha, "sb": sb, "doc": doc}


def login(c: TestClient, username: str, password: str):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def main() -> None:
    dbmod.init_db()
    db = new_session()
    people = seed(db)
    db.close()

    c = TestClient(main_mod.app)

    section("登录")
    r = login(c, "admin", "admin123")
    check("管理员登录成功", r.status_code in (302, 303), f"status={r.status_code}")

    db = new_session()
    doc = db.get(IncomingDoc, people["doc"].id)

    section("拆解任务带「办理科室」并落库")
    r = c.post(
        f"/docs/{doc.id}/tasks",
        data={
            "title": "测试子任务-办理科室",
            "dept": "信息科",
            "handle_dept": "医保办",
            "owner": "小李",
            "due": "2099-12-31",
            "priority": "mid",
            "content": "子任务内容",
        },
        follow_redirects=False,
    )
    check("拆解提交后 303 跳转", r.status_code in (302, 303), f"status={r.status_code}")
    # 取刚建的任务
    task = db.query(Task).filter_by(doc_id=doc.id, title="测试子任务-办理科室").first()
    check("子任务已创建", task is not None)
    if task:
        check("办理科室(handle_dept)落库=医保办", task.handle_dept == "医保办", f"got={task.handle_dept!r}")
        # 详情页可见
        td = c.get(f"/tasks/{task.id}")
        check("任务详情页渲染 200", td.status_code == 200, f"status={td.status_code}")
        check("详情页显示办理科室=医保办", "医保办" in td.text)
        check("详情页含退回弹窗(returnDlg)", 'id="returnDlg"' in td.text)
        check("详情页退回弹窗含 return_step 下拉", "return_step" in td.text)

    section("审核退回必须写明原因")
    # 先把任务推到 reviewing：not_started -> doing -> reviewing
    r1 = c.post(f"/tasks/{task.id}/status", data={"to": "doing"}, follow_redirects=False)
    check("提交 to=doing 跳转", r1.status_code in (302, 303), f"status={r1.status_code}")
    db.refresh(task)
    check("to=doing 后状态=doing", task.status == "doing", f"status={task.status}")
    r2 = c.post(f"/tasks/{task.id}/status", data={"to": "reviewing"}, follow_redirects=False)
    db.refresh(task)
    check("to=reviewing 后状态=reviewing", task.status == "reviewing", f"status={task.status}")

    # 空原因退回：应被拦截，状态不变
    r3 = c.post(f"/tasks/{task.id}/status", data={"to": "return", "return_reason": ""},
                follow_redirects=False)
    db.refresh(task)
    check("空原因退回被拦(303+err)", r3.status_code in (302, 303) and "err=" in r3.headers.get("location", ""),
           f"loc={r3.headers.get('location','')}")
    check("空原因退回后状态仍为 reviewing", task.status == "reviewing", f"status={task.status}")

    # 带原因退回：状态回到 doing
    r4 = c.post(f"/tasks/{task.id}/status",
                data={"to": "return", "return_reason": "材料不齐，请补充", "return_step": ""},
                follow_redirects=False)
    db.refresh(task)
    check("带原因退回后状态=doing", task.status == "doing", f"status={task.status}")
    last_log = (
        db.query(TaskLog)
        .filter_by(task_id=task.id)
        .order_by(TaskLog.id.desc())
        .first()
    )
    check("退回写入办理痕迹(return)且含原因",
          last_log is not None and last_log.action == "return" and "材料不齐" in (last_log.content or ""),
          f"action={getattr(last_log,'action',None)}")

    section("退回指定阶段：之前阶段保留，之后重置")
    # 给任务铺 3 个阶段
    phs = []
    for i, nm in enumerate(["收文", "办理", "上报"], start=1):
        ph = TaskPhase(task_id=task.id, seq=i, name=nm, status="done" if i < 3 else "doing")
        db.add(ph)
        phs.append(ph)
    db.commit()
    db.refresh(task)
    target = phs[1]  # 办理(seq=2)
    check("阶段 id 已分配", target.id is not None, f"id={target.id}")
    # 推到 reviewing 再退回至「办理」阶段
    c.post(f"/tasks/{task.id}/status", data={"to": "doing"}, follow_redirects=False)
    c.post(f"/tasks/{task.id}/status", data={"to": "reviewing"}, follow_redirects=False)
    db.refresh(task)
    r5 = c.post(f"/tasks/{task.id}/status",
                data={"to": "return", "return_reason": "退回到办理阶段重办", "return_step": str(target.id)},
                follow_redirects=False)
    # 用全新会话读取，避免本会话缓存的旧值（HTTP 请求在另一会话改了库并提交）
    db.close()
    db = new_session()
    task_fresh = db.get(Task, task.id)
    phs_after = {p.seq: p.status for p in db.query(TaskPhase).filter_by(task_id=task.id).all()}
    check("退回指定阶段后状态=doing", task_fresh.status == "doing", f"status={task_fresh.status}")
    check("退回后 seq<2 的阶段保留(done)", phs_after.get(1) == "done", f"seq1={phs_after.get(1)}")
    check("退回后 seq>=2 的阶段重置(not_started)",
          phs_after.get(2) == "not_started" and phs_after.get(3) == "not_started",
          f"seq2={phs_after.get(2)},seq3={phs_after.get(3)}")
    db.close()

    # 汇总
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    log("\n========== 汇总 ==========")
    log(f"{passed}/{total} 通过")
    if passed != total:
        log("存在失败项，详情见上方 FAIL。")
        sys.exit(1)
    log("全部通过。")


if __name__ == "__main__":
    main()
