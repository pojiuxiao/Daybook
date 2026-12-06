"""任务催办回归测试：由责任科室人员发起，记入办理痕迹并计数。

- 责任科室普通用户(role=user)：可对本科室未办结任务催办，次数 +1。
- 他科普通用户：催办被拦截（err）。
- 管理员：可催办（督办管理方放行）。
- 已办结/已归档任务：催办被拦截（无需催办）。
- 催办动作写入 task_logs（action='urge'），进办理痕迹。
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

TMP = Path(tempfile.mkdtemp(prefix="wb_urge_"))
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
    for name in ("信息科", "医保办"):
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

    s_info = staff("张三", "信息科")
    staff("李四", "医保办")

    def user(uname, role, staff_obj):
        u = User(username=uname, display_name=uname, role=role,
                 password_hash=hash_password("test123"),
                 staff_id=(staff_obj.id if staff_obj else None))
        db.add(u)
        db.flush()
        return u

    user("info_user", "user", s_info)        # 信息科普通用户
    user("other_user", "user", staff("李四", "医保办"))  # 医保办普通用户
    user("admin_user", "admin", None)

    # 2026-12-06 全站模块授权：测试库不跑迁移，按 m_0020 口径全开
    # （否则普通用户连 /tasks/{id}/urge 都会被模块守卫 303 掉）
    from app.models import MODULE_CODES, DeptModule, StaffModule

    for d in db.query(Department).all():
        for m in MODULE_CODES:
            if db.query(DeptModule).filter_by(dept=d.name, module=m).first() is None:
                db.add(DeptModule(dept=d.name, module=m))
    for s in db.query(Staff).all():
        for m in MODULE_CODES:
            if db.query(StaffModule).filter_by(staff_id=s.id, module=m).first() is None:
                db.add(StaffModule(staff_id=s.id, module=m))
    db.commit()


def make_task(db, title, dept, status):
    t = Task(title=title, code=title, dept=dept, handle_dept=dept, status=status)
    db.add(t)
    db.flush()
    return t


def check(name, cond, extra=""):
    print(("  PASS " if cond else "  FAIL ") + name + ((" — " + extra) if extra else ""))
    if not cond:
        raise AssertionError(name + " " + extra)


def test_urge():
    dbmod.init_db()
    db = new_session()
    seed(db)

    t_info = make_task(db, "催办任务-信息科", "信息科", "doing")
    t_done = make_task(db, "已办结任务-信息科", "信息科", "done")
    db.commit()

    from fastapi.testclient import TestClient
    c = TestClient(main_mod.app)

    # ---- 责任科室普通用户：可催办 ----
    assert login(c, "info_user", "test123").status_code in (302, 303)
    r = c.post(f"/tasks/{t_info.id}/urge", data={"note": "请尽快"}, follow_redirects=False)
    check("责任科室用户催办返回303", r.status_code == 303, f"code={r.status_code}")
    check("催办成功带msg", "msg=" in (r.headers.get("location", "")), r.headers.get("location", ""))
    db2 = new_session()
    t = db2.get(Task, t_info.id)
    check("催办次数=1", t.urge_count == 1, f"count={t.urge_count}")
    check("最近催办人已记录", (t.urged_by or "") != "", f"by={t.urged_by}")
    check("最近催办时间已记录", t.last_urge_at is not None)
    logs = db2.query(__import__("app.models", fromlist=["TaskLog"]).TaskLog).filter_by(task_id=t_info.id).all()
    check("办理痕迹含urge", any(l.action == "urge" for l in logs))
    db2.close()

    # ---- 他科普通用户：被拦截（科室可见性先一步拦在门外，跳回 /；或 can_urge 拦下带 err）----
    c2 = TestClient(main_mod.app)
    assert login(c2, "other_user", "test123").status_code in (302, 303)
    r2 = c2.post(f"/tasks/{t_info.id}/urge", data={}, follow_redirects=False)
    loc2 = r2.headers.get("location", "")
    check("他科用户催办被拦截303", r2.status_code == 303, f"code={r2.status_code}")
    check("他科用户催办未越权", loc2 == "/" or "err=" in loc2, loc2)
    db3 = new_session()
    check("他科催办未改变计数", db3.get(Task, t_info.id).urge_count == 1)
    db3.close()

    # ---- 管理员：可催办 ----
    c3 = TestClient(main_mod.app)
    assert login(c3, "admin_user", "test123").status_code in (302, 303)
    r3 = c3.post(f"/tasks/{t_info.id}/urge", data={}, follow_redirects=False)
    check("管理员催办返回303", r3.status_code == 303)
    db4 = new_session()
    check("管理员催办后计数=2", db4.get(Task, t_info.id).urge_count == 2)
    db4.close()

    # ---- 已办结任务：不可催办 ----
    r4 = c3.post(f"/tasks/{t_done.id}/urge", data={}, follow_redirects=False)
    check("已办结任务催办被拦截", r4.status_code == 303 and "err=" in (r4.headers.get("location", "")),
          r4.headers.get("location", ""))
    db5 = new_session()
    check("已办结任务计数仍为0", db5.get(Task, t_done.id).urge_count == 0)
    db5.close()

    db.close()
    print("\nALL URGE CHECKS PASSED")


if __name__ == "__main__":
    test_urge()
