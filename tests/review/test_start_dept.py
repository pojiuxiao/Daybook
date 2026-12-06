"""开始办理按钮按科室开权限回归测试（2026-11-02 大杨定）。

- 仅**办理科室(handle_dept)**人员可点「开始办理」（not_started → doing）。
- **责任科室(dept)**没有「开始办理」按钮，只能看状态；后端裸 to=doing 也被拦。
- 同时是办理+责任科室（dept==handle_dept 且用户属该科室）自然有按钮。
- 管理员/权限用户作为督办管理方放行。
- 借「改进度」把未开始任务推入进行中，同样受办理科室权限约束。
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.models import Department, Staff, Task, User
from app.services import admin_service as adm

TMP = Path(tempfile.mkdtemp(prefix="wb_start_"))
DB_FILE = TMP / "test.db"
engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DB_PATH = DB_FILE


def new_session():
    return dbmod.SessionLocal()


def login(c, username, password):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def seed(db):
    for name in ("责任科", "办理科", "综合科"):
        if db.query(Department).filter_by(name=name).first() is None:
            db.add(Department(name=name, sort=0))
    db.flush()

    def staff(name, dept):
        s = db.query(Staff).filter_by(name=name, dept=dept).first()
        if s is None:
            s = Staff(name=name, dept=dept, role="handler")
            db.add(s)
            db.flush()
        return s

    s_zr = staff("责任人", "责任科")      # 责任科人员
    s_bl = staff("办理人", "办理科")      # 办理科人员
    s_zh = staff("综合人", "综合科")      # 综合科人员（同时是办理+责任科室场景）

    def user(uname, role, staff_obj):
        u = User(username=uname, display_name=uname, role=role,
                 password_hash=hash_password("test123"),
                 staff_id=(staff_obj.id if staff_obj else None))
        db.add(u)
        db.flush()
        return u

    user("zr_user", "user", s_zr)   # 责任科普通用户（非办理科室）
    user("bl_user", "user", s_bl)   # 办理科普通用户
    user("zh_user", "user", s_zh)   # 综合科普通用户（任务 dept==handle==综合科）
    user("admin_user", "admin", None)

    # 2026-12-06 全站模块授权：测试库不跑迁移，按 m_0020 口径全开
    from app.models import MODULE_CODES, DeptModule, StaffModule

    for d in db.query(Department).all():
        for m in MODULE_CODES:
            if db.query(DeptModule).filter_by(dept=d.name, module=m).first() is None:
                db.add(DeptModule(dept=d.name, module=m))
    for st in db.query(Staff).all():
        for m in MODULE_CODES:
            if db.query(StaffModule).filter_by(staff_id=st.id, module=m).first() is None:
                db.add(StaffModule(staff_id=st.id, module=m))
    db.commit()


def make_task(db, title, dept, handle, status):
    t = Task(title=title, code=title, dept=dept, handle_dept=handle, status=status)
    db.add(t)
    db.flush()
    return t


def check(name, cond, extra=""):
    print(("  PASS " if cond else "  FAIL ") + name + ((" — " + extra) if extra else ""))
    if not cond:
        raise AssertionError(name + " " + extra)


def test_start_dept():
    dbmod.init_db()
    db = new_session()
    seed(db)

    # 责任科 vs 办理科：两科室不同
    t_split = make_task(db, "分科任务", "责任科", "办理科", "not_started")
    # 综合科：同时是责任科室又是办理科室
    t_both = make_task(db, "综合任务", "综合科", "综合科", "not_started")
    # 管理员检查用：独立的未开始任务（不被前面用户改动过）
    t_admin = make_task(db, "管理员任务", "责任科", "办理科", "not_started")
    db.commit()

    from fastapi.testclient import TestClient
    c = TestClient(main_mod.app)

    # ---- 责任科用户：看不到开始办理按钮，且裸 to=doing 被拦 ----
    assert login(c, "zr_user", "test123").status_code in (302, 303)
    r = c.get(f"/tasks/{t_split.id}", follow_redirects=False)
    check("责任科用户能查看该任务", r.status_code == 200, f"code={r.status_code}")
    html = r.text
    check("责任科用户看不到开始办理表单", 'name="to" value="doing"' not in html)
    r2 = c.post(f"/tasks/{t_split.id}/status", data={"to": "doing"}, follow_redirects=False)
    check("责任科用户发起开始办理被拦(303+err)", r2.status_code == 303 and "err=" in (r2.headers.get("location", "")),
          r2.headers.get("location", ""))
    db2 = new_session()
    check("责任科用户开始后状态仍=未开始", db2.get(Task, t_split.id).status == "not_started")
    db2.close()

    # ---- 办理科用户：能看到并开始办理 ----
    c2 = TestClient(main_mod.app)
    assert login(c2, "bl_user", "test123").status_code in (302, 303)
    r3 = c2.get(f"/tasks/{t_split.id}", follow_redirects=False)
    check("办理科用户能看到开始办理表单", 'name="to" value="doing"' in r3.text)
    r4 = c2.post(f"/tasks/{t_split.id}/status", data={"to": "doing"}, follow_redirects=False)
    check("办理科用户开始办理返回303", r4.status_code == 303, f"code={r4.status_code}")
    db3 = new_session()
    check("办理科用户开始后状态=进行中", db3.get(Task, t_split.id).status == "doing")
    db3.close()

    # ---- 综合科用户（同时是责任+办理科室）：有按钮且能开始 ----
    c3 = TestClient(main_mod.app)
    assert login(c3, "zh_user", "test123").status_code in (302, 303)
    r5 = c3.get(f"/tasks/{t_both.id}", follow_redirects=False)
    check("综合科用户(双科)能看到开始办理表单", 'name="to" value="doing"' in r5.text)
    r6 = c3.post(f"/tasks/{t_both.id}/status", data={"to": "doing"}, follow_redirects=False)
    check("综合科用户(双科)开始办理返回303", r6.status_code == 303)
    db4 = new_session()
    check("综合科用户(双科)开始后状态=进行中", db4.get(Task, t_both.id).status == "doing")
    db4.close()

    # ---- 管理员：放行 ----
    c4 = TestClient(main_mod.app)
    assert login(c4, "admin_user", "test123").status_code in (302, 303)
    r7 = c4.get(f"/tasks/{t_admin.id}", follow_redirects=False)
    check("管理员能看到开始办理表单", 'name="to" value="doing"' in r7.text)

    # ---- 进度陷阱：责任科用户改进度不能把未开始推入进行中 ----
    t_new = make_task(db, "进度陷阱任务", "责任科", "办理科", "not_started")
    db.commit()
    c5 = TestClient(main_mod.app)
    assert login(c5, "zr_user", "test123").status_code in (302, 303)
    r8 = c5.post(f"/tasks/{t_new.id}/progress", data={"progress": 40, "operator": "zr"}, follow_redirects=False)
    check("责任科用户改进度返回303", r8.status_code == 303)
    db5 = new_session()
    tn = db5.get(Task, t_new.id)
    check("责任科用户改进度后状态仍=未开始(未越权开始)", tn.status == "not_started", f"status={tn.status}")
    check("责任科用户改进度后仍记录进度", tn.progress == 40, f"progress={tn.progress}")
    db5.close()

    # ---- 进度陷阱：办理科用户改进度可推入进行中 ----
    c6 = TestClient(main_mod.app)
    assert login(c6, "bl_user", "test123").status_code in (302, 303)
    r9 = c6.post(f"/tasks/{t_new.id}/progress", data={"progress": 50, "operator": "bl"}, follow_redirects=False)
    check("办理科用户改进度返回303", r9.status_code == 303)
    db6 = new_session()
    check("办理科用户改进度后状态=进行中", db6.get(Task, t_new.id).status == "doing")
    db6.close()

    db.close()
    print("\nALL START-DEPT CHECKS PASSED")


if __name__ == "__main__":
    test_start_dept()
