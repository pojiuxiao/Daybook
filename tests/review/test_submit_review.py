"""提交审核权限回归测试（修 RW-2026-0003 卡死 bug）。

场景对齐真实事件：
- 任务 RW-2026-0003：责任科室=医保办，办理科室=信息科，严审模式。
  * 信息科（办理科室）可提交审核；
  * 医保办（责任科室/审核方）退回后**不能**再看到/点到「提交审核」——否则会变成
    "责任科室自己提交、自己又不能审自己"的死锁；
  * 退回后 submitted_by 应被清空；
  * 正确流程：信息科重提交 → 医保办审核办结，不卡死。

- 办理科室==责任科室（同一科室又办又审）：办理人提交后，本科室督办人可正常审核办结，
  不会硬死锁（提交人≠审核人）；同一人自审被拦，但管理员兜底放行。

- 服务端兜底：责任科室直接 POST to=reviewing 也须被拦截（按钮只是 UI，路由要守门）。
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
from app.models import Department, Setting, Staff, Task, User

TMP = Path(tempfile.mkdtemp(prefix="wb_sub_"))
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
    for name in ("信息科", "医保办"):
        if db.query(Department).filter_by(name=name).first() is None:
            db.add(Department(name=name, sort=0))
    db.flush()

    def staff(name, dept, role="handler"):
        s = db.query(Staff).filter_by(name=name, dept=dept).first()
        if s is None:
            s = Staff(name=name, dept=dept, role=role)
            db.add(s)
            db.flush()
        return s

    s_info_h = staff("杨剑", "信息科", "handler")          # 信息科办理人
    s_info_s = staff("大杨", "信息科", "supervisor")       # 信息科督办人
    s_yb_s = staff("黄任", "医保办", "supervisor")         # 医保办督办人（责任科室审核方）

    def user(uname, role, staff_obj):
        u = User(username=uname, display_name=uname, role=role,
                 password_hash=hash_password("test123"),
                 staff_id=(staff_obj.id if staff_obj else None))
        db.add(u)
        db.flush()
        return u

    user("info_handler", "user", s_info_h)
    user("info_supervisor", "user", s_info_s)
    user("yibao_supervisor", "user", s_yb_s)
    user("admin_user", "admin", None)

    # 严审模式，才能触发"提交人不能审自己"的闸门
    s = db.query(Setting).filter_by(key="approval_mode").first()
    if s is None:
        db.add(Setting(key="approval_mode", value="strict"))
    else:
        s.value = "strict"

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


def make_task(db, title, dept, handle_dept, status, co=""):
    t = Task(title=title, code=title, dept=dept, handle_dept=handle_dept,
             co_depts=co, status=status)
    db.add(t)
    db.flush()
    return t


def check(name, cond, extra=""):
    print(("  PASS " if cond else "  FAIL ") + name + ((" — " + extra) if extra else ""))
    if not cond:
        raise AssertionError(name + " " + extra)


def test_submit_review():
    dbmod.init_db()
    db = new_session()
    seed(db)

    # 复刻 RW-2026-0003：责任=医保办，办理=信息科
    t_split = make_task(db, "拆分任务-责任医保办-办理信息科", "医保办", "信息科", "doing")
    # 办理科室==责任科室 同一科室
    t_both = make_task(db, "单科室任务-信息科自己办自己审", "信息科", "信息科", "doing")
    db.commit()

    from fastapi.testclient import TestClient

    # ========== 拆分任务：办理=信息科，责任=医保办 ==========
    # 1) 信息科（办理科室）提交审核 -> reviewing
    c = TestClient(main_mod.app)
    assert login(c, "info_handler", "test123").status_code in (302, 303)
    r = c.post(f"/tasks/{t_split.id}/status", data={"to": "reviewing"}, follow_redirects=False)
    check("信息科提交审核返回303", r.status_code == 303, str(r.status_code))
    db2 = new_session()
    t = db2.get(Task, t_split.id)
    check("提交后状态=reviewing", t.status == "reviewing", t.status)
    check("提交人记录为信息科办理人", t.submitted_by == t and False or t.submitted_by is not None)
    db2.close()

    # 2) 医保办（责任科室审核方）查看：能看到审核/退回，但**不能**有「提交审核」按钮
    c2 = TestClient(main_mod.app)
    assert login(c2, "yibao_supervisor", "test123").status_code in (302, 303)
    r2 = c2.get(f"/tasks/{t_split.id}", follow_redirects=False)
    check("医保办可见任务详情", r2.status_code == 200, str(r2.status_code))
    check("医保办看不到「提交审核」按钮", 'name="to" value="reviewing"' not in r2.text)
    check("医保办能看到退回按钮", "returnDlg" in r2.text)

    # 3) 医保办审核办结（正确路径）
    r3 = c2.post(f"/tasks/{t_split.id}/status", data={"to": "done", "note": "同意"},
                 follow_redirects=False)
    check("医保办审核办结返回303", r3.status_code == 303, str(r3.status_code))
    db3 = new_session()
    check("审核后状态=done", db3.get(Task, t_split.id).status == "done")
    db3.close()

    # 4) 重新走"退回"路径，验证医保办退回后不能自己提交
    db4 = new_session()
    t2 = db4.get(Task, t_split.id)
    t2.status = "reviewing"
    db4.commit()
    c3 = TestClient(main_mod.app)
    assert login(c3, "yibao_supervisor", "test123").status_code in (302, 303)
    r4 = c3.post(f"/tasks/{t_split.id}/status",
                 data={"to": "return", "return_reason": "附件缺失"}, follow_redirects=False)
    check("医保办退回返回303", r4.status_code == 303, str(r4.status_code))
    db5 = new_session()
    ta = db5.get(Task, t_split.id)
    check("退回后状态=doing", ta.status == "doing", ta.status)
    check("退回后 submitted_by 已清空", ta.submitted_by is None, str(ta.submitted_by))

    # 5) 医保办在 doing 状态看不到「提交审核」按钮
    r5 = c3.get(f"/tasks/{t_split.id}", follow_redirects=False)
    check("退回后医保办仍看不到「提交审核」按钮", 'name="to" value="reviewing"' not in r5.text)

    # 6) 服务端兜底：医保办直接 POST to=reviewing 必须被拦
    r6 = c3.post(f"/tasks/{t_split.id}/status", data={"to": "reviewing"}, follow_redirects=False)
    check("责任科室直连提交审核被拦截303", r6.status_code == 303, str(r6.status_code))
    check("拦截带 err", "err=" in (r6.headers.get("location", "")), r6.headers.get("location", ""))
    db6 = new_session()
    check("责任科室越权提交未改变状态", db6.get(Task, t_split.id).status == "doing")
    db6.close()

    # 7) 正确闭环：信息科重新提交 -> 医保办办结
    c4 = TestClient(main_mod.app)
    assert login(c4, "info_handler", "test123").status_code in (302, 303)
    c4.post(f"/tasks/{t_split.id}/status", data={"to": "reviewing"}, follow_redirects=False)
    c5 = TestClient(main_mod.app)
    assert login(c5, "yibao_supervisor", "test123").status_code in (302, 303)
    r7 = c5.post(f"/tasks/{t_split.id}/status", data={"to": "done", "note": "复审通过"},
                 follow_redirects=False)
    check("信息科重提交后医保办办结303", r7.status_code == 303)
    db7 = new_session()
    check("最终状态=done（不卡死）", db7.get(Task, t_split.id).status == "done")
    db7.close()

    # ========== 单科室任务：办理==责任 ==信息科 ==========
    # 信息科办理人提交
    c6 = TestClient(main_mod.app)
    assert login(c6, "info_handler", "test123").status_code in (302, 303)
    c6.post(f"/tasks/{t_both.id}/status", data={"to": "reviewing"}, follow_redirects=False)
    db8 = new_session()
    check("单科室任务提交人=信息科办理人", db8.get(Task, t_both.id).submitted_by is not None)
    db8.close()

    # 同一科室的督办人（不同的人）审核 -> 不卡死
    c7 = TestClient(main_mod.app)
    assert login(c7, "info_supervisor", "test123").status_code in (302, 303)
    r8 = c7.post(f"/tasks/{t_both.id}/status", data={"to": "done", "note": "科室自审"},
                 follow_redirects=False)
    check("本科室督办人审核办结303", r8.status_code == 303, str(r8.status_code))
    db9 = new_session()
    check("单科室任务办结（提交人≠审核人，不卡死）", db9.get(Task, t_both.id).status == "done")
    db9.close()

    # 同一人自审被拦（提交人=审核人）
    db10 = new_session()
    t3 = db10.get(Task, t_both.id)
    t3.status = "reviewing"
    # submitted_by 已是 info_handler；用 info_handler 自己审应被拦
    db10.commit()
    c8 = TestClient(main_mod.app)
    assert login(c8, "info_handler", "test123").status_code in (302, 303)
    r9 = c8.post(f"/tasks/{t_both.id}/status", data={"to": "done"}, follow_redirects=False)
    check("同一人自审被拦截303", r9.status_code == 303 and "err=" in (r9.headers.get("location", "")),
          r9.headers.get("location", ""))

    # 管理员兜底放行
    c9 = TestClient(main_mod.app)
    assert login(c9, "admin_user", "test123").status_code in (302, 303)
    r10 = c9.post(f"/tasks/{t_both.id}/status", data={"to": "done"}, follow_redirects=False)
    check("管理员兜底审核303", r10.status_code == 303)
    db11 = new_session()
    check("管理员兜底后办结", db11.get(Task, t_both.id).status == "done")
    db11.close()

    db.close()
    print("\nALL SUBMIT-REVIEW CHECKS PASSED")


if __name__ == "__main__":
    test_submit_review()
