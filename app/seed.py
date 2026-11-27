"""初始化基础数据与示例台账。

用法：
    python -m app.seed             # 库里没数据时才写入
    python -m app.seed --reset     # 删除数据库后重建示例数据
"""

from __future__ import annotations

import sys
from datetime import date, timedelta

from app.database import DB_PATH, SessionLocal, init_db
from app.models import (
    Department,
    IncomingDoc,
    Setting,
    Staff,
    Task,
    TaskAttachment,
    TaskDef,
    TaskLog,
    TaskPhase,
)
from app.services import task_service as svc

TODAY = date.today()


def _log(db, task: Task, action: str, content: str, operator: str, when: date | None = None) -> None:
    from datetime import datetime

    stamp = datetime.combine(when, datetime.min.time()) if when else datetime.now()
    db.add(TaskLog(task_id=task.id, action=action, content=content, operator=operator, created_at=stamp))


def _departments(db) -> None:
    names = ["院办", "医保办", "医务科", "信息科", "药剂科", "院感科", "护理部", "质控科", "总务科", "财务科"]
    for i, n in enumerate(names):
        db.add(Department(name=n, sort=i))


def _staffs(db) -> None:
    people = [
        ("张主任", "院办", "supervisor"),
        ("小王", "院办", "handler"),
        ("王主任", "医保办", "handler"),
        ("李工", "医保办", "handler"),
        ("陈医生", "医务科", "handler"),
        ("大杨", "信息科", "handler"),
        ("刘药师", "药剂科", "handler"),
        ("赵护士长", "护理部", "handler"),
    ]
    for name, dept, role in people:
        db.add(Staff(name=name, dept=dept, role=role))


def _docs_and_tasks(db) -> None:
    # ---------------------------------------------------------- 事件一
    doc1 = IncomingDoc(
        doc_no="闽医保〔2026〕38号",
        title="关于开展2026年度医保基金使用情况自查自纠工作的通知",
        source_org="市医疗保障局",
        received_date=TODAY - timedelta(days=5),
        deadline=TODAY + timedelta(days=48),
        secrecy="内部",
        urgency="加急",
        supervisor="院办督办",
        summary="对 2025 年 10 月至 2026 年 9 月医保结算数据开展自查自纠，形成问题清单与整改报告，于规定时限前上报市医保局。",
    )
    db.add(doc1)
    db.flush()

    t1 = Task(
        code=svc.next_task_code(db),
        title="导出医保结算明细数据",
        content="按市医保局要求，导出 2025 年 10 月至 2026 年 9 月全部医保结算明细，并附统计口径说明。",
        deliverable="医保结算明细表（Excel）+ 统计口径说明",
        standard="数据完整、口径清晰、可直接用于比对",
        doc_id=doc1.id,
        dept="信息科",
        owner="大杨",
        priority="high",
        issue_date=TODAY - timedelta(days=4),
        due_date=TODAY - timedelta(days=2),
        status="archived",
        progress=100,
        finish_date=TODAY - timedelta(days=3),
    )
    db.add(t1)
    db.flush()
    _log(db, t1, "create", "由事件「闽医保〔2026〕38号」拆解生成", "院办", TODAY - timedelta(days=4))
    _log(db, t1, "progress", "已完成结算明细导出并复核", "大杨", TODAY - timedelta(days=3))
    _log(db, t1, "finish", "数据经医保办复核无误，办结", "大杨", TODAY - timedelta(days=3))
    _log(db, t1, "archive", "无后续问题，直接归档", "院办", TODAY - timedelta(days=3))
    db.add(TaskAttachment(task_id=t1.id, name="医保结算明细表（2025.10-2026.09）", status="uploaded"))
    db.add(TaskAttachment(task_id=t1.id, name="统计口径说明", status="uploaded"))

    t2 = Task(
        code=svc.next_task_code(db),
        title="收费项目与物价标准比对自查",
        content="将医保结算中的收费项目与现行物价标准逐项比对，形成问题清单并逐条说明原因。",
        deliverable="收费项目比对问题清单 + 逐条说明",
        standard="覆盖全部收费项目，问题可追溯",
        doc_id=doc1.id,
        dept="医保办",
        owner="李工",
        priority="high",
        issue_date=TODAY - timedelta(days=4),
        due_date=TODAY + timedelta(days=28),
        status="doing",
        progress=45,
    )
    db.add(t2)
    db.flush()
    _log(db, t2, "create", "由事件「闽医保〔2026〕38号」拆解生成", "院办", TODAY - timedelta(days=4))
    _log(db, t2, "progress", "已完成 8 月、9 月数据比对", "李工", TODAY - timedelta(days=1))
    db.add(TaskAttachment(task_id=t2.id, name="收费项目比对问题清单", status="uploaded"))
    db.add(TaskAttachment(task_id=t2.id, name="物价标准文件汇编", status="pending"))

    for i, (name, owner, off, st) in enumerate(
        [
            ("核对收费项目清单", "李工", -3, "done"),
            ("与物价标准逐项比对", "李工", -1, "doing"),
            ("形成问题清单并内部复核", "王主任", 12, "not_started"),
            ("报送院办审核", "王主任", 20, "not_started"),
        ],
        start=1,
    ):
        db.add(
            TaskPhase(
                task_id=t2.id,
                seq=i,
                name=name,
                owner=owner,
                due_date=TODAY + timedelta(days=off) if off > 0 else TODAY + timedelta(days=off),
                finish_date=TODAY + timedelta(days=off) if st == "done" else None,
                status=st,
            )
        )

    t3 = Task(
        code=svc.next_task_code(db),
        title="撰写自查自纠报告并上报",
        content="汇总自查情况，撰写自查自纠报告，经院领导审签后按时限上报市医保局。",
        deliverable="盖章报告纸质件 + 电子版",
        doc_id=doc1.id,
        dept="医保办",
        owner="王主任",
        priority="mid",
        issue_date=TODAY - timedelta(days=4),
        due_date=TODAY + timedelta(days=3),
        status="not_started",
        progress=0,
    )
    db.add(t3)
    db.flush()
    _log(db, t3, "create", "由事件「闽医保〔2026〕38号」拆解生成", "院办", TODAY - timedelta(days=4))

    t4 = Task(
        code=svc.next_task_code(db),
        title="汇总自查数据并复核上报口径",
        content="汇总信息科、医保办提交的明细与问题清单，复核上报口径是否一致。",
        deliverable="汇总表 + 口径复核意见",
        doc_id=doc1.id,
        dept="院办",
        owner="小王",
        priority="mid",
        issue_date=TODAY - timedelta(days=4),
        due_date=TODAY - timedelta(days=6),
        status="doing",
        progress=60,
    )
    db.add(t4)
    db.flush()
    _log(db, t4, "create", "由事件「闽医保〔2026〕38号」拆解生成", "院办", TODAY - timedelta(days=4))
    _log(db, t4, "progress", "部分科室数据尚未提交，已催办", "小王", TODAY - timedelta(days=2))

    # ---------------------------------------------------------- 事件二（含整改链）
    doc2 = IncomingDoc(
        doc_no="闽卫医〔2026〕15号",
        title="关于开展病历质量专项检查的通知",
        source_org="市卫生健康委员会",
        received_date=TODAY - timedelta(days=23),
        deadline=TODAY - timedelta(days=1),
        secrecy="内部",
        urgency="普通",
        supervisor="医务科自查",
        summary="按照病历书写规范开展病历质量专项检查，抽查不少于 100 份病历，发现问题限期整改。",
    )
    db.add(doc2)
    db.flush()

    t5 = Task(
        code=svc.next_task_code(db),
        title="病历质量专项检查",
        content="抽查 2026 年 1 月以来住院病历不少于 100 份，对照《病历书写基本规范》逐项检查并统计问题分布。",
        deliverable="病历质量检查报告 + 问题分布统计表",
        doc_id=doc2.id,
        dept="医务科",
        owner="陈医生",
        priority="high",
        issue_date=TODAY - timedelta(days=22),
        due_date=TODAY - timedelta(days=6),
        status="done",
        progress=100,
        finish_date=TODAY - timedelta(days=8),
    )
    db.add(t5)
    db.flush()
    _log(db, t5, "create", "由事件「闽卫医〔2026〕15号」拆解生成", "院办", TODAY - timedelta(days=22))
    _log(db, t5, "progress", "已完成 120 份病历抽查", "陈医生", TODAY - timedelta(days=12))
    _log(db, t5, "finish", "检查报告已提交院办", "陈医生", TODAY - timedelta(days=8))
    db.add(TaskAttachment(task_id=t5.id, name="病历质量检查报告", status="uploaded"))

    # 派生整改任务
    child = svc.derive_rectify_task(
        db,
        t5,
        title="病历书写缺陷集中整改",
        dept="医务科",
        owner="陈医生",
        due_date=TODAY + timedelta(days=12),
        content="针对检查发现的 3 类共性问题（病程记录不及时、知情同意书签署不规范、二级医师查房记录缺失）制定整改措施并落实培训。",
        deliverable="整改报告 + 培训签到表 + 复查记录",
        operator="院办",
    )
    for i, (name, off, st) in enumerate(
        [("问题确认", -6, "done"), ("制定整改方案", -4, "done"), ("培训与整改落实", 7, "doing"), ("复查验收", 12, "not_started")],
        start=1,
    ):
        db.add(
            TaskPhase(
                task_id=child.id,
                seq=i,
                name=name,
                owner="陈医生",
                due_date=TODAY + timedelta(days=off),
                finish_date=TODAY + timedelta(days=off) if st == "done" else None,
                status=st,
            )
        )
    child.progress = 50
    db.add(TaskAttachment(task_id=child.id, name="病历缺陷问题清单", status="uploaded"))

    # ---------------------------------------------------------- 单独一份督办任务
    t6 = Task(
        code=svc.next_task_code(db),
        title="医疗废物规范化管理整改",
        content="对照《医疗废物管理条例》排查暂存点设置、交接登记、运输流程，形成整改台账。",
        deliverable="整改台账 + 现场整改照片",
        dept="院感科",
        owner="赵护士长",
        priority="mid",
        issue_date=TODAY - timedelta(days=3),
        due_date=TODAY + timedelta(days=28),
        status="not_started",
        progress=0,
    )
    db.add(t6)
    db.flush()
    _log(db, t6, "create", "院办根据上级检查反馈交办", "院办", TODAY - timedelta(days=3))


def _settings(db) -> None:
    # 审核模式默认值：self=科室自审（别的科室仅记录）；strict=多科室真实审核会签。
    # 仅当没有该配置项时才写，绝不覆盖管理员在后台改过的值。
    if db.query(Setting).filter_by(key="approval_mode").first() is None:
        db.add(
            Setting(
                key="approval_mode",
                value="self",
                value_type="str",
                label="审核模式",
                remark="self=科室自审（别的科室仅记录）；strict=多科室真实审核会签",
            )
        )


def _task_defs(db) -> None:
    db.add(
        TaskDef(
            name="医保基金月度自查",
            source="闽医保〔2026〕38号",
            dept="医保办",
            owner="王主任",
            period="month",
            gen_day=1,
            duration_days=25,
            lead_days=5,
            deliverable="月度自查问题清单",
            content_tpl="对 {period} 期间医保结算数据开展自查，重点检查收费项目、诊疗项目与医保政策的一致性，形成问题清单。",
            start_date=date(TODAY.year, 8, 1),
            need_supervise=True,
        )
    )
    db.add(
        TaskDef(
            name="三级公立医院绩效考核数据上报",
            source="国家卫健委绩效考核工作要求",
            dept="信息科",
            owner="大杨",
            period="quarter",
            gen_day=5,
            duration_days=20,
            lead_days=7,
            deliverable="绩效考核指标数据表 + 数据说明",
            content_tpl="{period} 季度绩效考核数据采集与上报，需完成数据校验与口径说明。",
            start_date=date(TODAY.year, 1, 1),
            need_supervise=True,
        )
    )
    db.add(
        TaskDef(
            name="医疗质量安全月度分析",
            source="医疗质量安全核心制度",
            dept="质控科",
            owner="陈医生",
            period="month",
            gen_day=3,
            duration_days=12,
            lead_days=3,
            deliverable="月度质量安全分析报告",
            content_tpl="{period} 月度医疗质量安全指标分析，含不良事件统计与改进建议。",
            start_date=date(TODAY.year, 9, 1),
            need_supervise=False,
        )
    )


def run(reset: bool = False) -> None:
    if reset and DB_PATH.exists():
        DB_PATH.unlink()
        print(f"已删除旧数据库：{DB_PATH}")

    init_db()
    db = SessionLocal()
    try:
        if db.query(Department).count() == 0:
            _departments(db)
            _staffs(db)
            db.commit()
            print("已写入科室与人员基础数据")

        if db.query(Task).count() == 0:
            _docs_and_tasks(db)
            _task_defs(db)
            db.commit()
            print("已写入示例事件与任务台账")

        # 配置项：没有才写，不与上面同库（示例数据已有时也保证配置存在）
        _settings(db)
        db.commit()

            created = svc.materialize_due_tasks(db)
            print(f"已按周期定义生成 {len(created)} 条周期任务实例")

        print(
            "当前数据量：事件 %d 条，任务 %d 条，周期定义 %d 条"
            % (db.query(IncomingDoc).count(), db.query(Task).count(), db.query(TaskDef).count())
        )
    finally:
        db.close()


if __name__ == "__main__":
    run(reset="--reset" in sys.argv)
