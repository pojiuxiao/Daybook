# -*- coding: utf-8 -*-
"""生成测试编号风格的演示数据：6 科室 + 25 用户 + 近两年任务。

用法：
    .venv/Scripts/python.exe tests/review/gen_test_data.py              # 写到正式库 data/task.db（先自动备份）
    .venv/Scripts/python.exe tests/review/gen_test_data.py --db <path>  # 写到指定库（如临时副本）

设计目标（覆盖所有流程分支，方便测试）：
- 6 科室（科室1~6），每科室 1 名 supervisor 督办人（严审模式必需）+ 若干 member。
- 25 用户（user01~user25），一人一号绑 staff，统一密码 test123；保留 admin/admin123。
- 任务覆盖全部 8 态：not_started/doing/reviewing/done/rectifying/rejected/archived/resubmit。
- 近两年（2025-01 ~ 2026-11）按月份分布，含逾期（未完成且过期）/ 按时办结。
- 事件拆解：incoming_docs + 挂 doc_id 的任务（含重要/紧急、密级、1 个私密事件）。
- 周期任务：task_defs + 挂 def_id 的多期任务（period_label + relation=series 不在枚举，用 normal + period_label）。
- 拒收记录：rejected 状态填 reject_reason/by/at。
- 会签：reviewing 任务写 task_approvals（多科室 pending）。
- 办理痕迹：每条任务写若干 task_logs。
- 责任科室/办理科室错开，方便测「办理科室开始办理 / 责任科室催办、重提」。
- 配合科室 co_depts 用英文逗号分隔。

注意：本脚本会清空并重建所有业务表（保留 settings/dict_items/task_types/task_type_steps/迁移表）。
"""
import argparse
import os
import random
import shutil
import sys
import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from app.auth import hash_password
from app.database import Base, engine, SessionLocal
from app import models as M

random.seed(20261121)

DEPTS = ["科室1", "科室2", "科室3", "科室4", "科室5", "科室6"]
PW = "test123"
TODAY = dt.date(2026, 11, 21)


def d(y, mo, day):
    return dt.date(y, mo, day)


def dtstr(dv):
    return dt.datetime(dv.year, dv.month, dv.day, random.randint(8, 17), random.randint(0, 59))


def reset_business_tables(db):
    """清空业务表，保留配置表/迁移表。按外键依赖倒序删。"""
    tables = [
        "task_approvals", "task_logs", "task_phases", "task_attachments", "task_files",
        "tasks", "doc_files", "incoming_docs", "task_defs",
        "user_perms", "users", "staffs", "departments", "op_logs",
    ]
    for t in tables:
        try:
            db.execute(__import__("sqlalchemy").text(f"DELETE FROM {t}"))
        except Exception as e:
            print(f"  (skip {t}: {e})")
    # 重置自增，编号从 1 开始
    for t in tables:
        try:
            db.execute(__import__("sqlalchemy").text(
                "DELETE FROM sqlite_sequence WHERE name=:n"), {"n": t})
        except Exception:
            pass
    db.commit()


def build(db):
    reset_business_tables(db)

    # ---------- 科室 ----------
    depts = []
    for i, name in enumerate(DEPTS):
        depts.append(M.Department(name=name, sort=i, active=True))
    db.add_all(depts)
    db.flush()

    # ---------- 人员 + 账号 ----------
    # 每科室：第 1 人 supervisor（督办），其余 member；共 25 人
    staffs = []
    per_dept = [4, 4, 4, 4, 4, 5]  # 合计 25
    idx = 1
    staff_of_dept = {dname: [] for dname in DEPTS}
    for dname, cnt in zip(DEPTS, per_dept):
        for j in range(cnt):
            role = "supervisor" if j == 0 else "member"
            name = f"测试员{idx:02d}"
            sf = M.Staff(name=name, dept=dname, role=role, phone=f"1380000{idx:04d}", active=True)
            staffs.append(sf)
            staff_of_dept[dname].append(name)
            idx += 1
    db.add_all(staffs)
    db.flush()

    users = []
    # admin（不绑 staff）
    users.append(M.User(
        username="admin", password_hash=hash_password("admin123"), display_name="系统管理员",
        role="admin", active=True, created_at=dt.datetime.now(), staff_id=None, theme="default"))
    # user01~user25，一人一号
    for n, sf in enumerate(staffs, start=1):
        users.append(M.User(
            username=f"user{n:02d}", password_hash=hash_password(PW), display_name=sf.name,
            role="user", active=True, created_at=dt.datetime.now(), staff_id=sf.id, theme="default"))
    db.add_all(users)
    db.flush()

    # 人员名 -> 账号 id（给审核任务填 submitted_by 用）
    user_id_by_staff = {u.display_name: u.id for u in users if u.staff_id}

    type_ids = [t.id for t in db.query(M.TaskType).filter(M.TaskType.active.is_(True)).all()]
    if not type_ids:
        type_ids = [None]

    def owner_of(dept):
        return random.choice(staff_of_dept[dept])

    # ---------- 事件（incoming_docs）----------
    docs = []
    doc_titles = [
        "关于开展2025年度医疗质量自查的通知",
        "医保飞行检查问题整改要求",
        "关于调整部分医疗服务价格的通知",
        "院感专项督查情况通报",
        "电子病历系统升级需求函",
        "2026年上半年安全生产检查方案",
        "药品耗材集中采购政策传达",
        "患者满意度调查结果的整改意见",
    ]
    for i, title in enumerate(doc_titles, start=1):
        rec = d(2025 + (i - 1) // 5, ((i - 1) % 12) + 1, random.randint(5, 25))
        if rec > TODAY:
            rec = d(2025, ((i - 1) % 12) + 1, 20)
        deadline = rec + dt.timedelta(days=random.choice([30, 45, 60]))
        is_private = (i == 8)
        docs.append(M.IncomingDoc(
            doc_no=f"TEST-DOC-2025-{i:03d}", title=title,
            source_org=random.choice(["上级主管部门", "卫健委", "医保局", "院办"]),
            received_date=rec, deadline=deadline,
            secrecy=random.choice(["公开", "内部", "内部", "秘密"]),
            urgency=random.choice(["普通", "普通", "加急", "特急"]),
            supervisor=owner_of(DEPTS[0]),
            summary=f"测试事件{i}：{title}（近两年演示数据）",
            remark="测试数据",
            created_by="admin" if is_private else f"user{random.randint(1, 25):02d}",
            created_at=dtstr(rec), updated_at=dtstr(rec),
            importance=random.choice(["一般", "一般", "重要", "紧急"]),
            is_private=is_private,
            allowed_viewers="user02,user03" if is_private else "",
        ))
    db.add_all(docs)
    db.flush()

    # ---------- 周期任务定义 ----------
    defs = []
    def_specs = [
        ("月度医疗质量自查", "每月自查上报", "科室1", "month"),
        ("院感月度监测", "院感科月度监测", "科室2", "month"),
        ("医保政策季度学习", "医保办季度学习", "科室3", "quarter"),
        ("安全生产周巡查", "保卫科周巡查", "科室4", "week"),
        ("药品不良反应月报", "药剂科月报", "科室5", "month"),
    ]
    for name, source, dept, period in def_specs:
        defs.append(M.TaskDef(
            name=name, source=source, dept=dept, owner=owner_of(dept), period=period,
            gen_day=1, duration_days=20, lead_days=3,
            deliverable="月度/季度报表一份", need_supervise=True,
            content_tpl=f"按制度开展{name}，形成书面记录。",
            start_date=d(2025, 1, 1), end_date=d(2026, 12, 31),
            skip_periods="", active=True, remark="测试周期任务",
            created_at=dt.datetime.now(), type_id=random.choice(type_ids), phases_tpl="",
        ))
    db.add_all(defs)
    db.flush()

    # ---------- 任务 ----------
    tasks = []
    seq = 0

    def mk_task(**kw):
        nonlocal seq
        seq += 1
        y = kw.pop("_year", 2026)
        issue = kw.pop("issue", d(y, random.randint(1, 11), random.randint(1, 28)))
        y = issue.year
        base = dict(
            code=f"TEST-RW-{y}-{seq:04d}",
            title=kw.pop("title", f"测试任务{seq:03d}"),
            content=kw.pop("content", "测试内容：按事件要求完成办理并留存佐证材料。"),
            deliverable=kw.pop("deliverable", "办理结果+佐证材料"),
            standard=kw.pop("standard", "资料齐全、按时办结"),
            doc_id=kw.pop("doc_id", None),
            def_id=kw.pop("def_id", None),
            parent_id=kw.pop("parent_id", None),
            type_id=kw.pop("type_id", random.choice(type_ids)),
            period_label=kw.pop("period_label", ""),
            relation=kw.pop("relation", "normal"),
            dept=kw.pop("dept", DEPTS[0]),
            owner=kw.pop("owner", ""),
            co_depts=kw.pop("co_depts", ""),
            handle_dept=kw.pop("handle_dept", ""),
            priority=kw.pop("priority", random.choice(["high", "mid", "mid", "low"])),
            issue_date=issue,
            due_date=kw.pop("due_date", issue + dt.timedelta(days=random.choice([15, 20, 30, 45]))),
            finish_date=kw.pop("finish_date", None),
            status=kw.pop("status", "not_started"),
            progress=kw.pop("progress", 0),
            remark=kw.pop("remark", "测试数据"),
            created_at=dtstr(issue), updated_at=dtstr(issue),
            submitted_by=kw.pop("submitted_by", None),
            urge_count=kw.pop("urge_count", 0),
            is_private=kw.pop("is_private", False),
            allowed_viewers=kw.pop("allowed_viewers", ""),
            created_by=kw.pop("created_by", "admin"),
            reject_reason=kw.pop("reject_reason", ""),
            rejected_by=kw.pop("rejected_by", ""),
            rejected_at=kw.pop("rejected_at", None),
        )
        t = M.Task(**base)
        tasks.append(t)
        return t

    # 状态配比（合计 ~70）：未开始/进行中/待审核/已办结/整改中/已退回/已归档
    dept_cycle = DEPTS * 12
    # 1) 未开始 10（含 4 逾期）
    for i in range(10):
        dept = dept_cycle[i % len(dept_cycle)]
        hd = DEPTS[(DEPTS.index(dept) + 1) % 6]
        issue = d(2025 + i // 6, (i % 12) + 1, 10)
        due = d(2025, 6, 1) if i < 4 else d(2027, 6, 1)
        mk_task(title=f"未开始任务-{i+1:02d}", dept=dept, owner=owner_of(dept),
                handle_dept=hd, status="not_started", progress=0, issue=issue, due_date=due,
                doc_id=docs[i % len(docs)].id if i < 6 else None)

    # 2) 进行中 10（含 3 逾期）
    for i in range(10):
        dept = dept_cycle[(10 + i) % 6]
        hd = DEPTS[(DEPTS.index(dept) + 2) % 6]
        issue = d(2025 + (10 + i) // 6, ((10 + i) % 12) + 1, 12)
        due = d(2026, 9, 1) if i < 3 else d(2026, 12, 20)
        mk_task(title=f"进行中任务-{i+1:02d}", dept=dept, owner=owner_of(dept),
                handle_dept=hd, status="doing", progress=random.randint(30, 80),
                issue=issue, due_date=due, doc_id=docs[i % len(docs)].id if i < 5 else None,
                urge_count=random.choice([0, 0, 1, 2]))

    # 3) 待审核 10（写会签记录）
    for i in range(10):
        dept = dept_cycle[(20 + i) % 6]
        hd = DEPTS[(DEPTS.index(dept) + 1) % 6]
        issue = d(2025 + (20 + i) // 6, ((20 + i) % 12) + 1, 8)
        # submitted_by = 办理科室提交人（严格模式据此禁止「自己审自己」）
        submitter_name = owner_of(hd)
        t = mk_task(title=f"待审核任务-{i+1:02d}", dept=dept, owner=owner_of(dept),
                    handle_dept=hd, status="reviewing", progress=95, issue=issue,
                    due_date=issue + dt.timedelta(days=30),
                    co_depts=DEPTS[(DEPTS.index(dept) + 3) % 6] if i % 2 == 0 else "",
                    doc_id=docs[i % len(docs)].id if i < 5 else None,
                    submitted_by=user_id_by_staff.get(submitter_name))
        t._need_approval = True

    # 4) 已办结 14（含 2 逾期办结 = 逾办）
    for i in range(14):
        dept = dept_cycle[(30 + i) % 6]
        hd = DEPTS[(DEPTS.index(dept) + 1) % 6]
        issue = d(2025 + (30 + i) // 6, ((30 + i) % 12) + 1, 6)
        due = d(2026, 5, 1) if i < 2 else issue + dt.timedelta(days=30)
        finish = due + dt.timedelta(days=random.randint(1, 10)) if i < 2 else due - dt.timedelta(days=3)
        mk_task(title=f"已办结任务-{i+1:02d}", dept=dept, owner=owner_of(dept),
                handle_dept=hd, status="done", progress=100, issue=issue, due_date=due,
                finish_date=finish, doc_id=docs[i % len(docs)].id if i < 7 else None)

    # 5) 整改中 6（relation=rectify，parent 指向已办结任务）
    done_tasks = [t for t in tasks if t.status == "done"]
    for i in range(6):
        parent = done_tasks[i % len(done_tasks)]
        issue = parent.finish_date or parent.issue_date
        mk_task(title=f"派生整改-{i+1:02d}", dept=parent.dept, owner=parent.owner,
                handle_dept=parent.handle_dept, status="rectifying", progress=60,
                issue=issue, due_date=d(2026, 12, 15), relation="rectify",
                parent_id=parent.id)

    # 6) 已退回 6（拒收，必填理由已填）
    for i in range(6):
        dept = dept_cycle[(40 + i) % 6]
        hd = DEPTS[(DEPTS.index(dept) + 1) % 6]
        issue = d(2025 + (40 + i) // 6, ((40 + i) % 12) + 1, 14)
        mk_task(title=f"已退回任务-{i+1:02d}", dept=dept, owner=owner_of(dept),
                handle_dept=hd, status="rejected", progress=0, issue=issue,
                due_date=issue + dt.timedelta(days=20),
                reject_reason=f"测试拒收理由{i+1}：材料不全，请补充后重新提交。",
                rejected_by=f"user{(DEPTS.index(hd))*4+1:02d}",
                rejected_at=dtstr(issue + dt.timedelta(days=2)))

    # 7) 已归档 12
    for i in range(12):
        dept = dept_cycle[(46 + i) % 6]
        hd = DEPTS[(DEPTS.index(dept) + 2) % 6]
        issue = d(2025 + (46 + i) // 6, ((46 + i) % 12) + 1, 9)
        mk_task(title=f"已归档任务-{i+1:02d}", dept=dept, owner=owner_of(dept),
                handle_dept=hd, status="archived", progress=100, issue=issue,
                due_date=issue + dt.timedelta(days=30), finish_date=issue + dt.timedelta(days=20),
                doc_id=docs[i % len(docs)].id if i < 6 else None)

    # 8) 周期任务：每个 def 生成 3 期（最早两期已办结/归档，最新一期未开始，主线视图只显示最新）
    period_months = ["2025-06", "2025-07", "2026-10", "2026-11", "2026-09"]
    for di, dfn in enumerate(defs):
        for pi, plabel in enumerate([period_months[di], f"2026-{(di%9)+1:02d}", "2026-11"]):
            yr, mo = int(plabel[:4]), int(plabel[5:])
            issue = d(yr, mo, 1)
            st = "archived" if pi == 0 else ("done" if pi == 1 else "not_started")
            mk_task(title=f"{dfn.name}-{plabel}", dept=dfn.dept, owner=dfn.owner,
                    handle_dept=DEPTS[(DEPTS.index(dfn.dept) + 1) % 6], status=st,
                    progress=100 if st in ("done", "archived") else 0,
                    issue=issue, due_date=issue + dt.timedelta(days=20),
                    finish_date=issue + dt.timedelta(days=15) if st in ("done", "archived") else None,
                    def_id=dfn.id, period_label=plabel, type_id=dfn.type_id)

    # 9) 1 个私密任务（继承私密事件的可见性）
    mk_task(title="私密任务-院领导班子考核", dept="科室6", owner=owner_of("科室6"),
            handle_dept="科室5", status="doing", progress=50, issue=d(2026, 10, 1),
            due_date=d(2026, 12, 1), is_private=True, allowed_viewers="user02,user03",
            created_by="admin")

    db.add_all(tasks)
    db.flush()

    # ---------- 办理痕迹 task_logs ----------
    logs = []
    action_map = {
        "not_started": [("create", "任务登记")],
        "doing": [("create", "任务登记"), ("phase", "开始办理")],
        "reviewing": [("create", "任务登记"), ("phase", "开始办理"), ("update", "提交审核")],
        "done": [("create", "任务登记"), ("phase", "开始办理"), ("update", "提交审核"), ("archive", "审核通过办结")],
        "rectifying": [("create", "任务登记"), ("return", "审核不通过派生整改")],
        "rejected": [("create", "任务登记"), ("reject", "办理科室拒收退回")],
        "archived": [("create", "任务登记"), ("phase", "开始办理"), ("archive", "办结归档")],
    }
    for t in tasks:
        acts = action_map.get(t.status, [("create", "任务登记")])
        for k, (act, content) in enumerate(acts):
            logs.append(M.TaskLog(
                task_id=t.id, action=act, content=f"[{t.status_label}] {content}（测试数据）",
                operator=t.owner or "admin", created_at=t.created_at + dt.timedelta(minutes=k*30)))
    db.add_all(logs)
    db.flush()

    # ---------- 会签记录 task_approvals ----------
    approvals = []
    for t in tasks:
        if not getattr(t, "_need_approval", False):
            continue
        # 责任科室 + 配合科室各一条 pending
        approvals.append(M.TaskApproval(
            task_id=t.id, dept=t.dept, approver_id=None,
            approver_name=owner_of(t.dept), decision="pending", comment="",
            created_at=dt.datetime.now()))
        if t.co_depts:
            for cd in [x for x in t.co_depts.split(",") if x]:
                approvals.append(M.TaskApproval(
                    task_id=t.id, dept=cd, approver_id=None,
                    approver_name=owner_of(cd) if cd in staff_of_dept else owner_of(t.dept),
                    decision="pending", comment="", created_at=dt.datetime.now()))
    db.add_all(approvals)
    db.commit()

    # 汇总
    from collections import Counter
    c = Counter(t.status for t in tasks)
    print("建表完成：科室", len(depts), "人员", len(staffs), "用户", len(users),
          "事件", len(docs), "周期定义", len(defs), "任务", len(tasks))
    print("状态分布：", dict(c))
    print("逾期任务：", sum(1 for t in tasks if t.is_overdue))
    print("会签记录：", len(approvals), "办理痕迹：", len(logs))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="", help="目标库路径（默认正式库 data/task.db）")
    args = ap.parse_args()

    if args.db:
        target = Path(args.db).resolve()
        # 临时库：走独立 engine/session
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        eng = create_engine(f"sqlite:///{target.as_posix()}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(eng)
        S = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)
        db = S()
        print(f"目标库（临时）：{target}")
        build(db)
        db.close()
    else:
        target = ROOT / "data" / "task.db"
        bak = ROOT / "data" / "backups" / f"task_before_testdata_{dt.datetime.now():%Y%m%d_%H%M%S}.db"
        bak.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, bak)
        print(f"已备份正式库 -> {bak}")
        db = SessionLocal()
        try:
            build(db)
            print(f"正式库重建完成：{target}")
        finally:
            db.close()


if __name__ == "__main__":
    main()
