"""私密事件可见性回归测试（2026-11-06 大杨定）。

- 私密事件：仅登记人本人 + 指定用户可见，其余人（含其他普通用户、其他特权用户）在列表/详情均不可见；管理员全局可见。
- 私密事件拆解的任务继承同一套限制：非允许用户看不到该任务（台账列表、任务详情 303 拦截、事件详情拆任务表都过滤）。
- 非私密事件照常所有人可见（不受私密逻辑影响）。
- 私密任务的可见性按「人」授权，与科室无关（指定用户即便科室不匹配也能看）。
"""
import sys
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
from app.models import Department, IncomingDoc, Staff, Task, User

TMP = Path(tempfile.mkdtemp(prefix="wb_private_"))
DB_FILE = TMP / "test.db"
engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal


def new_session():
    return dbmod.SessionLocal()


def login(c, username, password):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def seed(db):
    if db.query(Department).filter_by(name="信息科").first() is None:
        db.add(Department(name="信息科", sort=0))
    if db.query(Department).filter_by(name="医保办").first() is None:
        db.add(Department(name="医保办", sort=0))

    def staff(name):
        s = db.query(Staff).filter_by(name=name).first()
        if s is None:
            s = Staff(name=name, dept="信息科", role="handler")
            db.add(s)
            db.flush()
        return s

    def user(uname, role, staff_obj=None):
        if db.query(User).filter_by(username=uname).first() is None:
            db.add(User(username=uname, display_name=uname, role=role,
                       password_hash=hash_password("test123"),
                       staff_id=(staff_obj.id if staff_obj else None)))
        return db.query(User).filter_by(username=uname).first()

    # 2026-12-06 全站模块授权后，普通账号必须绑人员才可能有模块权限
    # （本用例测的是私密事件可见性，模块授权一律放行，否则 /docs 先被拦）
    user("alice", "user", staff("alice"))    # 登记人 / 私密事件创建者
    user("bob", "user", staff("bob"))        # 被指定可见的普通用户（不同科室视角）
    user("carol", "user", staff("carol"))    # 完全无关的普通用户
    user("admin_user", "admin")
    user("priv_user", "privileged")
    db.flush()

    from app.models import MODULE_CODES, DeptModule, StaffModule

    for m in MODULE_CODES:
        if db.query(DeptModule).filter_by(dept="信息科", module=m).first() is None:
            db.add(DeptModule(dept="信息科", module=m))
        for s in db.query(Staff).all():
            if db.query(StaffModule).filter_by(staff_id=s.id, module=m).first() is None:
                db.add(StaffModule(staff_id=s.id, module=m))
    db.flush()

    # 私密事件：alice 创建，指定 bob 可见
    priv_doc = IncomingDoc(title="私密专项", doc_no="私1", source_org="市局",
                           received_date=date(2026, 3, 1), created_by="alice",
                           is_private=True, allowed_viewers="bob")
    # 普通事件：alice 创建
    pub_doc = IncomingDoc(title="公开专项", doc_no="公1", source_org="市局",
                          received_date=date(2026, 3, 2), created_by="alice")
    db.add_all([priv_doc, pub_doc])
    db.flush()

    # 私密事件拆出的任务（继承私密）
    pt = Task(title="私密任务A", code="RW-2026-9001", dept="医保办", handle_dept="信息科",
              status="doing", doc_id=priv_doc.id, issue_date=date(2026, 3, 3),
              is_private=True, allowed_viewers="bob", created_by="alice")
    # 普通任务（无关用户可见性，仅科室）
    ot = Task(title="公开任务B", code="RW-2026-9002", dept="医保办", handle_dept="信息科",
              status="doing", doc_id=pub_doc.id, issue_date=date(2026, 3, 4))
    db.add_all([pt, ot])
    db.commit()
    return priv_doc, pub_doc, pt, ot


def check(name, cond, extra=""):
    print(("  PASS " if cond else "  FAIL ") + name + ((" — " + extra) if extra else ""))
    if not cond:
        raise AssertionError(name + " " + extra)


def test_private_event():
    dbmod.init_db()
    db = new_session()
    priv_doc, pub_doc, pt, ot = seed(db)
    pd_id, pub_id = priv_doc.id, pub_doc.id
    pt_id, ot_id = pt.id, ot.id
    db.close()

    from fastapi.testclient import TestClient
    c = TestClient(main_mod.app)

    # ---- 创建人 alice：能看到私密 + 公开 ----
    assert login(c, "alice", "test123").status_code in (302, 303)
    r = c.get("/docs")
    check("创建人能看到自己私密事件", "私密专项" in r.text)
    check("创建人能看到公开事件", "公开专项" in r.text)
    rd = c.get(f"/docs/{pd_id}", follow_redirects=False)
    check("创建人进私密详情 200", rd.status_code == 200)
    check("私密详情显示拆解任务", "私密任务A" in rd.text)
    ra = c.get("/", follow_redirects=False)
    check("创建人台账见私密任务", "私密任务A" in ra.text)

    # ---- 被指定用户 bob：能看到私密（按人授权，无关科室），看不到公开事件？公开事件所有人可见 ----
    c2 = TestClient(main_mod.app)
    assert login(c2, "bob", "test123").status_code in (302, 303)
    r2 = c2.get("/docs")
    check("指定用户能看到私密事件", "私密专项" in r2.text)
    rd2 = c2.get(f"/docs/{pd_id}", follow_redirects=False)
    check("指定用户进私密详情 200", rd2.status_code == 200)
    r2t = c2.get("/", follow_redirects=False)
    check("指定用户台账见私密任务", "私密任务A" in r2t.text)

    # ---- 无关用户 carol：看不到私密事件与私密任务 ----
    c3 = TestClient(main_mod.app)
    assert login(c3, "carol", "test123").status_code in (302, 303)
    r3 = c3.get("/docs")
    check("无关用户看不到私密事件", "私密专项" not in r3.text)
    check("无关用户仍能看公开事件", "公开专项" in r3.text)
    rd3 = c3.get(f"/docs/{pd_id}", follow_redirects=False)
    check("无关用户进私密详情被拦 303", rd3.status_code == 303)
    rt3 = c3.get(f"/tasks/{pt_id}", follow_redirects=False)
    check("无关用户进私密任务被拦 303", rt3.status_code == 303)
    r3t = c3.get("/", follow_redirects=False)
    check("无关用户台账不含私密任务", "私密任务A" not in r3t.text)
    check("无关用户台账含公开任务", "公开任务B" in r3t.text)

    # ---- 特权用户 priv_user：私密仅 admin 全局可见，privileged 等同普通受限 ----
    c4 = TestClient(main_mod.app)
    assert login(c4, "priv_user", "test123").status_code in (302, 303)
    r4 = c4.get("/docs")
    check("特权用户看不到他人私密事件", "私密专项" not in r4.text)
    rd4 = c4.get(f"/docs/{pd_id}", follow_redirects=False)
    check("特权用户进私密详情被拦 303", rd4.status_code == 303)

    # ---- 管理员：全局可见 ----
    c5 = TestClient(main_mod.app)
    assert login(c5, "admin_user", "test123").status_code in (302, 303)
    r5 = c5.get("/docs")
    check("管理员能看到私密事件", "私密专项" in r5.text)
    rd5 = c5.get(f"/docs/{pd_id}", follow_redirects=False)
    check("管理员进私密详情 200", rd5.status_code == 200)
    r5t = c5.get("/", follow_redirects=False)
    check("管理员台账见私密任务", "私密任务A" in r5t.text)

    print("\nALL PRIVATE-EVENT CHECKS PASSED")


if __name__ == "__main__":
    test_private_event()
