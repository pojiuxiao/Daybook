"""科室可见性回归测试：普通用户(role=user)只能看责任科室或办理科室是自己的任务。

- 普通用户：GET / 列表只含 (dept==本科室 or handle_dept==本科室) 的任务；
  直接 GET /tasks/{非本科室任务} 被 303 跳回列表；事件详情已拆任务表格同样过滤。
- 管理员/权限用户：看全部（不受限）。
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
from app.models import Department, IncomingDoc, Staff, Task, User
from app.services import admin_service as adm
from app.services import task_service as svc

TMP = Path(tempfile.mkdtemp(prefix="wb_dept_vis_"))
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
    for name in ("信息科", "医保办", "护理部"):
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
    staff("王五", "护理部")

    def user(uname, role, staff_obj):
        u = db.query(User).filter_by(username=uname).first()
        if u is None:
            u = User(username=uname, display_name=uname, role=role,
                     password_hash=hash_password("test123"),
                     staff_id=(staff_obj.id if staff_obj else None))
            db.add(u)
            db.flush()
        return u

    user("info_user", "user", s_info)
    user("admin_user", "admin", None)
    user("priv_user", "privileged", None)

    # 2026-12-06 全站模块授权：测试库不跑迁移，这里按 m_0020 口径全开
    # （所有科室 × 所有模块、所有人员 × 所有模块），否则普通用户连首页都会被降级。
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


def make_task(db, title, dept, handle_dept, status="not_started", doc_id=None):
    t = Task(title=title, code=title, dept=dept, handle_dept=handle_dept,
             status=status, doc_id=doc_id)
    db.add(t)
    db.flush()
    return t


def test_dept_visibility():
    dbmod.init_db()
    db = new_session()
    seed(db)

    # 任务：T1 信息科/信息科, T2 医保办/医保办, T3 护理部/信息科(办理科室命中),
    #       T4 护理部/护理部(全不命中)
    t1 = make_task(db, "任务T1-信息科责任办理", "信息科", "信息科")
    t2 = make_task(db, "任务T2-医保办责任办理", "医保办", "医保办")
    t3 = make_task(db, "任务T3-护理部责任信息科办理", "护理部", "信息科")
    t4 = make_task(db, "任务T4-护理部责任办理", "护理部", "护理部")

    # 事件 + 拆任务：D1 拆出信息科任务 + 医保办任务
    doc = IncomingDoc(title="事件D1", doc_no="D1")
    db.add(doc)
    db.flush()
    dt1 = make_task(db, "拆任务-信息科", "信息科", "信息科", doc_id=doc.id)
    dt2 = make_task(db, "拆任务-医保办", "医保办", "医保办", doc_id=doc.id)
    db.commit()

    from fastapi.testclient import TestClient
    c = TestClient(main_mod.app)

    # ---- 普通用户（信息科）----
    assert login(c, "info_user", "test123").status_code in (302, 303), "info_user 登录失败"

    r = c.get("/")
    body = r.text
    visible = {
        "T1": "任务T1-信息科责任办理" in body,
        "T2": "任务T2-医保办责任办理" in body,
        "T3": "任务T3-护理部责任信息科办理" in body,  # 办理科室=信息科 → 应可见
        "T4": "任务T4-护理部责任办理" in body,
    }
    assert visible["T1"] and visible["T3"], f"本科室相关任务未全部可见: {visible}"
    assert not visible["T2"] and not visible["T4"], f"非本科室任务被泄露: {visible}"

    # 统计卡与列表一致：普通用户应只统计到 2 条（T1+T3）
    # 简单校验总任务数文本不含 T2/T4 标题即可（上面已断言列表本身）

    # 直接访问无权任务 → 303 跳回（TestClient 默认跟随重定向，需显式关闭才能看到 303）
    r2 = c.get(f"/tasks/{t2.id}", follow_redirects=False)
    assert r2.status_code == 303, f"无权任务应被拦截 303，实际 {r2.status_code}"
    r3 = c.get(f"/tasks/{t4.id}", follow_redirects=False)
    assert r3.status_code == 303, f"无权任务应被拦截 303，实际 {r3.status_code}"

    # 访问有权任务 → 200
    r1 = c.get(f"/tasks/{t1.id}", follow_redirects=False)
    assert r1.status_code == 200, f"有权任务应 200，实际 {r1.status_code}"

    # 事件详情已拆任务表格过滤：只含信息科拆任务
    rd = c.get(f"/docs/{doc.id}")
    assert "拆任务-信息科" in rd.text, "事件详情应显示本科室拆任务"
    assert "拆任务-医保办" not in rd.text, "事件详情不应显示非本科室拆任务"

    # ---- 管理员 ----
    c2 = TestClient(main_mod.app)
    assert login(c2, "admin_user", "test123").status_code in (302, 303)
    ra = c2.get("/")
    abody = ra.text
    assert "任务T1-信息科责任办理" in abody
    assert "任务T2-医保办责任办理" in abody
    assert "任务T3-护理部责任信息科办理" in abody
    assert "任务T4-护理部责任办理" in abody, "管理员应看到全部任务"

    r_adm = c2.get(f"/tasks/{t2.id}")
    assert r_adm.status_code == 200, "管理员应能看到任意任务"

    # ---- 权限用户（privileged）----
    c3 = TestClient(main_mod.app)
    assert login(c3, "priv_user", "test123").status_code in (302, 303)
    rp = c3.get("/")
    pbody = rp.text
    assert "任务T2-医保办责任办理" in pbody and "任务T4-护理部责任办理" in pbody, \
        "权限用户应看全部任务"

    db.close()
    print("\nALL DEPT-VISIBILITY CHECKS PASSED")


if __name__ == "__main__":
    test_dept_visibility()
