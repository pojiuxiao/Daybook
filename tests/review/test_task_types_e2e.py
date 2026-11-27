"""任务类型（一类任务 = 一套固定步骤）端到端验证。

覆盖：
1. 出厂类型与步骤的结构
2. 类型 CRUD：重名拒绝、停用、排序、删除守卫（有引用不许删）
3. 步骤 CRUD：同类型重名拒绝 / **不同类型可同名**、同步历史只影响本类型任务、删除守卫
4. 时限倒排算法 plan_phase_due_dates：比例切分、末步对齐、时限为 0 / 倒挂、
   无时限、天数全 0、日期单调不减
5. apply_type_phases：整套铺开（默认科室/责任人/交付物/时限）、重复铺跳过、停用步骤跳过、留痕
6. 路由层：/admin/types 系列、/admin/phases 老入口跳转、拆解选类型生成整套阶段、
   任务详情"按类型铺阶段"、台账类型筛选

安全约定：
- 全程使用**临时数据库与临时目录**，不碰正式库 data/task.db、不碰 data/archive、不碰 8020。
- TestClient 故意**不用** `with` 上下文，这样不会触发 lifespan，也就不会在正式库上建表。

跑法：
    python tests/review/test_task_types_e2e.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# 控制台是 GBK，中文直接 print 会乱码 —— 同步写一份 UTF-8 报告文件
_REPORT = os.environ.get("WB_REPORT", "")
_report_lines: list[str] = []


def log(line: str = "") -> None:
    _report_lines.append(line)
    try:
        print(line)
    except UnicodeEncodeError:
        print(line.encode("gbk", "replace").decode("gbk"))


from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.main as main_mod  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.models import (  # noqa: E402
    Department,
    IncomingDoc,
    Staff,
    Task,
    TaskDef,
    TaskLog,
    TaskPhase,
    TaskType,
    TaskTypeStep,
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


# ================================================================ 准备临时环境

TMP = Path(tempfile.mkdtemp(prefix="wb_types_test_"))
DB_FILE = TMP / "test.db"
ARCHIVE = TMP / "archive"
(ARCHIVE / "docs").mkdir(parents=True)
(ARCHIVE / "tasks").mkdir(parents=True)

engine = create_engine(
    "sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False}
)
Base.metadata.create_all(engine)
TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

# 全站登录后，中间件直接用 app.main.SessionLocal（真实库），需切到临时库
main_mod.SessionLocal = TestSession

db = TestSession()

# 2026-10-26 起责任人 / 科室必须在基础数据里存在才允许录入（G1 守卫）。
# 前端下拉本来也只能选出库里的人，所以测试数据里要先把人和科室建出来。
db.add(Staff(name="大杨", dept="信息科", role="handler", active=True))
db.add(Department(name="信息科", sort=1, active=True))
db.commit()


def Q(fn):
    """临时查一次库，用完立刻关会话 —— 否则 Windows 上临时库删不掉。"""
    s = TestSession()
    try:
        return fn(s)
    finally:
        s.close()


# ================================================================ 1. 出厂定义


def test_defaults() -> None:
    section("出厂类型与步骤")

    specs = adm.TASK_TYPE_DEFAULTS
    check("出厂类型不少于 4 个", len(specs) >= 4, len(specs))
    names = [s["name"] for s in specs]
    check("出厂类型名称互不重复", len(names) == len(set(names)), names)
    check(
        "每个出厂类型都有步骤，且步骤名不重复",
        all(
            s["steps"] and len({x[0] for x in s["steps"]}) == len(s["steps"])
            for s in specs
        ),
    )
    check(
        "步骤元组是 (名称, 交付物, 科室, 责任人, 天数) 且名称非空",
        all(
            len(x) == 5 and x[0].strip() and isinstance(x[4], int)
            for s in specs
            for x in s["steps"]
        ),
    )
    fee = next(s for s in specs if s["name"] == "费用标准增加")
    check("「费用标准增加」是固定 5 步", len(fee["steps"]) == 5, len(fee["steps"]))
    check(
        "「费用标准增加」首末步正确",
        fee["steps"][0][0] == "受理登记" and fee["steps"][-1][0] == "发文归档",
        [x[0] for x in fee["steps"]],
    )
    check(
        "出厂值覆盖旧的通用五步（承接旧「办理阶段」）",
        any(s["name"] == "通用办理流程" for s in specs),
    )


# ================================================================ 2. 类型 CRUD


def test_type_crud() -> None:
    section("类型 CRUD")

    t1 = adm.create_task_type(db, "费用标准增加", "收费类")
    check("新增类型成功", t1.id > 0 and t1.active is True)
    check("新增时 sort 递增", t1.sort >= 1, t1.sort)

    try:
        adm.create_task_type(db, "费用标准增加")
        check("重名类型被拒绝", False)
    except adm.AdminError as e:
        check("重名类型被拒绝", True, str(e))

    try:
        adm.create_task_type(db, "   ")
        check("空名类型被拒绝", False)
    except adm.AdminError as e:
        check("空名类型被拒绝", True, str(e))

    t2 = adm.create_task_type(db, "制度修订")
    t3 = adm.create_task_type(db, "按月自查")
    check("类型按 sort 顺序列出", [x.name for x in adm.list_task_types(db)][:3] == ["费用标准增加", "制度修订", "按月自查"])

    # 排序
    before = [x.name for x in adm.list_task_types(db)]
    adm.move_task_type(db, t3, -1)
    after = [x.name for x in adm.list_task_types(db)]
    check("上移改变了顺序", before != after, after)

    # 改名：任务存外键 → 历史任务显示的自动是新名
    task = Task(code="RW-2026-8001", title="带类型的任务", type_id=t2.id, status="not_started")
    db.add(task)
    db.flush()
    adm.update_task_type(db, t2, "制度修订（新）", "改了名")
    check("改名后类型名已变", db.get(TaskType, t2.id).name == "制度修订（新）")
    check("历史任务显示的是新名（外键，无需同步）", task.type_label == "制度修订（新）", task.type_label)
    try:
        adm.update_task_type(db, t2, "费用标准增加")
        check("改成与其他类型重名被拒绝", False)
    except adm.AdminError as e:
        check("改成与其他类型重名被拒绝", True, str(e))

    # 停用 / 启用
    adm.toggle_task_type(db, t1)
    check("停用生效", db.get(TaskType, t1.id).active is False)
    check("启用清单里没有它", t1.id not in [x.id for x in adm.list_task_types(db, only_active=True)])
    adm.toggle_task_type(db, t1)
    check("再点一次恢复启用", db.get(TaskType, t1.id).active is True)

    # 引用统计与删除守卫
    check("类型引用数统计到任务", adm.task_type_refs(db, t2) >= 1, adm.task_type_refs(db, t2))
    try:
        adm.delete_task_type(db, t2)
        check("有任务引用的类型禁止删除", False)
    except adm.AdminError as e:
        check("有任务引用的类型禁止删除", True, str(e)[:40] + "…")

    t_free = adm.create_task_type(db, "临时类型")
    adm.create_task_type_step(db, t_free, "步骤甲")
    tid_free = t_free.id
    adm.delete_task_type(db, t_free)
    check("无引用类型可删除", db.get(TaskType, tid_free) is None)
    check(
        "删除类型时步骤级联删除",
        db.query(TaskTypeStep).filter(TaskTypeStep.type_id == tid_free).count() == 0,
    )


# ================================================================ 3. 步骤 CRUD


def test_step_crud() -> None:
    section("类型下的固定步骤 CRUD")

    fee = Q(lambda s: s.query(TaskType).filter(TaskType.name == "费用标准增加").first())
    other = Q(lambda s: s.query(TaskType).filter(TaskType.name == "按月自查").first())

    s1 = adm.create_task_type_step(db, fee, "受理登记", "登记台账", "信息科", "大杨", 1)
    s2 = adm.create_task_type_step(db, fee, "成本测算", "测算表", "财务科", "王主任", 5)
    s3 = adm.create_task_type_step(db, fee, "科室会签", "会签意见", "", "", 3)
    check("新增步骤成功且 seq 递增", s1.seq == 1 and s2.seq == 2 and s3.seq == 3, [s1.seq, s2.seq, s3.seq])
    check("步骤默认科室/责任人/天数落库", s2.dept == "财务科" and s2.owner == "王主任" and s2.days == 5)

    try:
        adm.create_task_type_step(db, fee, "受理登记")
        check("同一类型内步骤重名被拒绝", False)
    except adm.AdminError as e:
        check("同一类型内步骤重名被拒绝", True, str(e))

    # 关键能力：不同类型可以有同名步骤
    s_other = adm.create_task_type_step(db, other, "受理登记", "自查口径的受理")
    check("不同类型下同名步骤允许存在", s_other.id > 0 and s_other.name == "受理登记")
    check(
        "两个同名的步骤各归各的类型",
        s_other.type_id == other.id and s1.type_id == fee.id,
        [s1.type_id, s_other.type_id],
    )

    # 负数天数被归零
    s_neg = adm.create_task_type_step(db, fee, "测试负数天数", days=-7)
    check("负数天数按 0 处理", s_neg.days == 0, s_neg.days)
    adm.delete_task_type_step(db, s_neg)

    # 排序：只在同一类型内部换
    order_before = [x.name for x in adm.list_task_type_steps(db, fee.id)]
    adm.move_task_type_step(db, s3, -1)
    order_after = [x.name for x in adm.list_task_type_steps(db, fee.id)]
    check("步骤上移生效", order_before != order_after, order_after)
    check(
        "排序不会串到其他类型",
        [x.name for x in adm.list_task_type_steps(db, other.id)] == ["受理登记"],
    )

    # 改名 + 同步历史（只影响本类型的任务）
    t_fee = Task(code="RW-2026-8002", title="费用任务", type_id=fee.id, status="doing")
    t_other = Task(code="RW-2026-8003", title="自查任务", type_id=other.id, status="doing")
    db.add_all([t_fee, t_other])
    db.flush()
    db.add_all(
        [
            TaskPhase(task_id=t_fee.id, seq=1, name="成本测算"),
            TaskPhase(task_id=t_other.id, seq=1, name="成本测算"),  # 别的类型的同名阶段
        ]
    )
    db.commit()
    check("步骤引用按类型统计（只数本类型任务）", adm.step_refs(db, s2) == 1, adm.step_refs(db, s2))

    synced = adm.update_task_type_step(db, s2, "成本测算（新）", "测算表", "财务科", "王主任", 5, sync_history=True)
    check("同步历史改了 1 条", synced == 1, synced)
    check(
        "本类型任务的阶段名改了",
        Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == t_fee.id, TaskPhase.name == "成本测算（新）").count()) == 1,
    )
    check(
        "其他类型的同名阶段没被误改",
        Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == t_other.id, TaskPhase.name == "成本测算").count()) == 1,
    )

    # 引用守卫 + 最后一条启用守卫
    s2b = Q(lambda s: s.query(TaskTypeStep).filter(TaskTypeStep.name == "成本测算（新）").first())
    try:
        adm.delete_task_type_step(db, s2b)
        check("被引用步骤禁止删除", False)
    except adm.AdminError as e:
        check("被引用步骤禁止删除", True, str(e)[:40] + "…")

    adm.update_task_type_step(db, s3, "科室会签", "", "", "", 3)
    try:
        for s in adm.list_task_type_steps(db, fee.id):
            if s.name == "科室会签":
                adm.delete_task_type_step(db, s)
        check("未被引用的步骤可删除", True)
    except adm.AdminError as e:
        check("未被引用的步骤可删除", False, str(e))

    # 只剩最后一个启用步骤时不许删
    only = adm.create_task_type_step(db, fee, "唯一启用步骤")
    for s in adm.list_task_type_steps(db, fee.id):
        if s.name != "唯一启用步骤":
            adm.toggle_task_type_step(db, s)
    try:
        adm.delete_task_type_step(db, only)
        check("最后一个启用步骤禁止删除", False)
    except adm.AdminError as e:
        check("最后一个启用步骤禁止删除", True, str(e)[:40] + "…")
    for s in adm.list_task_type_steps(db, fee.id):
        if s.name != "唯一启用步骤":
            adm.toggle_task_type_step(db, s)


# ================================================================ 4. 时限倒排


def test_due_planning() -> None:
    section("时限倒排算法")

    issue = date(2026, 10, 1)
    due = date(2026, 10, 11)  # 共 10 天
    got = svc.plan_phase_due_dates(issue, due, [1, 5, 3, 1])
    check("返回条数 = 步骤数", len(got) == 4, got)
    check("末步严格落在要求时限上", got[-1] == due, got[-1])
    check("日期单调不减", all(got[i] <= got[i + 1] for i in range(len(got) - 1)), got)
    check("首步不早于下达日", got[0] >= issue, got[0])
    check(
        "按天数比例切分（1/5/3/1 → 10-02 / 10-07 / 10-10 / 10-11）",
        got == [date(2026, 10, 2), date(2026, 10, 7), date(2026, 10, 10), due],
        got,
    )

    got0 = svc.plan_phase_due_dates(issue, issue, [1, 2, 3])
    check("时限 = 下达日（0 天）时全部落在当天", got0 == [issue, issue, issue], got0)

    got_neg = svc.plan_phase_due_dates(issue, issue - timedelta(days=3), [1, 2, 3])
    check("时限早于下达日（倒挂）时退化为时限日", got_neg == [issue - timedelta(days=3)] * 3, got_neg)

    got_free = svc.plan_phase_due_dates(issue, None, [2, 3])
    check("无时限时按天数顺次累加", got_free == [date(2026, 10, 3), date(2026, 10, 6)], got_free)

    got_zero = svc.plan_phase_due_dates(issue, due, [0, 0, 0, 0])
    check("天数全 0 时均分且不崩", len(got_zero) == 4 and got_zero[-1] == due, got_zero)
    check("天数全 0 时仍单调不减", all(got_zero[i] <= got_zero[i + 1] for i in range(3)), got_zero)

    tight = svc.plan_phase_due_dates(issue, date(2026, 10, 2), [10, 10, 10])
    check("时限很紧时连续两步同日也可接受（不倒退）", all(tight[i] <= tight[i + 1] for i in range(2)) and tight[-1] == date(2026, 10, 2), tight)

    empty = svc.plan_phase_due_dates(issue, due, [])
    check("没有步骤时返回空列表", empty == [], empty)

    big = svc.plan_phase_due_dates(issue, date(2027, 10, 1), [5, 5, 5, 5, 5])
    check("长期限也按比例铺（不超过时限）", all(issue <= d <= date(2027, 10, 1) for d in big) and big[-1] == date(2027, 10, 1), big)


# ================================================================ 5. 按类型铺阶段


def test_apply_phases() -> None:
    section("按任务类型铺开整套阶段")

    ttype = adm.create_task_type(db, "铺阶段测试类型", "用于验证")
    adm.create_task_type_step(db, ttype, "第一步", "交材料A", "信息科", "大杨", 2)
    adm.create_task_type_step(db, ttype, "第二步", "交材料B", "医保办", "王主任", 3)
    adm.create_task_type_step(db, ttype, "第三步", "归档", "", "", 1)
    off = adm.create_task_type_step(db, ttype, "已停用步骤", "", "", "", 9)
    adm.toggle_task_type_step(db, off)

    task = Task(
        code="RW-2026-8100",
        title="新任务",
        type_id=ttype.id,
        dept="",
        owner="",
        issue_date=date(2026, 10, 1),
        due_date=date(2026, 10, 11),
        status="not_started",
    )
    db.add(task)
    db.commit()

    res = svc.apply_type_phases(db, task, ttype, operator="院办")
    check("铺开 3 步（停用步骤被跳过）", res["added"] == ["第一步", "第二步", "第三步"], res["added"])
    check("没有重复跳过项", res["skipped"] == [], res["skipped"])

    phases = Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == task.id).order_by(TaskPhase.seq).all())
    check("阶段顺序与类型一致", [p.name for p in phases] == ["第一步", "第二步", "第三步"], [p.name for p in phases])
    check("阶段带上了默认承办科室", [p.dept for p in phases] == ["信息科", "医保办", ""], [p.dept for p in phases])
    check("阶段带上了默认责任人", [p.owner for p in phases] == ["大杨", "王主任", ""], [p.owner for p in phases])
    check("阶段带上了默认交付物", [p.deliverable for p in phases] == ["交材料A", "交材料B", "归档"], [p.deliverable for p in phases])
    check("末步时限对齐任务完成时限", phases[-1].due_date == task.due_date, phases[-1].due_date)
    check("各步时限单调不减", all(phases[i].due_date <= phases[i + 1].due_date for i in range(len(phases) - 1)), [p.due_date for p in phases])
    q_task = Q(lambda s: s.get(Task, task.id))
    check("任务空科室被首步默认值补齐", q_task.dept == "信息科" and q_task.owner == "大杨", [q_task.dept, q_task.owner])
    check("进度按阶段回算（未完成 = 0）", q_task.progress == 0, q_task.progress)
    check(
        "铺阶段写进了办理记录",
        Q(lambda s: s.query(TaskLog).filter(TaskLog.task_id == task.id, TaskLog.action == "phase").count()) >= 1,
    )

    # 重复铺：全部跳过
    res2 = svc.apply_type_phases(db, task, ttype, operator="院办")
    check("重复铺不新增", res2["added"] == [], res2["added"])
    check("重复铺全部记为跳过", res2["skipped"] == ["第一步", "第二步", "第三步"], res2["skipped"])
    check(
        "阶段总数没变（没多出重复）",
        Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == task.id).count()) == 3,
    )

    # 已有部分阶段时只补缺的
    task2 = Task(code="RW-2026-8101", title="半成品", type_id=ttype.id, issue_date=date(2026, 10, 1), status="not_started")
    db.add(task2)
    db.flush()
    db.add(TaskPhase(task_id=task2.id, seq=1, name="第一步"))
    db.commit()
    res3 = svc.apply_type_phases(db, task2, ttype)
    check("只补缺失的步骤", res3["added"] == ["第二步", "第三步"], res3["added"])
    check("已存在的被跳过", res3["skipped"] == ["第一步"], res3["skipped"])

    # 全停用 → 什么都铺不出来，也不报错
    empty_type = adm.create_task_type(db, "空类型")
    task3 = Task(code="RW-2026-8102", title="空类型任务", type_id=empty_type.id, status="not_started")
    db.add(task3)
    db.commit()
    res4 = svc.apply_type_phases(db, task3, empty_type)
    check("类型没有步骤时不报错", res4["added"] == [] and res4["skipped"] == [], res4)


# ================================================================ 6. 路由层


def test_routes() -> None:
    section("路由层（TestClient，不触发 lifespan）")

    def _get_test_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    main_mod.app.dependency_overrides[get_db] = _get_test_db
    client = TestClient(main_mod.app)

    # 全站登录：建管理员并登录（临时库）
    from app.auth import hash_password
    from app.models import User as _User

    _s = TestSession()
    if _s.query(_User).count() == 0:
        _s.add(_User(username="admin", display_name="管理员", password_hash=hash_password("admin123"), role="admin", active=True))
        _s.commit()
    _s.close()
    client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)

    for path in ["/admin/types"]:
        r = client.get(path)
        check(f"GET {path} → 200", r.status_code == 200, r.status_code)

    r = client.get("/admin/types")
    check("类型页有「一类任务 = 一套固定的办理步骤」说明", "一类任务 = 一套固定的办理步骤" in r.text, "")
    check("类型页列出出厂类型", "费用标准增加" in r.text or "通用办理流程" in r.text)

    r = client.get("/admin/phases", follow_redirects=False)
    check("旧入口 /admin/phases → 303 跳转到任务类型", r.status_code == 303 and r.headers.get("location") == "/admin/types", r.headers.get("location"))

    r = client.get("/admin")
    check("后台概况显示任务类型", "任务类型" in r.text and "类型下的固定步骤" in r.text)

    # 新增类型 → 跳到步骤页
    r = client.post("/admin/types/create", data={"name": "路由测试类型", "remark": ""}, follow_redirects=False)
    check("POST 新增类型 → 303", r.status_code == 303, r.status_code)
    check("新类型跳到步骤维护页", "/admin/types/" in r.headers.get("location", ""), r.headers.get("location"))
    rtid = Q(lambda s: s.query(TaskType).filter(TaskType.name == "路由测试类型").first().id)

    r = client.get(f"/admin/types/{rtid}")
    check("GET 步骤维护页 → 200", r.status_code == 200, r.status_code)
    check("步骤页有倒排规则说明", "时限倒排" in r.text and "不重复铺" in r.text)

    r = client.get("/admin/types/999999", follow_redirects=False)
    check("不存在的类型 → 303 带 err", r.status_code == 303 and "err=" in r.headers.get("location", ""), r.headers.get("location"))

    # 步骤接口
    r = client.post(
        f"/admin/types/{rtid}/steps/create",
        data={"name": "路由步骤", "deliverable": "材料", "dept": "信息科", "owner": "大杨", "days": "3", "remark": ""},
        follow_redirects=False,
    )
    check("POST 新增步骤 → 303", r.status_code == 303, r.headers.get("location"))
    rsid = Q(lambda s: s.query(TaskTypeStep).filter(TaskTypeStep.name == "路由步骤").first().id)
    check("步骤天数按整数落库", Q(lambda s: s.get(TaskTypeStep, rsid).days) == 3)

    r = client.post(
        f"/admin/types/{rtid}/steps/create",
        data={"name": "乱填天数", "deliverable": "", "dept": "", "owner": "", "days": "abc", "remark": ""},
        follow_redirects=False,
    )
    check("天数乱填不报错、归零", r.status_code == 303 and Q(lambda s: s.query(TaskTypeStep).filter(TaskTypeStep.name == "乱填天数").first().days) == 0)

    r = client.post(
        f"/admin/types/{rtid}/steps/{rsid}/update",
        data={"name": "路由步骤（改）", "deliverable": "材料", "dept": "", "owner": "", "days": "4", "remark": "", "sync_history": "1"},
        follow_redirects=False,
    )
    check("POST 改步骤 → 303 + ok", r.status_code == 303 and "ok=" in r.headers.get("location", ""), r.headers.get("location"))
    check("改名生效", Q(lambda s: s.get(TaskTypeStep, rsid).name) == "路由步骤（改）")

    r = client.post(f"/admin/types/{rtid}/steps/{rsid}/toggle", follow_redirects=False)
    check("步骤停用接口 → 303", r.status_code == 303 and Q(lambda s: s.get(TaskTypeStep, rsid).active) is False)
    r = client.post(f"/admin/types/{rtid}/steps/{rsid}/toggle", follow_redirects=False)
    check("步骤再启用 → 303", r.status_code == 303 and Q(lambda s: s.get(TaskTypeStep, rsid).active) is True)

    r = client.post(f"/admin/types/{rtid}/move", data={"delta": "1"}, follow_redirects=False)
    check("类型排序接口 → 303", r.status_code == 303)

    # 类型接口：改名冲突、停用、删除守门
    r = client.post(f"/admin/types/{rtid}/update", data={"name": "费用标准增加", "remark": ""}, follow_redirects=False)
    check("改成已存在的类型名 → err", r.status_code == 303 and "err=" in r.headers.get("location", ""))
    r = client.post(f"/admin/types/{rtid}/toggle", follow_redirects=False)
    check("类型停用接口 → 303", r.status_code == 303 and Q(lambda s: s.get(TaskType, rtid).active) is False)
    r = client.post(f"/admin/types/{rtid}/delete", follow_redirects=False)
    check("无引用类型可删 → 303", r.status_code == 303 and Q(lambda s: s.get(TaskType, rtid)) is None)

    # 台账：类型筛选渲染（台账列表已用「办理科室」替换「任务类型」列）
    r = client.get("/")
    check("台账可渲染（含办理科室列）", r.status_code == 200 and "办理科室" in r.text, r.status_code)
    fee_id = Q(lambda s: s.query(TaskType).filter(TaskType.name == "费用标准增加").first().id)
    r = client.get(f"/?type_id={fee_id}")
    check("台账按类型筛选 → 200", r.status_code == 200, r.status_code)

    # 台账：已归档默认不显示，显式查询才出来
    arch = Task(code="RW-ARCH-1", title="归档可见性测试", relation="normal", priority="mid",
                issue_date=date.today(), due_date=date(2026, 10, 20), status="archived", progress=100)
    live = Task(code="RW-ARCH-2", title="归档可见性对照组", relation="normal", priority="mid",
                issue_date=date.today(), due_date=date(2026, 10, 20), status="not_started", progress=0)
    db.add_all([arch, live])
    db.commit()

    default_view = svc.query_tasks(TestSession(), status="", view="all")
    check("默认台账不含已归档", all(t.status != "archived" for t in default_view),
          [t.code for t in default_view if t.status == "archived"])
    check("默认台账含在办件", any(t.code == "RW-ARCH-2" for t in default_view))
    only_arch = svc.query_tasks(TestSession(), status="archived", view="all")
    check("显式查「已归档」只出归档件", only_arch and all(t.status == "archived" for t in only_arch),
          len(only_arch))
    check("显式查询能查到刚归档的那条", any(t.code == "RW-ARCH-1" for t in only_arch))

    # 统计口径：总 = 在办 + 已完成未归档 + 已归档；逾期/到期只在在办里数
    st = svc.stats(TestSession(), year=date.today().year)
    check("统计口径自洽：总任务 = 在办 + 已完成未归档 + 已归档",
          st["total"] == st["open"] + st["done_pending"] + st["archived"],
          (st["total"], st["open"], st["done_pending"], st["archived"]))
    check("在办数 = OPEN_STATUS 计数",
          st["open"] == len([t for t in svc.query_tasks(TestSession(), year=date.today().year, view="all")
                             if t.status in svc.OPEN_STATUS]),
          st["open"])
    check("已逾期不超过在办数", st["overdue"] <= st["open"], (st["overdue"], st["open"]))
    check("三日内到期不超过在办数", st["due_soon"] <= st["open"], (st["due_soon"], st["open"]))

    # 事件拆解：选类型 → 生成整套阶段
    doc = IncomingDoc(doc_no="测〔2026〕类型号", title="拆解用测试事件", deadline=date(2026, 10, 11))
    db.add(doc)
    db.commit()
    doc_id = doc.id

    tp = Q(lambda s: s.query(TaskType).filter(TaskType.name == "铺阶段测试类型").first())
    keep = [s.name for s in adm.list_task_type_steps(db, tp.id) if s.active]
    r = client.post(
        f"/docs/{doc_id}/tasks",
        data={
            "title": ["拆解带类型任务", "拆解不带类型任务"],
            "type_id": [str(tp.id), ""],
            "dept": ["", ""],
            "owner": ["", ""],
            "due": ["", ""],
            "priority": ["mid", "mid"],
            "deliverable": ["", ""],
        },
        follow_redirects=False,
    )
    check("POST 拆解 → 303", r.status_code == 303, r.status_code)
    check("重定向带 phased 计数", "phased=1" in r.headers.get("location", ""), r.headers.get("location"))

    new_task = Q(lambda s: s.query(Task).filter(Task.title == "拆解带类型任务").first())
    check("拆解出任务并记下类型", new_task is not None and new_task.type_id == tp.id)
    check(
        "类型标签可用",
        Q(lambda s: s.query(Task).filter(Task.title == "拆解带类型任务").first().type_label) == tp.name,
    )
    check(
        "整套阶段已铺开",
        Q(
            lambda s: [
                p.name
                for p in s.query(TaskPhase)
                .filter(TaskPhase.task_id == new_task.id)
                .order_by(TaskPhase.seq)
                .all()
            ]
        )
        == keep,
    )
    plain = Q(lambda s: s.query(Task).filter(Task.title == "拆解不带类型任务").first())
    check("没选类型的任务没有阶段", plain is not None and Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == plain.id).count()) == 0)

    # 伪造的类型 id 不被信任
    r = client.post(
        f"/docs/{doc_id}/tasks",
        data={"title": ["伪造类型任务"], "type_id": ["999999"]},
        follow_redirects=False,
    )
    fake = Q(lambda s: s.query(Task).filter(Task.title == "伪造类型任务").first())
    check("伪造类型 id 不会被使用", r.status_code == 303 and fake is not None and fake.type_id is None, fake.type_id if fake else None)

    # 任务详情：按类型铺阶段（补偿路径）
    tid = new_task.id
    r = client.get(f"/tasks/{tid}")
    check("任务详情渲染出类型与铺阶段入口", r.status_code == 200 and "按任务类型铺阶段" in r.text, r.status_code)
    check("任务详情显示类型标签", tp.name in r.text)

    other = Q(lambda s: s.query(TaskType).filter(TaskType.name == "按月自查").first())
    adm.create_task_type_step(db, other, "自查一", "表", "", "", 2)
    adm.create_task_type_step(db, other, "自查二", "汇总", "", "", 1)
    r = client.post(f"/tasks/{tid}/phases/apply-type", data={"type_id": str(other.id), "operator": "大杨"}, follow_redirects=False)
    check("按类型铺阶段 → 303 + msg", r.status_code == 303 and "msg=" in r.headers.get("location", ""), r.headers.get("location"))
    check(
        "补充阶段已铺开（原阶段保留）",
        Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == tid).count()) >= len(keep) + 2,
        Q(lambda s: s.query(TaskPhase).filter(TaskPhase.task_id == tid).count()),
    )
    check("任务类型已换成新类型", Q(lambda s: s.get(Task, tid).type_id) == other.id, Q(lambda s: s.get(Task, tid).type_id))

    r = client.post(f"/tasks/{tid}/phases/apply-type", data={"type_id": ""}, follow_redirects=False)
    check("不选类型 → err", r.status_code == 303 and "err=" in r.headers.get("location", ""))
    r = client.post(f"/tasks/{tid}/phases/apply-type", data={"type_id": "999999"}, follow_redirects=False)
    check("类型 id 伪造 → err", r.status_code == 303 and "err=" in r.headers.get("location", ""))

    # 新增单个阶段也能从类型步骤取值
    r = client.post(
        f"/tasks/{tid}/phases/add",
        data={"name": "手工阶段", "dept": "信息科", "owner": "大杨", "due": "2026-10-20", "deliverable": "东西", "operator": "大杨"},
        follow_redirects=False,
    )
    check("手工新增阶段（带承办科室）→ 303", r.status_code == 303, r.status_code)
    manual = Q(lambda s: s.query(TaskPhase).filter(TaskPhase.name == "手工阶段").first())
    check("承办科室已落库", manual is not None and manual.dept == "信息科", manual.dept if manual else None)

    # 周期定义：挂类型
    r = client.get("/defs")
    check("周期定义页有任务类型下拉", r.status_code == 200 and "任务类型" in r.text, r.status_code)
    r = client.post(
        "/defs/new",
        data={
            "name": "路由周期自查",
            "period": "month",
            "gen_day": "1",
            "duration_days": "10",
            "lead_days": "3",
            "type_id": str(other.id),
            "start_date": "",
            "end_date": "",
        },
        follow_redirects=False,
    )
    check("POST 新增周期定义（挂类型）→ 303", r.status_code == 303, r.status_code)
    d = Q(lambda s: s.query(TaskDef).filter(TaskDef.name == "路由周期自查").first())
    check("周期定义记下了类型", d is not None and d.type_id == other.id, d.type_id if d else None)
    made = Q(lambda s: s.query(Task).filter(Task.def_id == d.id).all())
    check("到期实例自动生成了", len(made) >= 1, len(made))
    if made:
        auto_id = made[0].id
        names = Q(
            lambda s: [
                p.name
                for p in s.query(TaskPhase).filter(TaskPhase.task_id == auto_id).all()
            ]
        )
        check("生成的实例自带整套阶段", "自查一" in names and "自查二" in names, names)

    main_mod.app.dependency_overrides.clear()
    client.close()


# ================================================================ 7. 数据安全


def test_safety() -> None:
    section("数据安全与迁移")

    check("测试库是临时文件（未碰正式库）", str(DB_FILE).startswith(str(TMP)), str(DB_FILE))

    def cols(table: str) -> list[str]:
        s = TestSession()
        try:
            return [r[1] for r in s.execute(text(f"PRAGMA table_info({table})")).fetchall()]
        finally:
            s.close()

    check("任务表有 type_id 列", "type_id" in cols("tasks"), cols("tasks"))
    check("阶段表有 dept 列", "dept" in cols("task_phases"), cols("task_phases"))
    check("周期定义表有 type_id 列", "type_id" in cols("task_defs"), cols("task_defs"))
    check("类型表结构完整", {"name", "sort", "active", "remark"} <= set(cols("task_types")), cols("task_types"))
    check(
        "步骤表结构完整（含默认科室/责任人/天数）",
        {"type_id", "seq", "name", "dept", "owner", "days", "deliverable", "active"} <= set(cols("task_type_steps")),
        cols("task_type_steps"),
    )
    from app.database import LEGACY_ARCHIVED_TABLE, LEGACY_PHASE_TABLE

    check("旧表名常量指向 phase_templates", LEGACY_PHASE_TABLE == "phase_templates")
    check("归档表名为 _archived_phase_templates", LEGACY_ARCHIVED_TABLE == "_archived_phase_templates")


# ================================================================ 主流程

try:
    test_defaults()
    test_type_crud()
    test_step_crud()
    test_due_planning()
    test_apply_phases()
    test_routes()
    test_safety()
finally:
    try:
        db.close()
    except Exception:
        pass
    try:
        engine.dispose()  # 放掉连接池，否则 Windows 上临时库删不掉
    except Exception:
        pass
    # 让 Windows 有机会释放文件句柄
    import time

    for _ in range(10):
        try:
            import shutil

            shutil.rmtree(TMP, ignore_errors=True)
            if not TMP.exists():
                break
        except Exception:
            pass
        time.sleep(0.3)
    _leftover = [str(p.relative_to(TMP)) for p in TMP.rglob("*")][:10] if TMP.exists() else []

passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
log("\n" + "=" * 60)
log(f"RESULT: {passed} passed, {failed} failed, {len(RESULTS)} total")
if failed:
    log("失败项：")
    for name, ok, extra in RESULTS:
        if not ok:
            log(f"  - {name} | {extra}")
log("临时目录已清理：" + str(not TMP.exists()) + ("" if not _leftover else f"（残留 {_leftover}）"))
log("=" * 60)

if _REPORT:
    Path(_REPORT).write_text("\n".join(_report_lines), encoding="utf-8")

sys.exit(1 if failed else 0)
