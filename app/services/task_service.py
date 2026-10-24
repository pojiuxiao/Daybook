"""任务相关的业务逻辑：编号、状态流转、周期实例生成、台账查询。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.models import (
    STATUS_FLOW,
    STATUS_LABELS,
    STATUS_TONE,
    IncomingDoc,
    Task,
    TaskAttachment,
    TaskDef,
    TaskLog,
    TaskPhase,
)

# 未办结状态（用于统计"在办"）
OPEN_STATUS = ("not_started", "doing", "reviewing", "rectifying")


# ---------------------------------------------------------------- 编号


def next_task_code(db: Session, year: Optional[int] = None) -> str:
    """生成任务编号 RW-YYYY-0001，按年连续。"""
    year = year or date.today().year
    prefix = f"RW-{year}-"
    last = (
        db.query(Task)
        .filter(Task.code.like(prefix + "%"))
        .order_by(Task.code.desc())
        .first()
    )
    seq = 1
    if last:
        try:
            seq = int(last.code.rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:04d}"


# ---------------------------------------------------------------- 周期计算


def period_key(period: str, d: date) -> str:
    """给定周期类型与日期，返回该期的期次标识。"""
    if period == "week":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    if period == "month":
        return f"{d.year}-{d.month:02d}"
    if period == "quarter":
        return f"{d.year}-Q{(d.month - 1) // 3 + 1}"
    if period == "half_year":
        return f"{d.year}-H{1 if d.month <= 6 else 2}"
    if period == "year":
        return f"{d.year}"
    if period == "day":
        return d.isoformat()
    return ""


def period_start(period: str, d: date) -> date:
    """返回 d 所属周期的第一天。"""
    if period == "week":
        return d - timedelta(days=d.weekday())
    if period == "month":
        return d.replace(day=1)
    if period == "quarter":
        m = (d.month - 1) // 3 * 3 + 1
        return date(d.year, m, 1)
    if period == "half_year":
        m = 1 if d.month <= 6 else 7
        return date(d.year, m, 1)
    if period == "year":
        return date(d.year, 1, 1)
    if period == "day":
        return d
    return d


def next_period_start(period: str, start: date) -> date:
    """返回下一个周期的第一天。"""
    if period == "week":
        return start + timedelta(days=7)
    if period == "month":
        y, m = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
        return date(y, m, 1)
    if period == "quarter":
        m = start.month + 3
        y = start.year
        if m > 12:
            m -= 12
            y += 1
        return date(y, m, 1)
    if period == "half_year":
        return date(start.year + 1, 1, 1) if start.month == 7 else date(start.year, 7, 1)
    if period == "year":
        return date(start.year + 1, 1, 1)
    if period == "day":
        return start + timedelta(days=1)
    return start


def iter_period_starts(period: str, start: date, end: date) -> list[date]:
    """列出 start~end 之间所有周期的第一天。"""
    if period == "none":
        return []
    out: list[date] = []
    cur = period_start(period, start)
    guard = 0
    while cur <= end and guard < 600:
        out.append(cur)
        cur = next_period_start(period, cur)
        guard += 1
    return out


def gen_date_of(defn: TaskDef, pstart: date) -> date:
    """某一期的实例生成日。"""
    if defn.period == "day":
        return pstart  # 每日：当天即生成，gen_day 不生效
    day = max(1, min(28, defn.gen_day or 1))
    if defn.period == "week":
        return pstart + timedelta(days=min(6, max(0, day - 1)))
    return pstart.replace(day=day)


# ---------------------------------------------------------------- 周期实例生成


def materialize_due_tasks(db: Session, today: Optional[date] = None) -> list[Task]:
    """把所有到期该生成的周期任务实例补出来（幂等，可反复调用）。"""
    today = today or date.today()
    created: list[Task] = []

    defs = db.query(TaskDef).filter(TaskDef.active.is_(True)).all()
    for defn in defs:
        if defn.period == "none":
            continue
        begin = defn.start_date or date(today.year, 1, 1)
        stop = defn.end_date or today
        if stop > today:
            stop = today
        if begin > stop:
            continue

        skip = {s.strip() for s in (defn.skip_periods or "").split(",") if s.strip()}
        existing = {
            t.period_label
            for t in db.query(Task).filter(Task.def_id == defn.id).all()
        }

        for pstart in iter_period_starts(defn.period, begin, stop):
            key = period_key(defn.period, pstart)
            if not key or key in skip or key in existing:
                continue
            gdate = gen_date_of(defn, pstart)
            if gdate > today:
                continue

            task = Task(
                code=next_task_code(db, gdate.year),
                title=f"{defn.name}（{key}）",
                content=(defn.content_tpl or defn.name).replace("{period}", key),
                deliverable=defn.deliverable,
                def_id=defn.id,
                type_id=defn.type_id,
                period_label=key,
                relation="normal",
                dept=defn.dept,
                owner=defn.owner,
                priority="mid",
                issue_date=gdate,
                due_date=gdate + timedelta(days=defn.duration_days or 20),
                status="not_started",
                progress=0,
            )
            db.add(task)
            db.flush()
            db.add(
                TaskLog(
                    task_id=task.id,
                    action="create",
                    content=f"周期任务自动生成（{defn.period} · {key}），依据：{defn.source or defn.name}",
                    operator="系统",
                )
            )
            # 周期定义挂了任务类型 → 新一期实例自动铺好整套固定步骤
            if defn.task_type:
                apply_type_phases(db, task, defn.task_type, operator="系统")
            # 周期定义自带阶段模板 → 直接铺成办理阶段（重名的跳过，不与类型冲突）
            if (defn.phases_tpl or "").strip():
                apply_tpl_phases(db, task, defn.phases_tpl, operator="系统")
            created.append(task)
            existing.add(key)

    if created:
        db.commit()
    return created


# ---------------------------------------------------------------- 状态流转


def change_status(
    db: Session,
    task: Task,
    new_status: str,
    operator: str = "",
    note: str = "",
    action: Optional[str] = None,
) -> Task:
    """按封闭状态机流转，并写办理记录。"""
    if new_status == task.status:
        return task

    allowed = STATUS_FLOW.get(task.status, [])
    if new_status not in allowed:
        raise ValueError(
            f"状态不允许从「{STATUS_LABELS.get(task.status, task.status)}」"
            f"直接变更为「{STATUS_LABELS.get(new_status, new_status)}」"
        )

    old = task.status
    task.status = new_status

    if new_status == "doing":
        if task.progress == 0:
            task.progress = 10
    elif new_status == "reviewing":
        task.progress = max(task.progress, 80)
    elif new_status == "done":
        task.progress = 100
        if not task.finish_date:
            task.finish_date = date.today()
    elif new_status == "archived":
        task.progress = 100
        if not task.finish_date:
            task.finish_date = date.today()

    if action is None:
        if new_status == "doing" and old == "reviewing":
            action = "return"
        else:
            action = {
                "doing": "progress",
                "reviewing": "submit",
                "done": "finish",
                "rectifying": "derive",
                "archived": "archive",
            }.get(new_status, "remark")

    db.add(
        TaskLog(
            task_id=task.id,
            action=action,
            content=note or f"{STATUS_LABELS.get(old, old)} → {STATUS_LABELS.get(new_status, new_status)}",
            operator=operator,
        )
    )
    db.commit()
    db.refresh(task)
    return task


# ---------------------------------------------------------------- 派生整改


def derive_rectify_task(
    db: Session,
    parent: Task,
    title: str,
    dept: str = "",
    owner: str = "",
    due_date: Optional[date] = None,
    content: str = "",
    deliverable: str = "",
    operator: str = "",
) -> Task:
    """从已办结任务派生一条整改任务，挂回原任务形成任务链。"""
    if parent.status not in ("done", "rectifying"):
        raise ValueError("只有已办结（或整改中）的任务才能派生整改任务")

    child = Task(
        code=next_task_code(db),
        title=title,
        content=content,
        deliverable=deliverable,
        parent_id=parent.id,
        relation="rectify",
        dept=dept or parent.dept,
        owner=owner or parent.owner,
        priority="high",
        issue_date=date.today(),
        due_date=due_date,
        status="not_started",
        progress=0,
    )
    db.add(child)
    db.flush()

    db.add(
        TaskLog(
            task_id=child.id,
            action="create",
            content=f"派生自 {parent.code}「{parent.title}」",
            operator=operator or "院办",
        )
    )

    if parent.status == "done":
        parent.status = "rectifying"
        parent.progress = 100
    db.add(
        TaskLog(
            task_id=parent.id,
            action="derive",
            content=f"派生整改任务 {child.code}「{child.title}」",
            operator=operator or "院办",
        )
    )

    # 佐证材料清单沿用原任务的模板
    for att in parent.attachments:
        db.add(
            TaskAttachment(
                task_id=child.id,
                name=att.name,
                status="pending",
            )
        )

    db.commit()
    db.refresh(child)
    return child


def archive_chain_if_closed(db: Session, task: Task, operator: str = "") -> None:
    """整改任务办结后，若整条链都办完，则把原任务一并归档闭环。"""
    root = task
    guard = 0
    while root.parent is not None and guard < 20:
        root = root.parent
        guard += 1

    if root is task:
        return

    siblings = _collect_chain(db, root)
    if all(t.status in ("done", "archived") for t in siblings):
        for t in siblings:
            if t.status == "done":
                t.status = "archived"
                db.add(
                    TaskLog(
                        task_id=t.id,
                        action="archive",
                        content="整链办结，自动归档闭环",
                        operator=operator or "系统",
                    )
                )
        db.commit()


def _collect_chain(db: Session, root: Task) -> list[Task]:
    """收集整条链上的所有任务。"""
    out: list[Task] = []
    stack = [root]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if node.id in seen:
            continue
        seen.add(node.id)
        out.append(node)
        for child in db.query(Task).filter(Task.parent_id == node.id).all():
            stack.append(child)
    return out


# ---------------------------------------------------------------- 阶段


def plan_phase_due_dates(
    issue: Optional[date], due: Optional[date], days: list[int]
) -> list[Optional[date]]:
    """给各步骤倒排截止日。

    规则（尽量让"最后一步 = 事件要求时限"）：
    - 有要求时限：按各步"预计办理天数"的比例切分剩余天数，末步落在要求时限上；
      时限紧到不够分时自动压缩，但保证日期不倒退、不早于下达日。
    - 没有要求时限：从下达日按各步天数顺次累加，给出相对排期。
    """
    n = len(days)
    if n == 0:
        return []
    start = issue or date.today()

    if due is None:
        out: list[Optional[date]] = []
        cur = start
        for d in days:
            cur = cur + timedelta(days=max(1, int(d or 1)))
            out.append(cur)
        return out

    total = (due - start).days
    if total <= 0:
        return [due] * n

    weights = [max(1, int(d or 1)) for d in days]
    weight_sum = sum(weights)

    out = []
    acc = 0.0
    for w in weights:
        acc += w * total / weight_sum
        dt = start + timedelta(days=int(round(acc)))
        dt = min(dt, due)
        if out and dt < out[-1]:
            dt = out[-1]
        out.append(max(dt, start))
    out[-1] = due  # 末步严格对齐要求时限
    return out


def apply_type_phases(db: Session, task: Task, ttype, operator: str = "") -> dict:
    """按任务类型把整套固定步骤铺成这条任务的办理阶段。

    - 重名的阶段跳过，不重复铺（重复点一次不会多出一堆阶段）
    - 截止日按类型里各步的"预计办理天数"相对倒排，末步对齐任务时限
    - 任务自己没填责任科室/责任人时，用第一步的默认值补上
    """
    steps = [s for s in ttype.steps if s.active]
    # 从库里直接取已有阶段名（不读 task.phases 的会话缓存）——同一个会话里刚按
    # task_id 加过阶段时，缓存里可能是空的，会误判成"没铺过"而重复铺一遍
    existing = {
        name
        for (name,) in db.query(TaskPhase.name).filter(TaskPhase.task_id == task.id).all()
    }
    add_steps = [s for s in steps if s.name not in existing]
    skipped = [s.name for s in steps if s.name in existing]

    issue = task.issue_date or date.today()
    dates = plan_phase_due_dates(issue, task.due_date, [max(1, s.days or 1) for s in add_steps])

    seq = (
        db.query(func.max(TaskPhase.seq)).filter(TaskPhase.task_id == task.id).scalar() or 0
    ) + 1
    added = []
    for step, d in zip(add_steps, dates):
        db.add(
            TaskPhase(
                task_id=task.id,
                seq=seq,
                name=step.name,
                dept=step.dept,
                owner=step.owner,
                due_date=d,
                deliverable=step.deliverable,
                status="not_started",
            )
        )
        seq += 1
        added.append(step.name)

    if add_steps:
        first = add_steps[0]
        if not task.dept and first.dept:
            task.dept = first.dept
        if not task.owner and first.owner:
            task.owner = first.owner

    if added:
        db.add(
            TaskLog(
                task_id=task.id,
                action="phase",
                content=f"按任务类型「{ttype.name}」铺开 {len(added)} 个阶段：" + "、".join(added),
                operator=operator,
            )
        )
    db.commit()
    sync_task_progress_from_phases(db, task)
    return {"added": added, "skipped": skipped}


def parse_phases_tpl(phases_tpl: str) -> list[dict]:
    """解析周期定义里的阶段模板。

    每行一条：`阶段名｜承办科室｜天数`，科室与天数可省（也接受半角 |）。
    `内容收集｜医务科｜5` / `汇总上报` 都合法。空行、注释（# 开头）忽略。
    """
    out: list[dict] = []
    for raw in (phases_tpl or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.replace("｜", "|").split("|")]
        name = parts[0]
        if not name:
            continue
        dept = parts[1] if len(parts) > 1 else ""
        days = 1
        if len(parts) > 2 and parts[2]:
            try:
                days = max(1, int(parts[2]))
            except ValueError:
                days = 1
        out.append({"name": name, "dept": dept, "days": days})
    return out


def apply_tpl_phases(db: Session, task: Task, phases_tpl: str, operator: str = "") -> dict:
    """把周期定义自带的阶段模板铺成这条任务的办理阶段。

    - 截止日按各行天数相对倒排，末步对齐任务完成时限（与类型铺阶段同一套算法）
    - 重名阶段跳过，不重复铺
    """
    items = parse_phases_tpl(phases_tpl)
    if not items:
        return {"added": [], "skipped": []}
    existing = {
        name
        for (name,) in db.query(TaskPhase.name).filter(TaskPhase.task_id == task.id).all()
    }
    add_items = [it for it in items if it["name"] not in existing]
    skipped = [it["name"] for it in items if it["name"] in existing]

    issue = task.issue_date or date.today()
    dates = plan_phase_due_dates(issue, task.due_date, [it["days"] for it in add_items])

    seq = (
        db.query(func.max(TaskPhase.seq)).filter(TaskPhase.task_id == task.id).scalar() or 0
    ) + 1
    added = []
    for it, d in zip(add_items, dates):
        db.add(
            TaskPhase(
                task_id=task.id,
                seq=seq,
                name=it["name"],
                dept=it["dept"],
                owner="",
                due_date=d,
                deliverable="",
                status="not_started",
            )
        )
        seq += 1
        added.append(it["name"])

    if add_items and not task.dept:
        first = add_items[0]
        if first["dept"]:
            task.dept = first["dept"]

    if added:
        db.add(
            TaskLog(
                task_id=task.id,
                action="phase",
                content=f"按周期定义的阶段模板铺开 {len(added)} 个阶段：" + "、".join(added),
                operator=operator or "系统",
            )
        )
        db.commit()
        sync_task_progress_from_phases(db, task)
    return {"added": added, "skipped": skipped}


def sync_task_progress_from_phases(db: Session, task: Task) -> None:
    """按阶段完成度回写任务进度。"""
    phases = task.phases
    if not phases:
        return
    done = sum(1 for p in phases if p.status == "done")
    task.progress = int(round(done / len(phases) * 100))
    # 自动推进第一个未开始阶段
    for p in phases:
        if p.status == "not_started" and task.status == "doing":
            p.status = "doing"
            break
    db.commit()


def delete_incomplete_tasks_by_def(db: Session, defn: TaskDef, operator: str = "") -> int:
    """停用周期定义时，删除该定义已生成且**未完成**的实例（不删 done / archived）。

    - 未完成 = 状态不在 {"done", "archived"}（即台账里还在办的）
    - 物理删除各任务的归档文件，再用 ORM 级联清掉阶段 / 办理记录 / 附件 / 文件行
    - 返回删除的条数
    """
    from app.services import archive as arch

    done_set = {"done", "archived"}
    tasks = (
        db.query(Task)
        .filter(Task.def_id == defn.id, Task.status.notin_(done_set))
        .all()
    )
    n = 0
    for t in tasks:
        for f in list(t.files):  # 物理删除磁盘上的归档文件
            arch.delete_stored(f)
        db.delete(t)  # 级联删 phases / logs / attachments / files 行
        n += 1
    if n:
        db.commit()
    return n


# ---------------------------------------------------------------- 台账查询


def query_tasks(
    db: Session,
    year: Optional[int] = None,
    dept: str = "",
    status: str = "",
    keyword: str = "",
    view: str = "main",
    type_id: Optional[int] = None,
    doc_id: Optional[int] = None,
    def_id: Optional[int] = None,
    include_archived: bool = False,
) -> list[Task]:
    """台账查询。view=main 主线视图（周期任务只留最新一期，整改任务折进链里）。

    doc_id：只看某个事件拆出的任务（事件详情「打印相关清单」用，精确匹配而非文号模糊搜）。
    """
    q = db.query(Task)

    if doc_id:
        q = q.filter(Task.doc_id == doc_id).options(joinedload(Task.doc))

    if def_id:
        q = q.filter(Task.def_id == def_id).options(joinedload(Task.doc))

    if year:
        q = q.filter(
            or_(
                Task.issue_date >= date(year, 1, 1),
                Task.issue_date.is_(None),
            ),
            or_(
                Task.issue_date <= date(year, 12, 31),
                Task.issue_date.is_(None),
            ),
        )
    if dept:
        q = q.filter(Task.dept == dept)
    if type_id:
        q = q.filter(Task.type_id == type_id)
    if status == "open":
        q = q.filter(Task.status.in_(OPEN_STATUS))
    elif status == "overdue":
        q = q.filter(Task.due_date < date.today(), Task.status.in_(OPEN_STATUS))
    elif status == "due_soon":
        q = q.filter(
            Task.due_date >= date.today(),
            Task.due_date <= date.today() + timedelta(days=3),
            Task.status.in_(OPEN_STATUS),
        )
    elif status:
        q = q.filter(Task.status == status)
    else:
        # 未选状态（"全部状态"）时默认不显示已归档 —— 归档件是台账的"历史档案"，
        # 天天挂在列表里只会干扰在办件；要看得在状态筛选里显式选「已归档」
        if not include_archived:
            q = q.filter(Task.status != "archived")

    if keyword:
        like = f"%{keyword}%"
        q = q.filter(
            or_(
                Task.title.like(like),
                Task.code.like(like),
                Task.dept.like(like),
                Task.owner.like(like),
                Task.remark.like(like),
            )
        )

    tasks = q.order_by(Task.issue_date.desc().nullslast(), Task.id.desc()).all()

    # 紧急程度色标：事件登记时填的 urgency，挂在关联 doc 上；这里顺手附到任务上
    # （纯展示属性，非数据库字段，不入库）。没挂事件的默认「普通」。
    for t in tasks:
        t.urgency = t.doc.urgency if t.doc else "普通"

    if view == "main":
        tasks = _main_view(tasks)
    return tasks


def _main_view(tasks: Iterable[Task]) -> list[Task]:
    """主线视图：派生任务不单独占行；周期任务只显示最新一期。"""
    list_all = list(tasks)
    latest: dict[int, Task] = {}
    result: list[Task] = []

    for t in list_all:
        if t.parent_id:
            continue  # 派生出来的整改任务跟在父任务里展示
        if t.def_id:
            cur = latest.get(t.def_id)
            if cur is None or (t.period_label or "") > (cur.period_label or ""):
                latest[t.def_id] = t
        else:
            result.append(t)

    result.extend(latest.values())
    result.sort(key=lambda t: (t.issue_date or date.min, t.id), reverse=True)
    return result


# ---------------------------------------------------------------- 统计


def stats(db: Session, year: Optional[int] = None) -> dict:
    """台账首页指标卡。

    口径（2026-10-15 大杨定）：六张卡自洽 ——
        总任务 = 在办 + 已完成未归档 + 已归档
    - 在办：状态属于 OPEN_STATUS（未开始/进行中/待审核/整改中），**归档、已办结都不算在办**
    - 三日内到期 / 已逾期：都只在**在办件**里数（办结、归档的不再谈到期逾期）
    """
    year = year or date.today().year
    all_tasks = db.query(Task).all()
    # 与 query_tasks 的年份过滤完全同口径：没填下达日期的任务列表里显示，统计里也要数
    in_year = [t for t in all_tasks if t.issue_date is None or t.issue_date.year == year]

    today = date.today()
    open_n = sum(1 for t in in_year if t.status in OPEN_STATUS)
    done_pending = sum(1 for t in in_year if t.status == "done")
    archived_n = sum(1 for t in in_year if t.status == "archived")
    overdue_n = sum(
        1
        for t in in_year
        if t.due_date and t.due_date < today and t.status in OPEN_STATUS
    )
    due_soon_n = sum(
        1
        for t in in_year
        if t.due_date
        and today <= t.due_date <= today + timedelta(days=3)
        and t.status in OPEN_STATUS
    )
    return {
        "year": year,
        "total": len(in_year),
        "open": open_n,
        "done_pending": done_pending,
        "archived": archived_n,
        "overdue": overdue_n,
        "due_soon": due_soon_n,
        "rectify_open": sum(1 for t in all_tasks if t.relation == "rectify" and t.status in OPEN_STATUS),
    }


# ---------------------------------------------------------------- 详情组装

def task_detail(db: Session, task: Task) -> dict:
    """任务详情页所需数据。"""
    children = db.query(Task).filter(Task.parent_id == task.id).order_by(Task.id).all()
    siblings: list[Task] = []
    if task.parent_id:
        parent = db.get(Task, task.parent_id)
        if parent:
            siblings = [parent] + [c for c in parent.children if c.id != task.id]

    return {
        "task": task,
        "children": children,
        "siblings": siblings,
        "chain": task.chain,
        "doc": task.doc,
        "def": task.task_def,
        "phases": task.phases,
        "logs": sorted(task.logs, key=lambda x: x.id, reverse=True),
        "attachments": task.attachments,
        "files": task.files,
    }


def add_attachments(db: Session, task: Task, names: list[str]) -> None:
    """追加佐证材料清单项。"""
    for name in names:
        name = (name or "").strip()
        if not name:
            continue
        db.add(TaskAttachment(task_id=task.id, name=name, status="pending"))
    db.commit()


def sync_attachment_status(db: Session, att: TaskAttachment) -> None:
    """按"有没有真实附件"回写材料项状态。

    有附件 → 已交，无附件 → 待交。避免出现"标了已交但一个文件都没有"的假台账。
    """
    has = len(att.files) > 0
    att.status = "uploaded" if has else "pending"
    att.uploaded_at = datetime.now() if has else None
    db.commit()


def sync_task_attachments(db: Session, task: Task) -> None:
    """把一条任务下所有材料项的提交状态按实际附件刷新一遍。"""
    for att in task.attachments:
        sync_attachment_status(db, att)
