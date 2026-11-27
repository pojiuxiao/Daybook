"""审核模式（自审 / 严审）端到端验证 —— 临时库，不碰正式库、不碰 8020。

覆盖：
- 配置默认 self；后台 set/get 切换生效
- 自审模式：本科室人员可自审办结（含提交人自己）；别的科室记录可跳过审核直接办结
- 严审模式：须相关科室督办人会签；提交人不能自审；非相关科室督办人不能审；管理员可兜底
- 严审多科室：各配合科室督办人逐科会签，全部通过才办结

跑法：
    python tests/review/test_approval_e2e.py
"""

from __future__ import annotations

import os
import sys
import tempfile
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
from app.models import Department, Setting, Staff, Task, User  # noqa: E402
from app.services import approval as appr  # noqa: E402
from app.services import admin_service as adm  # noqa: E402
from app.services import task_service as svc  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


TMP = Path(tempfile.mkdtemp(prefix="wb_approval_test_"))
DB_FILE = TMP / "test.db"

engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
# 切到临时库：路由层 get_db 与中间件都读 app.database.SessionLocal 这个模块级对象
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DB_PATH = DB_FILE


def new_session():
    return dbmod.SessionLocal()


def seed(db) -> dict:
    # 科室
    for name in ("信息科", "医保办"):
        if db.query(Department).filter_by(name=name).first() is None:
            db.add(Department(name=name, sort=0))
    db.flush()
    # 人员（按 姓名+科室 去重）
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
    # 账号（按 username 去重；init_db 可能已建 admin，复用并强制密码）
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
    u_supA = get_user("dayang", password_hash=hash_password("pw123"), role="user",
                      display_name="大杨", staff_id=sa.id)
    u_hanA = get_user("xiaoli", password_hash=hash_password("pw123"), role="user",
                      display_name="小李", staff_id=ha.id)
    u_supB = get_user("wang", password_hash=hash_password("pw123"), role="user",
                      display_name="王主任", staff_id=sb.id)
    db.commit()
    return {
        "admin": u_admin, "supA": u_supA, "hanA": u_hanA, "supB": u_supB,
        "sa": sa, "ha": ha, "sb": sb,
    }


def make_task(db, owner_staff, dept="信息科", co_depts="", status="doing") -> Task:
    t = Task(
        code=svc.next_task_code(db),
        title="测试任务",
        content="x",
        deliverable="x",
        dept=dept,
        owner=owner_staff.name,
        co_depts=co_depts,
        priority="mid",
        status=status,
        progress=40,
    )
    db.add(t)
    db.flush()
    return t


def user_dict(u) -> dict:
    return {
        "id": u.id,
        "username": u.username,
        "display_name": u.display_name,
        "role": u.role,
        "staff_name": u.staff.name if u.staff else "",
        "dept": u.staff.dept if u.staff else "",
        "staff_role": (u.staff.role if u.staff else ""),
    }


def login(c: TestClient, username: str, password: str):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


# ================================================================ 主流程
def main() -> None:
    dbmod.init_db()
    db = new_session()
    people = seed(db)
    db.close()

    c = TestClient(main_mod.app)  # 不用 with：不触发 lifespan，不动正式库

    section("登录")
    r = login(c, "admin", "admin123")
    check("管理员登录成功", r.status_code in (302, 303), f"status={r.status_code}")

    # 四种账号的 user_dict（用 DB 现查，保证 staff_role 正确）
    db = new_session()
    u_admin = db.get(User, people["admin"].id)
    u_supA = db.get(User, people["supA"].id)
    u_hanA = db.get(User, people["hanA"].id)
    u_supB = db.get(User, people["supB"].id)
    d_admin = user_dict(u_admin)
    d_supA = user_dict(u_supA)
    d_hanA = user_dict(u_hanA)
    d_supB = user_dict(u_supB)

    section("配置：默认 self，可切换 strict")
    check("默认审核模式为 self", adm.get_approval_mode(db) == "self")
    adm.set_approval_mode(db, "strict")
    check("切换为 strict 生效", adm.get_approval_mode(db) == "strict")
    adm.set_approval_mode(db, "self")

    section("自审模式（self）")
    t_self = make_task(db, people["ha"], dept="信息科", status="doing")
    db.commit()
    # 本科室办理人自审：can_approve 通过
    ok, reason = appr.can_approve(db, d_hanA, t_self)
    check("自审：本科室人员可审核通过", ok, reason)
    # 提交审核（记录提交人）
    appr.submit_for_review(db, t_self, d_hanA)
    db.refresh(t_self)
    check("自审：提交审核后状态=reviewing", t_self.status == "reviewing")
    check("自审：记录提交人", t_self.submitted_by == d_hanA["id"])
    # 提交人自己也能审（self 模式允许自审）
    ok2, _ = appr.can_approve(db, d_hanA, t_self)
    check("自审：提交人本人可自审通过", ok2)
    res = appr.approve_task(db, t_self, d_hanA, comment="本科室自审")
    db.refresh(t_self)
    check("自审：审核通过 → 办结", res["ok"] and t_self.status == "done", str(res))
    # 别的科室记录：信息科的人做了一份"医保办"的记录，可直接办结（跳过审核）
    t_other = make_task(db, people["ha"], dept="医保办", status="doing")
    db.commit()
    ok3, reason3 = appr.can_approve(db, d_hanA, t_other)
    check("自审：别的科室记录可由记录人直接办结", ok3, reason3)

    section("严审模式（strict）")
    adm.set_approval_mode(db, "strict")
    t_strict = make_task(db, people["ha"], dept="信息科", status="doing")
    db.commit()
    # 提交审核
    appr.submit_for_review(db, t_strict, d_hanA)
    db.refresh(t_strict)
    check("严审：提交审核后状态=reviewing", t_strict.status == "reviewing")
    # 提交人自己不能审
    ok_s, reason_s = appr.can_approve(db, d_hanA, t_strict)
    check("严审：提交人不能自审", (not ok_s) and ("提交人" in reason_s), reason_s)
    # 非相关科室督办人不能审
    ok_b, reason_b = appr.can_approve(db, d_supB, t_strict)
    check("严审：非相关科室督办人不能审", (not ok_b) and ("相关科室" in reason_b), reason_b)
    # 相关科室督办人可审
    ok_a, _ = appr.can_approve(db, d_supA, t_strict)
    check("严审：相关科室督办人可审", ok_a)
    res_a = appr.approve_task(db, t_strict, d_supA, comment="信息科督办人会签")
    db.refresh(t_strict)
    check("严审：单科室督办人签批 → 办结", res_a["ok"] and t_strict.status == "done", str(res_a))
    # 管理员兜底
    t_admin = make_task(db, people["ha"], dept="信息科", status="doing")
    db.commit()
    appr.submit_for_review(db, t_admin, d_hanA)
    res_adm = appr.approve_task(db, t_admin, d_admin, comment="管理员兜底")
    db.refresh(t_admin)
    check("严审：管理员可兜底审核办结", res_adm["ok"] and t_admin.status == "done", str(res_adm))

    section("严审多科室会签")
    t_multi = make_task(db, people["ha"], dept="信息科", co_depts="医保办", status="doing")
    db.commit()
    appr.submit_for_review(db, t_multi, d_hanA)
    db.refresh(t_multi)
    # 信息科督办人签批：仍待医保办
    res_a2 = appr.approve_task(db, t_multi, d_supA, comment="信息科签批")
    db.refresh(t_multi)
    check("严审多科室：信息科签批后未办结（待会签）", res_a2["ok"] and (not res_a2["done"]) and t_multi.status == "reviewing", str(res_a2))
    # 医保办督办人签批：全部通过 → 办结
    res_b2 = appr.approve_task(db, t_multi, d_supB, comment="医保办签批")
    db.refresh(t_multi)
    check("严审多科室：全部会签后办结", res_b2["ok"] and res_b2["done"] and t_multi.status == "done", str(res_b2))

    section("路由网关：严审禁止直接办结（doing→done 须先提交审核）")
    # 用 admin 登录态，尝试直接把 doing 任务办结
    t_gate = make_task(db, people["ha"], dept="信息科", status="doing")
    db.commit()
    r_gate = c.post(f"/tasks/{t_gate.id}/status", data={"to": "done", "note": "试试"}, follow_redirects=False)
    db.refresh(t_gate)
    check("严审：doing 直接办结被拦（状态仍 doing）", r_gate.status_code in (302, 303) and t_gate.status == "doing")
    # 自审模式允许直接办结
    adm.set_approval_mode(db, "self")
    r_gate2 = c.post(f"/tasks/{t_gate.id}/status", data={"to": "done", "note": "直接办结"}, follow_redirects=False)
    db.refresh(t_gate)
    check("自审：doing 可直接办结", r_gate2.status_code in (302, 303) and t_gate.status == "done")

    db.close()

    # 汇总
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    log("\n========================================")
    log(f"结果：{passed}/{total} 通过")
    failed = [n for n, ok, _ in RESULTS if not ok]
    if failed:
        log("失败项：" + "；".join(failed))
        sys.exit(1)
    log("全部通过 ✅")


if __name__ == "__main__":
    main()
