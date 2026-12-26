"""任务相关的业务逻辑：编号、状态流转、周期实例生成、台账查询。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.models import (
    CLOSED_STATUS,
    STATUS_FLOW,
    STATUS_LABELS,
    STATUS_TONE,
    IncomingDoc,
    Task,
    TaskAttachment,
    TaskDef,
    TaskLink,
    TaskLog,
    TaskPhase,
)

# 未办结状态（用于统计"在办"）
# 暂搁置（shelved）算在办：它是"挂起"不是"关闭"，挂起后照样占着台账、照样算逾期，
# 否则一搁置就从统计里消失，正好变成烂尾的藏身处。
# 无需整改（rect_denied）不算在办：它是有结论的收尾，归到「已完成未归档」那一档。
OPEN_STATUS = ("not_started", "doing", "reviewing", "rectifying", "shelved")


def viewer_dept_for(user: Optional[dict]) -> str:
    """按角色决定「可见性科室过滤」。

    - 普通用户(role=="user")：只能看责任科室(dept)或办理科室(handle_dept)是自己的任务，
      返回其科室名作为过滤值。
    - 管理员(admin) / 权限用户(privileged)：管理/督办方需跨科室审核，看全部，返回空串。
    - 未登录或角色缺失：返回空串（实际不会到这里，中间件已拦截）。

    配合科室(co_depts)不纳入可见性过滤——审核会签权本就只给责任/办理科室的督办人。
    """

    if not user:
        return ""
    return user.get("dept", "") if user.get("role") == "user" else ""


# ---------------------------------------------------------------- 私密可见性


def allowed_viewer_set(raw: str, creator: str = "") -> set[str]:
    """私密事件/任务的可查看用户名集合：登记人(创建人)本人 + 指定的少量用户。

    返回集合，便于 O(1) 判定。raw 是逗号分隔的用户名（通常不含创建人），
    creator 单独传入，避免重复存储。空串返回空集。
    """
    s: set[str] = set()
    if creator:
        s.add(creator)
    for u in (raw or "").split(","):
        u = u.strip()
        if u:
            s.add(u)
    return s


def _is_admin(user: Optional[dict]) -> bool:
    return bool(user) and user.get("role") == "admin"


def can_view_doc(user: Optional[dict], doc) -> bool:
    """当前用户能否查看某个事件（含私密判定）。

    - 管理员全局可见；
    - 非私密事件所有人可见；
    - 私密事件：仅登记人本人 + 指定用户可见。
    user 为 None（未登录）视为不可见，由中间件兜底拦截。
    """
    if not user:
        return False
    if _is_admin(user):
        return True
    if not getattr(doc, "is_private", False):
        return True
    return user.get("username") in allowed_viewer_set(doc.allowed_viewers, doc.created_by)


def can_view_task(user: Optional[dict], task, vdept: str = "") -> bool:
    """当前用户能否查看某条任务（含私密判定 + 科室可见性兜底）。

    - 管理员全局可见；
    - 私密任务：仅创建人 + 指定用户可见（覆盖科室可见性，私密就是要锁到人）；
    - 普通任务：沿用科室可见性（责任科室或办理科室是自己的）。
    user 为 None 视为不可见。
    """
    if not user:
        return False
    if _is_admin(user):
        return True
    if getattr(task, "is_private", False):
        return user.get("username") in allowed_viewer_set(task.allowed_viewers, getattr(task, "created_by", ""))
    if vdept:
        return task.dept == vdept or task.handle_dept == vdept
    return True


def _task_visible(t, user: Optional[dict], vdept: str, explicit_dept: str) -> bool:
    """单条任务对受限用户是否可见（供 query_tasks 的 Python 层过滤复用）。"""
    if getattr(t, "is_private", False):
        # 私密任务按人授权，与科室无关：仅创建人 + 指定用户
        return user.get("username") in allowed_viewer_set(
            t.allowed_viewers, getattr(t, "created_by", "")
        )
    if explicit_dept and t.dept != explicit_dept:
        return False
    if vdept and t.dept != vdept and t.handle_dept != vdept:
        return False
    return True


def can_urge_task(user: Optional[dict], task) -> bool:
    """判断当前用户能否对该任务发起催办。

    规则（2026-11-02 大杨定）：由**责任科室的人员**发起。
    - 普通用户：其人员所属科室（user['dept']）须等于任务的责任科室（task.dept）。
    - 管理员 / 特权用户：作为督办管理方，放行（与科室可见性放开口径一致）。
    - 未登录 / 角色缺失：不可。
    """
    if not user:
        return False
    role = user.get("role")
    if role in ("admin", "privileged"):
        return True
    return user.get("dept", "") == (task.dept or "")


def can_start_task(user: Optional[dict], task) -> bool:
    """判断当前用户能否「开始办理」该任务（not_started → doing）。

    规则（2026-11-02 大杨定）：
    - 仅**办理科室(handle_dept)**的人员可以点「开始办理」；
    - **责任科室(dept)**没有「开始办理」按钮，只能看状态；
    - 若用户同时是办理科室又是责任科室（即 user.dept == handle_dept），
      自然满足上面第一条，按钮照常显示；
    - 管理员 / 权限用户作为督办管理方，放行（与科室可见性、审核、催办的放开口径一致）。
    """
    if not user:
        return False
    role = user.get("role")
    if role in ("admin", "privileged"):
        return True
    return user.get("dept", "") == (task.handle_dept or "")


def can_resubmit_task(user: Optional[dict], task) -> bool:
    """判断当前用户能否「重新提交」被办理科室退回(rejected)的任务。

    规则（2026-11-09 大杨定）：被办理科室退回后，不再允许办理科室直接「开始办理」，
    须由**责任科室(dept)**重新发起；重新提交后任务回到「未开始」，办理科室即可再次
    「开始办理」或「拒收」。管理员/权限用户作为督办管理方放行（与科室可见性、审核、
    催办、开始办理放开口径一致）。
    """
    if not user:
        return False
    role = user.get("role")
    if role in ("admin", "privileged"):
        return True
    return user.get("dept", "") == (task.dept or "")


def can_submit_review(user: Optional[dict], task) -> bool:
    """判断当前用户能否「提交审核」（doing → reviewing）。

    规则（2026-11-03 大杨定，修 RW-2026-0003 卡死 bug）：
    - 「提交审核」是**办理科室(handle_dept)**把办完的活交去责任科室审的动作，**只能由办理科室发起**；
    - **责任科室(dept)/配合科室(co_depts)是审核方，绝不该出现「提交审核」按钮**，否则会变成
      "责任科室自己提交、自己又不能审自己"的死锁（见 RW-2026-0003）。
    - 管理员 / 权限用户作为督办管理方放行（与开始办理、审核、催办放开口径一致）。
    - 兜底：未设办理科室(handle_dept 为空)时，责任科室(dept)可代提交，避免无人可提交。
    """
    if not user:
        return False
    role = user.get("role")
    if role in ("admin", "privileged"):
        return True
    hd = task.handle_dept or ""
    if hd:
        return user.get("dept", "") == hd
    # 未设办理科室：责任科室兜底可提交
    return user.get("dept", "") == (task.dept or "")


def urge_task(db: Session, task, operator: str = "", note: str = "") -> dict:
    """对任务发起一次催办。

    仅允许对未办结任务催办（done / archived 不再催）。每次催办：
    - 催办次数 +1、记录最近催办时间与催办人；
    - 写一条 action='urge' 的办理记录（进打印稿的办理痕迹）。
    返回是否成功及原因。
    """
    if task.status in CLOSED_STATUS:
        return {"ok": False, "reason": "任务已办结、已归档或已判定无需整改，无需催办"}
    task.urge_count = (task.urge_count or 0) + 1
    task.last_urge_at = datetime.now()
    task.urged_by = operator or task.urged_by or ""
    content = f"第 {task.urge_count} 次催办"
    if note and note.strip():
        content += f"：{note.strip()}"
    db.add(
        TaskLog(
            task_id=task.id,
            action="urge",
            content=content,
            operator=operator or "系统",
        )
    )
    db.commit()
    db.refresh(task)
    return {"ok": True, "count": task.urge_count}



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

# 办结后必须冷却满这么多天才能归档（防随手办结随手归档，归档后进历史库就少人翻）
ARCHIVE_COOLDOWN_DAYS = 30


def archive_cooldown_days_left(task: Task) -> Optional[int]:
    """距可归档还需多少天。

    返回 None = 无需冷却（未记录办结日期，多为历史/直建数据，放行以免卡死）；
    返回 0 = 现在就能归档；返回正数 = 还得等这么些天。
    """
    if not task.finish_date:
        return None
    waited = (date.today() - task.finish_date).days
    left = ARCHIVE_COOLDOWN_DAYS - waited
    return max(left, 0)


def archive_blockers(db: Session, task: Task) -> list[str]:
    """归档前完整性检查：返回未通过项，空列表表示可以归档。

    为什么卡在**归档**这一道而不是录入时：件只要还在办，缺什么都能补；
    一旦归档就进了历史库，再没人回头翻。所以"没人管、没凭证、阶段没收尾"
    的件宁可当场退回补，也别扫进归档堆里。确需归档时调用方可传 force=True
    跳过检查，但会写一条办理记录说明是强行归档的。
    """
    out: list[str] = []
    if not (task.owner or "").strip():
        out.append("未指定责任人")
    if not (task.dept or "").strip():
        out.append("未指定责任科室")

    todo = [p for p in (task.phases or []) if p.status != "done"]
    if todo:
        names = "、".join(p.name for p in todo[:3]) + ("……" if len(todo) > 3 else "")
        out.append(f"还有 {len(todo)} 个阶段未办结（{names}）")

    files = task.files or []
    if not files and not task.attachments:
        out.append("未上传任何佐证材料")
    else:
        empty = [a for a in (task.attachments or []) if not a.files]
        if empty:
            names = "、".join(a.name for a in empty[:3]) + ("……" if len(empty) > 3 else "")
            out.append(f"{len(empty)} 个材料项还没上传文件（{names}）")

    # 办结后冷却：不满 30 天不让归档（归档就进了历史库，少人回头复核）
    cd = archive_cooldown_days_left(task)
    if cd:
        out.append(
            f"办结未满 {ARCHIVE_COOLDOWN_DAYS} 天，暂不能归档（还需 {cd} 天）"
        )

    return out


def change_status(
    db: Session,
    task: Task,
    new_status: str,
    operator: str = "",
    note: str = "",
    action: Optional[str] = None,
    force: bool = False,
    bypass_flow: bool = False,
) -> Task:
    """按封闭状态机流转，并写办理记录。

    bypass_flow=True 时跳过状态机校验（仅审核流程的「自审模式直接办结」这种
    受策略网关已放行、但仍要跨过 doing→done 的封闭边时使用）。
    """
    if new_status == task.status:
        return task

    allowed = STATUS_FLOW.get(task.status, [])
    if new_status not in allowed and not bypass_flow:
        raise ValueError(
            f"状态不允许从「{STATUS_LABELS.get(task.status, task.status)}」"
            f"直接变更为「{STATUS_LABELS.get(new_status, new_status)}」"
        )

    if new_status == "archived" and not force:
        blockers = archive_blockers(db, task)
        if blockers:
            raise ValueError(
                "归档前还有未完成项："
                + "；".join(blockers)
                + "。补齐后再归档；确需先归档，请勾选「强制」后重试。"
            )

    if new_status == "archived" and force:
        # 强行归档是本轮唯一能绕过检查的动作，必须留下"是强行的"这条痕迹
        note = note or "强制归档（跳过完整性检查）"

    # 供应商派单闸（2026-12-22）：有未验收的有效派单时，不许提交审核或直接办结。
    # 放在状态机之外且不看 force/bypass_flow，避免从任一入口（网页/API/未来 MCP）绕过；
    # 作废（void）与验收通过（done）都算已处理，不再拦。
    if new_status in ("reviewing", "done"):
        from app.models import Dispatch

        pending = [
            r[0] for r in db.query(Dispatch.code)
            .filter(Dispatch.task_id == task.id, Dispatch.status.notin_(("done", "void")))
            .order_by(Dispatch.id).all()
        ]
        if pending:
            codes = "、".join(pending[:5]) + ("……" if len(pending) > 5 else "")
            raise ValueError(
                f"还有 {len(pending)} 张供应商派单未验收（{codes}），请先验收或作废后再提交审核。"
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
        elif new_status == "rectifying" and old == "shelved":
            # 从暂搁置恢复整改：动作名要跟"派生整改"区分开，
            # 否则办理痕迹里会出现一条莫名其妙的「派生整改」，看不出是恢复。
            action = "unshelve"
        else:
            action = {
                "doing": "progress",
                "reviewing": "submit",
                "done": "finish",
                "rectifying": "derive",
                "shelved": "shelve",
                "rect_denied": "deny_rectify",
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
    if all(t.status in CLOSED_STATUS for t in siblings):
        # 自动归档走同一道闸：整链办完但材料没交，就停在「已办结」等人补
        blocked: list[str] = []
        for t in siblings:
            if t.status in CLOSED_STATUS and t.status != "archived":
                blocked += [f"{t.code} {b}" for b in archive_blockers(db, t)]
        if blocked:
            db.add(
                TaskLog(
                    task_id=root.id,
                    action="archive",
                    content="整链已办结，但归档检查未通过，暂不自动归档：" + "；".join(blocked[:4]),
                    operator=operator or "系统",
                )
            )
            db.commit()
            return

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
    """停用周期定义时，删除该定义已生成且**未完成**的实例（不删已收尾的）。

    - 未完成 = 状态不在 CLOSED_STATUS（即台账里还在办的；暂搁置算未完成，一并删）
    - 物理删除各任务的归档文件，再用 ORM 级联清掉阶段 / 办理记录 / 附件 / 文件行
    - 返回删除的条数
    """
    from app.services import archive as arch

    done_set = set(CLOSED_STATUS)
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
    viewer_dept: str = "",
    viewer_user: Optional[dict] = None,
) -> list[Task]:
    """台账查询。view=main 主线视图（周期任务只留最新一期，整改任务折进链里）。

    doc_id：只看某个事件拆出的任务（事件详情「打印相关清单」用，精确匹配而非文号模糊搜）。

    viewer_user：传入当前登录用户时，对**受限用户**(非管理员)在 Python 层统一做可见性过滤——
    普通任务按科室（责任科室或办理科室是自己的），私密任务按「创建人+指定用户」授权。
    这样私密任务不会被 SQL 的科室过滤误杀（私密是按人授权，与科室无关）。
    不传（如导出、后台统计）则沿用原有 SQL 过滤，行为不变。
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

    # 受限用户（非管理员）：科室 + 私密可见性放在 Python 层统一判定，
    # 避免 SQL 的 viewer_dept 过滤把「指定可见的私密任务」误杀。
    restricted = bool(viewer_user) and not _is_admin(viewer_user)
    if not restricted:
        if dept:
            q = q.filter(Task.dept == dept)
        if viewer_dept:
            # 普通用户科室可见性：责任科室或办理科室是自己的才看得到
            q = q.filter(or_(Task.dept == viewer_dept, Task.handle_dept == viewer_dept))
    if type_id:
        q = q.filter(Task.type_id == type_id)
    if status == "open":
        q = q.filter(Task.status.in_(OPEN_STATUS))
    elif status == "closed_pending":
        # 「已完成未归档」指标卡的落地页：已办结 + 已判定无需整改（两者都在等归档）。
        # 与 stats() 的 done_pending 同口径，否则卡片数字和点进去的列表对不上。
        q = q.filter(Task.status.in_(("done", "rect_denied")))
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

    # 受限用户：在 Python 层统一做可见性过滤（私密任务按人授权、普通任务按科室）
    if restricted:
        tasks = [t for t in tasks if _task_visible(t, viewer_user, viewer_dept, dept)]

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


def stats(db: Session, year: Optional[int] = None, viewer_dept: str = "") -> dict:
    """台账首页指标卡。

    口径（2026-10-15 大杨定）：六张卡自洽 ——
        总任务 = 在办 + 已完成未归档 + 已归档
    - 在办：状态属于 OPEN_STATUS（未开始/进行中/待审核/整改中/暂搁置），**归档、已办结都不算在办**
    - 三日内到期 / 已逾期：都只在**在办件**里数（办结、归档的不再谈到期逾期）
    - 无需整改：有结论但还没归档，与「已办结」同归「已完成未归档」这一档
    - viewer_dept：普通用户按科室过滤时，统计卡同步只数本科室相关任务，与列表一致。
    """
    year = year or date.today().year
    all_tasks = db.query(Task).all()
    # 与 query_tasks 的年份过滤完全同口径：没填下达日期的任务列表里显示，统计里也要数
    in_year = [t for t in all_tasks if t.issue_date is None or t.issue_date.year == year]
    if viewer_dept:
        in_year = [
            t for t in in_year if t.dept == viewer_dept or t.handle_dept == viewer_dept
        ]

    today = date.today()
    open_n = sum(1 for t in in_year if t.status in OPEN_STATUS)
    done_pending = sum(1 for t in in_year if t.status in ("done", "rect_denied"))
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


# ---------------------------------------------------------------- 首页关注区

# 紧急 / 重要都是中文字典值（普通·加急·特急 / 一般·重要·紧急），字符串比较没有意义，
# 排序必须显式定权。缺省值（空串、未登记）一律按最低档，不能让"没填"排到前面。
_URG_RANK = {"特急": 3, "加急": 2, "普通": 1}
_IMP_RANK = {"紧急": 3, "重要": 2, "一般": 1}


def focus_block(
    db: Session,
    user: Optional[dict],
    year: Optional[int] = None,
    limit: int = 8,
) -> Optional[dict]:
    """首页「需要关注」区块（2026-12-07，HAND-01 + HAND-02 合并实现）。

    按角色换视角，**口径与台账列表、统计卡完全一致**（同一个 query_tasks 出来，
    链接一律带 view=all，保证卡片上的数字和点进去的条数对得上）：

    - 管理员 / 权限用户（领导）：全院逾期、三日内到期、待审核、暂搁置 + 全院待审核清单
    - 普通用户且为科室督办人：本科室同样四项 + 本科室待审清单
    - 普通用户办理人：待我办、本科室逾期/临期/暂搁置 + 待我办清单

    「待我办」只认**该我动手**的状态，不是"跟我有关的全部"：
    - 办理科室：未开始 / 进行中（该开始、该推进）
    - 责任科室：已退回（该重新提交）
    - 督办人：待审核（该审）
    办理人自己提交上去等审的单子**不算待我办**——那是在等别人，挂在这里只会虚增。

    排序（HAND-02）：逾期天数 ↓ → 紧急度 ↓ → 重要度 ↓ → 时限近 → id。
    逾期排最前，是因为"已经欠着"比"比较急"更该先处理；同逾期天数再比紧急度。

    返回 None 表示整块不渲染：没有人员归属、或四项全是 0 且无待办时，不占页面。
    """
    if not user:
        return None
    role = (user.get("role") or "").strip()
    dept = (user.get("dept") or "").strip()
    staff_role = (user.get("staff_role") or "").strip()
    is_leader = role in ("admin", "privileged")
    if not is_leader and (role != "user" or not dept):
        # 普通用户没绑人员（dept 空）时看不到任何任务，给块空区只会误导
        return None

    y = year or date.today().year
    today = date.today()
    # view="all"：与 stats() 同口径（统计卡也是全量数，不折周期任务），
    # 链接也带 view=all，否则卡片说 5 条、点进去主线视图只剩 3 条，最容易被当成 bug。
    tasks = query_tasks(
        db,
        year=y,
        view="all",
        viewer_dept="" if is_leader else dept,
        viewer_user=user,
    )

    open_tasks = [t for t in tasks if t.status in OPEN_STATUS]
    # 「待我办」不能只在 OPEN_STATUS 里挑：**已退回(rejected)** 既不算在办、也不算已办结，
    # 但它恰恰是"该我重新提交"的活。只按在办取会把它漏掉，退回的单子就彻底没人管了。
    live_tasks = [t for t in tasks if t.status not in CLOSED_STATUS]
    overdue = [t for t in open_tasks if t.due_date and t.due_date < today]
    due_soon = [
        t for t in open_tasks
        if t.due_date and today <= t.due_date <= today + timedelta(days=3)
    ]
    reviewing = [t for t in live_tasks if t.status == "reviewing"]
    shelved = [t for t in open_tasks if t.status == "shelved"]

    qs = f"year={y}&view=all"

    if is_leader:
        kind, scope, mine_label = "leader", "全院", "待我审核（全院）"
        mine = list(reviewing)
    elif staff_role == "supervisor":
        kind, scope, mine_label = "supervisor", f"{dept}", "本科室待审"
        mine = [
            t for t in reviewing if t.dept == dept or t.handle_dept == dept
        ] + [t for t in live_tasks if t.status == "rejected" and t.dept == dept]
    else:
        kind, scope, mine_label = "handler", f"{dept}", "待我办"
        mine = [
            t for t in live_tasks
            if t.status in ("not_started", "doing") and t.handle_dept == dept
        ] + [t for t in live_tasks if t.status == "rejected" and t.dept == dept]

    def _key(t: Task):
        od = (today - t.due_date).days if (t.due_date and t.due_date < today) else 0
        return (
            -od,
            -_URG_RANK.get(t.urgency or "普通", 1),
            -_IMP_RANK.get(t.importance or "", 0),
            t.due_date or date.max,
            t.id,
        )

    mine.sort(key=_key)
    mine_total = len(mine)
    for t in mine:
        # 模板里只显示"逾期 N 天"，避免在模板里再做日期减法
        dl = t.days_left
        t.overdue_days = -dl if (dl is not None and dl < 0) else 0
    mine = mine[:limit]

    if kind == "handler":
        cards = [
            {"label": "待我办", "value": mine_total, "tone": "danger" if mine_total else "",
             # 有清单就跳到下面的清单；没有就退回在办列表，别指向一个不存在的锚点
             "href": "#focus-mine" if mine_total else f"/?{qs}&status=open",
             "hint": "未开始 / 进行中里由我科室办理的，以及被退回待重新提交的"},
            {"label": "本科室逾期", "value": len(overdue), "tone": "danger" if overdue else "",
             "href": f"/?{qs}&status=overdue", "hint": "我科室的在办件里已过完成时限的"},
            {"label": "本科室三日内到期", "value": len(due_soon), "tone": "warning" if due_soon else "",
             "href": f"/?{qs}&status=due_soon", "hint": "还剩 3 天及以内，得排进这周"},
            {"label": "本科室暂搁置", "value": len(shelved), "tone": "warning" if shelved else "",
             "href": f"/?{qs}&status=shelved", "hint": "主动挂起的整改，挂久了要有人管"},
        ]
    else:
        cards = [
            {"label": "已逾期", "value": len(overdue), "tone": "danger" if overdue else "",
             "href": f"/?{qs}&status=overdue", "hint": "在办件里已过完成时限（已办结、已归档不算）"},
            {"label": "三日内到期", "value": len(due_soon), "tone": "warning" if due_soon else "",
             "href": f"/?{qs}&status=due_soon", "hint": "还剩 3 天及以内"},
            {"label": "待审核", "value": len(reviewing), "tone": "info" if reviewing else "",
             "href": f"/?{qs}&status=reviewing", "hint": "办理科室交上来的，等审核放行"},
            {"label": "暂搁置", "value": len(shelved), "tone": "warning" if shelved else "",
             "href": f"/?{qs}&status=shelved", "hint": "挂起的整改，挂久了就是烂尾"},
        ]

    if mine_total == 0 and not any(c["value"] for c in cards):
        return None

    return {
        "kind": kind,
        "scope_label": scope,
        "cards": cards,
        "mine": mine,
        "mine_total": mine_total,
        "mine_label": mine_label,
        "limit": limit,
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


# ---------------------------------------------------------------- 任务内容关联（2026-12-25）


def link_pair(a: int, b: int) -> tuple[int, int] | None:
    """把两个任务 id 规范成无向边 (小, 大)；自己关联自己 / 非法 id 返回 None。"""
    if not a or not b or a == b or a < 0 or b < 0:
        return None
    return (a, b) if a < b else (b, a)


def linked_tasks(db: Session, task: Task, user: Optional[dict], vdept: str = "") -> list[dict]:
    """与当前任务内容关联的任务列表（双向），逐条按可见性过滤，防私密泄露。"""
    rows = (
        db.query(TaskLink)
        .filter(or_(TaskLink.task_id == task.id, TaskLink.related_id == task.id))
        .order_by(TaskLink.id.desc())
        .all()
    )
    out: list[dict] = []
    cache: dict[int, Task] = {}
    for r in rows:
        oid = r.related_id if r.task_id == task.id else r.task_id
        if oid == task.id:
            continue
        other = cache.get(oid)
        if other is None:
            other = db.get(Task, oid)
            cache[oid] = other  # type: ignore[assignment]
        if not other or not can_view_task(user, other, vdept):
            continue
        out.append({
            "id": other.id,
            "code": other.code,
            "title": other.title,
            "status_label": other.status_label,
            "status_tone": other.status_tone,
            "note": r.note or "",
            "created_by": r.created_by or "",
            "created_at": r.created_at,
        })
    return out


def link_candidates(db: Session, task: Task, user: Optional[dict], vdept: str = "") -> list[dict]:
    """可添加为关联的候选任务：当前用户可见、排除自身与已关联的任务。"""
    taken = {r["id"] for r in linked_tasks(db, task, user, vdept)}
    taken.add(task.id)
    rows = db.query(Task).order_by(Task.id.desc()).all()
    return [
        {"id": t.id, "code": t.code, "title": t.title}
        for t in rows
        if t.id not in taken and can_view_task(user, t, vdept)
    ]


def add_attachments(db: Session, task: Task, names: list[str], required: bool = False) -> None:
    """追加佐证材料清单项（默认选交，兼容旧调用）。"""
    for name in names:
        name = (name or "").strip()
        if not name:
            continue
        db.add(TaskAttachment(task_id=task.id, name=name, status="pending", required=required))
    db.commit()


def add_deliverables(db: Session, task: Task, items: list[dict]) -> None:
    """按拆解时配置的交付物清单建材料项，带是否必交标记。

    items: [{"name": str, "required": bool}, ...]；空名跳过，最多 50 项防呆。
    不 commit —— 由调用方（拆解整批）统一提交，保证整批一致性。
    """
    for item in items[:50]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        db.add(
            TaskAttachment(
                task_id=task.id,
                name=name[:200],
                status="pending",
                required=bool(item.get("required")),
            )
        )


def missing_required(db: Session, task: Task) -> list[str]:
    """办结前检查：返回还没有上传佐证的必交交付物名称。

    判定口径与归档闸一致：以**真实附件**为准，手工「标记已交」不算
    （否则必交项可以点一下按钮就蒙混过关）。
    """
    ids = [a.id for a in (task.attachments or []) if a.required]
    if not ids:
        return []
    linked = {
        r[0]
        for r in db.query(TaskAttachment.id)
        .join(TaskAttachment.files)
        .filter(TaskAttachment.id.in_(ids))
        .distinct()
        .all()
    }
    return [a.name for a in task.attachments if a.required and a.id not in linked]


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
