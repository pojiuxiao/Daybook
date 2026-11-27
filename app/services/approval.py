"""审核流程核心逻辑：按后台配置的审核模式（自审 / 严审）决定谁能办结、是否需会签。

两种模式（后台「系统运维 → 审核模式」可切换，默认 self）：

- self（科室自审）：本科室人员即可办结（含提交人自己）；别的科室做的记录可跳过审核
  直接办结 / 归档，不进待审核状态。
- strict（多科室严审）：需相关科室督办人（负责人）签批，提交人不能审自己；多科室任务
  由各配合科室督办人逐科室会签，全部签批通过才算正式办结。

所有判定集中在 can_approve / approve_task，改规则只动这里，不散落到路由与模板。
"""
from __future__ import annotations

from datetime import datetime

from app.models import Setting, Task, TaskApproval

SELF = "self"
STRICT = "strict"
VALID_MODES = (SELF, STRICT)


def get_approval_mode(db) -> str:
    row = db.query(Setting).filter_by(key="approval_mode").first()
    v = row.value if row else SELF
    return v if v in VALID_MODES else SELF


def split_depts(s: str) -> list[str]:
    out: list[str] = []
    for p in (s or "").split(","):
        p = p.strip()
        if p and p not in out:
            out.append(p)
    return out


def involved_depts(task: Task) -> list[str]:
    """任务涉及的相关科室：责任科室 + 各配合科室（去重保序）。"""
    return split_depts(task.dept) + split_depts(task.co_depts)


def signed_depts(db, task: Task) -> set[str]:
    rows = db.query(TaskApproval).filter_by(task_id=task.id, decision="approved").all()
    return {r.dept for r in rows}


def pending_signoff_depts(db, task: Task) -> list[str]:
    """严审模式下，尚未签批的相关科室。"""
    return [d for d in involved_depts(task) if d not in signed_depts(db, task)]


def can_approve(db, user: dict, task: Task):
    """返回 (allowed, reason)。

    user 为 request.state.user 的 dict（含 id / role / dept / staff_role）。
    """
    mode = get_approval_mode(db)
    if mode == SELF:
        # 自审模式：不设置跨科室闸门。
        # 本科室记录由本科室人员自审通过（含提交人自己）；别的科室记录
        # （"只是做记录不要真的走审核"）跳过审核直接办结。登录用户即可办结。
        return True, ""

    # strict 严审
    if user.get("role") == "admin":
        return True, ""
    # 提交人不能审自己：优先于督办人资格判断，给明确原因（管理员已在上面放行）。
    if task.submitted_by and task.submitted_by == user.get("id"):
        return False, "提交人不能审核自己提交的任务"
    if user.get("staff_role") != "supervisor":
        return False, "严审模式：仅相关科室督办人（负责人）可审核"
    if user.get("dept") not in involved_depts(task):
        return False, "你不是该任务相关科室的督办人"
    return True, ""


def _upsert_approval(db, task: Task, dept: str, user: dict, comment: str) -> None:
    existing = db.query(TaskApproval).filter_by(task_id=task.id, dept=dept).first()
    name = user.get("display_name") or user.get("username", "")
    if existing:
        existing.decision = "approved"
        existing.approver_id = user.get("id")
        existing.approver_name = name
        existing.comment = comment
        existing.created_at = datetime.now()
    else:
        db.add(
            TaskApproval(
                task_id=task.id,
                dept=dept,
                approver_id=user.get("id"),
                approver_name=name,
                decision="approved",
                comment=comment,
            )
        )


def submit_for_review(db, task: Task, user: dict) -> None:
    """进入待审核，并记录提交人（供严审排除自审）。"""
    from app.services import task_service as svc

    task.submitted_by = user.get("id")
    svc.change_status(
        db, task, "reviewing", operator=user.get("display_name") or user.get("username", "")
    )


def approve_task(db, task: Task, user: dict, comment: str = "") -> dict:
    """审核通过。

    返回 {ok, done, reason, pending}：
    - ok=False：无资格，reason 说明原因（调用方据此报错，不改状态）。
    - ok=True, done=True：已办结。
    - ok=True, done=False：已签批但仍有其他科室待会签，任务停留在待审核。
    """
    allowed, reason = can_approve(db, user, task)
    if not allowed:
        return {"ok": False, "done": False, "reason": reason}

    from app.services import task_service as svc

    mode = get_approval_mode(db)
    name = user.get("display_name") or user.get("username", "")

    if mode == STRICT and involved_depts(task):
        if user.get("role") == "admin":
            # 管理员兜底：代所有相关科室一次性签批
            for d in involved_depts(task):
                _upsert_approval(db, task, d, user, comment)
        else:
            _upsert_approval(db, task, user.get("dept", ""), user, comment)
        db.commit()
        pending = pending_signoff_depts(db, task)
        if pending:
            return {
                "ok": True,
                "done": False,
                "reason": "已签批，待其他科室会签：" + "、".join(pending),
                "pending": pending,
            }
        svc.change_status(db, task, "done", operator=name, note=comment)
        return {"ok": True, "done": True, "reason": "所有相关科室已会签，任务办结", "pending": []}

    # 自审 / 管理员 / 无协办的单科室任务：直接办结
    svc.change_status(db, task, "done", operator=name, note=comment)
    return {"ok": True, "done": True, "reason": "已办结", "pending": []}


def reject_task(db, task: Task, user: dict, reason: str, step: str = "") -> dict:
    """审核不通过：退回。

    要求写明原因（reason 非空，调用方已校验）。可指定退回到某个办理阶段
    （step=阶段 id）：该阶段及其之后的阶段全部回到「待办」，前面的阶段保留；
    step 为空则所有阶段回到「待办」（退回办理中、从头重办）。

    退回会清空本次的会签记录（task_approvals），退回后重新提交需重新会签。
    状态回到「办理中」，change_status 自动记一条 action="return" 的办理记录，
    note 带上原因与退回到的步骤，台账可追溯。

    返回 {ok, reason}。
    """
    name = user.get("display_name") or user.get("username", "")

    from app.services import task_service as svc

    # 解析目标阶段（按 id）；非法/空 → 全部回到待办
    target_id = None
    if step:
        try:
            target_id = int(step)
        except (TypeError, ValueError):
            target_id = None

    phases = sorted(task.phases, key=lambda p: (p.seq or 0, p.id))
    target = next((p for p in phases if p.id == target_id), None) if target_id else None

    if target:
        reset_from = target.seq if target.seq is not None else target.id
        for p in phases:
            pseq = p.seq if p.seq is not None else p.id
            if pseq >= reset_from:
                p.status = "not_started"
                p.finish_date = None
                p.result = ""
        step_label = f"；退回至阶段「{target.name}」"
    else:
        for p in phases:
            p.status = "not_started"
            p.finish_date = None
            p.result = ""
        step_label = "；退回办理中（从头重办）"

    # 清空本次审核的会签留痕，退回后重新提交需重新会签
    db.query(TaskApproval).filter_by(task_id=task.id).delete()
    # 退回即撤销上一次提交：清空提交人，避免"责任科室退回后被记成曾提交"或
    # 提交人身份残留导致后续审核自审拦截误判（见 RW-2026-0003）
    task.submitted_by = None

    note = f"退回原因：{reason}{step_label}"
    svc.change_status(db, task, "doing", operator=name, note=note)
    db.commit()
    return {"ok": True, "reason": note}
