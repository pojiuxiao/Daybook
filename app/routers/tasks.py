"""台账、任务详情与办理操作。"""

from __future__ import annotations

from datetime import date, datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import MAX_FILES_PER_BATCH, MAX_UPLOAD_MB
from app.auth import require_module
from app.database import get_db
from app.qparams import qint
from app.models import (
    CLOSED_STATUS,
    MODULE_CODES,
    MODULE_LABELS,
    STATUS_FLOW,
    STATUS_LABELS,
    Department,
    Staff,
    Task,
    TaskAttachment,
    TaskFile,
    TaskLink,
    TaskLog,
    TaskPhase,
    TaskType,
    TaskTypeStep,
)
from app.services import admin_service as adm
from app.services import approval
from app.services import archive, oplog
from app.services import task_service as svc
from app.services import validators as val
from app.services.perm_service import MODULE_HOME
from app.templating import templates

# 任务子路由全部要 tasks 模块授权（2026-12-06 全站授权）。
router = APIRouter(tags=["tasks"], dependencies=[Depends(require_module("tasks"))])
# 首页单独一个 router，**不挂模块守卫** —— 它是无权限用户唯一的落脚点，
# 挂上就会 `/?denied=tasks` → 303 回 `/` → 再拦 → 无限重定向。
# 首页内容是否降级成「可用模块」导航，在 ledger() 里判断。
home_router = APIRouter(tags=["home"])

YEARS_BACK = 5


def _real_uploads(files: list[UploadFile] | None) -> list[UploadFile]:
    """过滤掉浏览器提交的空 file 项（没选文件时也会占一个位）。"""
    out = []
    for f in files or []:
        if f is not None and (f.filename or "").strip():
            out.append(f)
    return out


def _as_date(value: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _dept_names(db: Session) -> list[str]:
    """可选科室。只取"启用"的 —— 停用科室不再出现在下拉框里，
    但历史任务里存的是科室名字符串，照样能正常显示。"""
    return [
        d.name
        for d in db.query(Department)
        .filter(Department.active.is_(True))
        .order_by(Department.sort, Department.id)
        .all()
    ]


def _staff_names(db: Session) -> list[str]:
    """可选人员。同上，停用（如人员调离）不再进下拉框。"""
    return [
        s.name
        for s in db.query(Staff)
        .filter(Staff.active.is_(True))
        .order_by(Staff.dept, Staff.id)
        .all()
    ]


def _archive_hint(task: Task) -> str:
    """办结不满 30 天时给归档按钮上方的提示文案；可归档时返回空串。"""
    cd = svc.archive_cooldown_days_left(task)
    if cd and cd > 0:
        return (
            f"办结未满 {svc.ARCHIVE_COOLDOWN_DAYS} 天，暂不能归档（还需 {cd} 天）。"
            "确需提前归档可勾选下方「强制归档」。"
        )
    return ""


@home_router.get("/")
def ledger(
    request: Request,
    db: Session = Depends(get_db),
    year: str = "",
    dept: str = "",
    status: str = "",
    kw: str = "",
    view: str = "main",
    type_id: str = "",
):
    """台账总览。打开时顺带把到期的周期任务补生成出来。"""
    # 全站授权（2026-12-06）：首页不 303（会自己跳自己死循环），
    # 没有 tasks 权限就渲染「可用模块」导航页，一个任务字段都不给看。
    mods = getattr(request.state, "modules", None) or set()
    if "tasks" not in mods:
        return templates.TemplateResponse(
            request,
            "no_module.html",
            {
                "mods": [
                    {"code": c, "label": MODULE_LABELS[c], "path": MODULE_HOME[c]}
                    for c in MODULE_CODES
                    if c in mods and c in MODULE_HOME
                ],
                "no_staff": bool(
                    (request.state.user or {}).get("role") == "user"
                    and not (request.state.user or {}).get("staff_name")
                ),
            },
        )

    created = svc.materialize_due_tasks(db)
    y = qint(year) or date.today().year
    tid = qint(type_id)

    # 科室可见性：普通用户(role=user)只能看责任科室或办理科室是自己的任务；
    # 管理员/权限用户看全部。受限时忽略手动科室筛选，强制按本科室过滤。
    user = request.state.user or {}
    vdept = svc.viewer_dept_for(user)
    is_restricted = bool(vdept)

    tasks = svc.query_tasks(
        db,
        year=y,
        dept=(dept if not is_restricted else ""),
        status=status,
        keyword=kw,
        view=view,
        type_id=tid,
        viewer_dept=vdept,
        viewer_user=user,
    )
    years = list(range(date.today().year, date.today().year - YEARS_BACK, -1))

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "tasks": tasks,
            "stats": svc.stats(db, y, viewer_dept=vdept),
            # 受限用户下拉只列本科室（选"全部科室"即看本科室相关任务），避免选了别的科室却看不到的困惑
            "depts": ([vdept] if is_restricted else _dept_names(db)),
            "types": adm.list_task_types(db, only_active=True),
            "years": years,
            "filters": {
                "year": y,
                "dept": (dept if not is_restricted else ""),
                "status": status,
                "kw": kw,
                "view": view,
                "type_id": tid or 0,
            },
            "is_restricted": is_restricted,
            "auto_created": len(created),
            # 首页关注区（2026-12-07）：按角色给"该我盯的"数字与清单。
            # 与当前筛选条件无关——它是"需要关注"，不是"筛选结果"，所以单独算一遍。
            "focus": svc.focus_block(db, user, y),
        },
    )


@router.get("/tasks/{tid}")
def task_detail(
    request: Request,
    tid: int,
    db: Session = Depends(get_db),
    err: str = "",
    msg: str = "",
    up_ok: int = 0,
    up_err: str = "",
    up_note: str = "",
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    detail = svc.task_detail(db, task)
    active_types = adm.list_task_types(db, only_active=True)

    # 供应商派单（2026-12-22）：挂在任务下展示，不改任务状态机与统计口径
    task_dispatches: list = []
    if "suppliers" in getattr(request.state, "modules", set()):
        from app.models import Dispatch, Supplier, SupplierStaff

        task_dispatches = (
            db.query(Dispatch).filter(Dispatch.task_id == task.id)
            .order_by(Dispatch.id.desc()).all()
        )
        sup_names = {s.id: s.name for s in db.query(Supplier).all()}
        staff_names = {p.id: p.name for p in db.query(SupplierStaff).all()}
        for d in task_dispatches:
            d.supplier_name = sup_names.get(d.supplier_id, "")
            d.staff_name = staff_names.get(d.staff_id, "")

    # 未验收的有效派单号（不依赖模块权限，保证页面提示与服务端闸口径一致）
    from app.models import Dispatch as _Dispatch

    pending_dispatches = [
        r[0] for r in db.query(_Dispatch.code)
        .filter(_Dispatch.task_id == task.id,
                _Dispatch.status.notin_(("done", "void")))
        .order_by(_Dispatch.id).all()
    ]

    # 审核模式与当前用户能否办结/审核（任务详情侧栏据此显示提示与按钮权限）
    user = request.state.user or {}
    # 科室可见性：普通用户直接按 id 访问不属于本科室相关的任务时，跳回列表；
    # 私密任务：仅创建人 + 指定用户可见（管理员全局可见）
    vdept = svc.viewer_dept_for(user)
    if not svc.can_view_task(user, task, vdept):
        return RedirectResponse("/", status_code=303)
    mode = approval.get_approval_mode(db)
    if task.status == "reviewing":
        can_finish, finish_reason = approval.can_approve(db, user, task)
        pend = approval.pending_signoff_depts(db, task) if mode == approval.STRICT else []
    else:
        # 进行中：自审模式可直接办结；严审模式须先提交审核
        if mode == approval.STRICT:
            can_finish, finish_reason = (
                False,
                "严审模式：须先「提交审核」，经相关科室督办人会签通过后才能办结",
            )
        else:
            can_finish, finish_reason = approval.can_approve(db, user, task)
        pend = []

    return templates.TemplateResponse(
        request,
        "task_detail.html",
        {
            **detail,
            "next_statuses": STATUS_FLOW.get(task.status, []),
            "approval_mode": mode,
            "approval_can_finish": can_finish,
            "approval_reason": finish_reason,
            "approval_pending": pend,
            # 催办：仅责任科室人员或管理/特权用户可对未办结任务发起；
            # 审核中（reviewing）不显示催办——任务已交审核方，催办无意义，退回重办后才可再催。
            # 暂搁置仍可催办：挂起的件正是最该问一句"到底卡在哪"的。
            "can_urge": svc.can_urge_task(user, task)
            and task.status not in CLOSED_STATUS
            and task.status != "reviewing",
            # 开始办理：仅办理科室人员或管理/特权用户可以点；责任科室只看到状态
            "can_start": svc.can_start_task(user, task),
            # 重新提交：仅责任科室(dept)或管理/特权用户可对「已退回」任务重新发起，
            # 任务回到「未开始」后办理科室方可再次办理/拒收（2026-11-09 大杨定）
            "can_resubmit": svc.can_resubmit_task(user, task),
            # 提交审核：仅办理科室人员或管理/特权用户可以点；责任科室是审核方，不该提交
            "can_submit": svc.can_submit_review(user, task),
            # 强制办结：仅管理员可用，缺必交佐证时留痕跳过
            "can_force": user.get("role") == "admin",
            "missing_required": svc.missing_required(db, task),
            "staffs": _staff_names(db),
            "depts": _dept_names(db),
            # 人员 → 科室 / 科室 → 人员 双向映射：选科室后人员栏只列该科室人员（需求3）
            "staff_dept": {
                s.name: (s.dept or "")
                for s in db.query(Staff).filter(Staff.active.is_(True)).all()
            },
            "dept_staffs": {
                d.name: [
                    s.name
                    for s in db.query(Staff)
                    .filter(Staff.active.is_(True), Staff.dept == d.name)
                    .order_by(Staff.name)
                    .all()
                ]
                for d in db.query(Department)
                .filter(Department.active.is_(True))
                .order_by(Department.sort)
                .all()
            },
            # 任务内容关联（双向，按当前用户可见性过滤，防私密泄露）
            "linked_tasks": svc.linked_tasks(db, task, user, vdept),
            "link_candidates": svc.link_candidates(db, task, user, vdept),
            # 供应商派单列表（仅 suppliers 模块有权限时查询）
            "task_dispatches": task_dispatches,
            # 未验收派单号：有则禁用提交审核/直接办结并说明原因
            "pending_dispatches": pending_dispatches,
            # 归档冷却提示：办结不满 30 天归档会被闸拦，提前在按钮上方说清楚
            "archive_hint": _archive_hint(task),
            "err": err,
            "msg": msg,
            "phases_locked": task.status == "archived",
            # 任务类型：一类任务 = 一套固定步骤，按类型一次把整套阶段铺好
            "task_types": active_types,
            # 「从类型步骤取值」用的扁平清单（下拉里按类型分组）
            "step_choices": [
                {"tid": t.id, "tname": t.name, "step": s}
                for t in active_types
                for s in t.steps
                if s.active
            ],
            "max_upload_mb": MAX_UPLOAD_MB,
            "max_files": MAX_FILES_PER_BATCH,
            "files_size": sum(f.size or 0 for f in task.files),
            "files_size_human": archive.human_size(sum(f.size or 0 for f in task.files)),
            "up_ok": up_ok,
            "up_err": up_err,
            "up_note": up_note,
        },
    )


@router.post("/tasks/{tid}/status")
def update_status(
    tid: int,
    request: Request,
    to: str = Form(...),
    operator: str = Form(""),
    note: str = Form(""),
    force: str = Form(""),
    return_reason: str = Form(""),
    return_step: str = Form(""),
    db: Session = Depends(get_db),
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    user = request.state.user or {}
    err = ""
    force_flag = (force or "").strip() not in ("", "0")

    # 必交交付物校验（2026-12-02）：办结/提交审核前必须传齐佐证。
    # 放在所有状态分支之前统一拦截；管理员可勾「强制」跳过（写办理记录留痕）。
    if to in ("done", "reviewing"):
        missing = svc.missing_required(db, task)
        if missing and not force_flag:
            names = "、".join(missing[:5]) + ("……" if len(missing) > 5 else "")
            return RedirectResponse(
                f"/tasks/{tid}?err=" + quote(
                    f"还有 {len(missing)} 项必交交付物未上传佐证（{names}）。补齐后再办结；"
                    "确需先办结，请勾选「强制」由管理员跳过。"
                ),
                status_code=303,
            )
        if missing and force_flag:
            note = (note or "") + ("；" if note else "") + (
                f"强制跳过 {len(missing)} 项必交交付物检查（{missing[0]}等）"
            )

    # 整改的两个出口（2026-12-07，HAND-03）：暂搁置 / 无需整改都必须写明理由。
    # 理由只进办理痕迹（TaskLog.content），不加新列——台账上只剩一个状态标签，
    # 谁也说不清当初为什么挂起、凭什么判定不用改，等于白加这两个出口。
    if to in ("shelved", "rect_denied"):
        reason = (note or "").strip()
        if not reason:
            return RedirectResponse(
                f"/tasks/{tid}?err="
                + quote(
                    "「暂搁置」必须写明挂起原因，「无需整改」必须写明判定依据。"
                    if to == "shelved"
                    else "判定「无需整改」必须写明依据，否则无从复核。"
                ),
                status_code=303,
            )

    try:
        if to == "done":
            if task.status == "reviewing":
                # 审核通过动作：走审核网关（含提交人自审排除、会签判定）
                res = approval.approve_task(db, task, user, comment=note)
                if not res["ok"]:
                    err = res["reason"]
            elif task.status == "doing":
                # 直接办结（从进行中）
                mode = approval.get_approval_mode(db)
                if mode == approval.STRICT:
                    err = "严审模式：须先「提交审核」，经相关科室督办人会签通过后才能办结"
                else:
                    allowed, reason = approval.can_approve(db, user, task)
                    if not allowed:
                        err = reason
                    else:
                        svc.change_status(
                            db,
                            task,
                            "done",
                            operator=operator or user.get("display_name", ""),
                            note=note,
                            bypass_flow=True,
                        )
            else:
                # 其他状态直接办结：走常规状态机校验（通常非法，会报错）
                svc.change_status(
                    db,
                    task,
                    "done",
                    operator=operator or user.get("display_name", ""),
                    note=note,
                    force=force_flag,
                )
        elif to == "reviewing":
            # 提交审核：仅进行中可提交，并记录提交人（供严审排除自审）
            if task.status != "doing":
                err = "只有「进行中」的任务才能提交审核"
            elif not svc.can_submit_review(user, task):
                # 责任科室/配合科室是审核方，不能自己提交审核（否则会变成提交人不能审自己的死锁）
                err = "只有办理科室才能提交审核，责任科室是审核方"
            else:
                approval.submit_for_review(db, task, user)
        elif to == "return":
            # 审核不通过：退回。必须写明原因，且可指定退回到某个办理阶段。
            if task.status != "reviewing":
                err = "只有「待审核」的任务才能退回"
            else:
                allowed, deny = approval.can_approve(db, user, task)
                if not allowed:
                    err = deny
                else:
                    reason = (return_reason or "").strip()
                    if not reason:
                        err = "退回必须写明原因"
                    else:
                        approval.reject_task(
                            db, task, user, reason, step=(return_step or "").strip()
                        )
        elif to == "resubmit":
            # 责任科室重新提交：被办理科室退回(rejected)后，由责任科室(dept)重新发起，
            # 任务回到「未开始」，办理科室可再次「开始办理」或「拒收」。
            if task.status != "rejected":
                err = "只有「已退回」的任务才能由责任科室重新提交"
            elif not svc.can_resubmit_task(user, task):
                err = "只有责任科室才能重新提交该任务"
            else:
                task.reject_reason = ""
                task.rejected_by = ""
                task.rejected_at = None
                svc.change_status(
                    db,
                    task,
                    "not_started",
                    operator=operator or user.get("display_name", ""),
                    note="责任科室重新提交",
                    action="resubmit",
                    bypass_flow=True,
                )
        else:
            if to == "doing" and task.status == "reviewing":
                # 审核态退回必须走「退回」按钮并写明原因，不允许裸 to=doing 绕过
                err = "退回必须写明原因，请使用「退回」按钮并填写原因"
            elif to == "doing" and task.status in ("not_started", "rejected"):
                # 开始办理：仅办理科室（或管理/特权用户）能发起，责任科室不能越俎代庖
                if not svc.can_start_task(user, task):
                    err = "只有办理科室人员才能开始办理该任务"
                else:
                    svc.change_status(
                        db,
                        task,
                        "doing",
                        operator=operator or user.get("display_name", ""),
                        note=note,
                        force=force_flag,
                    )
            else:
                svc.change_status(
                    db,
                    task,
                    to,
                    operator=operator or user.get("display_name", ""),
                    note=note,
                    force=force_flag,
                )
    except ValueError as exc:
        err = str(exc)

    if err:
        return RedirectResponse(f"/tasks/{tid}?err={quote(err)}", status_code=303)

    if task.status == "done":
        svc.archive_chain_if_closed(db, task, operator or user.get("display_name", ""))

    return RedirectResponse(f"/tasks/{tid}", status_code=303)


@router.post("/tasks/{tid}/reject")
def reject_task_route(
    tid: int,
    request: Request,
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    """办理科室拒收任务（必须填写理由）。

    仅「未开始」且当前用户为办理科室(handle_dept)/管理方可操作——拒收与「开始办理」
    并列，在办理之前决定接不接；一旦开始办理进入进行中便不再允许拒收。拒收后状态置为
    rejected，须由责任科室(dept)「重新提交」回到「未开始」后，办理科室方可再次办理/拒收。
    理由记入 reject_reason 与办理记录。
    """
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)
    user = request.state.user or {}
    reason = (reason or "").strip()
    err = ""
    if task.status != "not_started":
        err = "只有「未开始」的任务才能被办理科室拒收退回"
    elif not svc.can_start_task(user, task):
        err = "只有办理科室人员才能拒收该任务"
    elif not reason:
        err = "拒收必须写明原因"
    else:
        svc.change_status(
            db, task, "rejected",
            operator=user.get("display_name", ""), note=reason,
        )
        task.reject_reason = reason
        task.rejected_by = user.get("username", "")
        task.rejected_at = datetime.now()
        db.add(TaskLog(
            task_id=task.id, action="reject",
            content=reason, operator=user.get("display_name", ""),
        ))
        db.commit()
    if err:
        return RedirectResponse(f"/tasks/{tid}?err={quote(err)}", status_code=303)
    return RedirectResponse(f"/tasks/{tid}?msg={quote('已拒收退回：' + reason)}", status_code=303)


@router.post("/tasks/{tid}/urge")
def urge_task_route(
    tid: int,
    request: Request,
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    """任务催办：由责任科室人员发起。

    仅未办结任务可催办；非责任科室人员（且无管理权限）会被拦。
    """
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)
    user = request.state.user or {}
    # 科室可见性：普通用户无权访问的任务也无权催办
    vdept = svc.viewer_dept_for(user)
    if vdept and task.dept != vdept and task.handle_dept != vdept:
        return RedirectResponse("/", status_code=303)

    # 审核中不可催办：任务已交审核方，催办无意义；退回重办后方可再催（与详情页隐藏催办口径一致）
    if task.status == "reviewing":
        return RedirectResponse(
            f"/tasks/{tid}?err={quote('任务审核中暂不可催办，退回重办后方可再次催办')}",
            status_code=303,
        )

    if not svc.can_urge_task(user, task):
        return RedirectResponse(
            f"/tasks/{tid}?err={quote('只有责任科室人员或管理/特权用户才能发起催办')}",
            status_code=303,
        )

    res = svc.urge_task(db, task, operator=user.get("display_name") or user.get("username", ""), note=note)
    if not res["ok"]:
        return RedirectResponse(f"/tasks/{tid}?err={quote(res['reason'])}", status_code=303)
    return RedirectResponse(
        f"/tasks/{tid}?msg={quote('已催办（第 ' + str(res['count']) + ' 次）')}", status_code=303
    )


@router.post("/tasks/{tid}/progress")
def update_progress(
    tid: int,
    request: Request,
    progress: int = Form(...),
    operator: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    task.progress = max(0, min(100, progress))
    if task.status == "not_started" and task.progress > 0:
        # 开始办理：仅办理科室（或管理/特权用户）能把未开始任务推入进行中；
        # 责任科室只记录进度，不能借"改进度"绕过开始办理权限
        user = request.state.user or {}
        if svc.can_start_task(user, task):
            task.status = "doing"
    db.add(
        TaskLog(
            task_id=task.id,
            action="progress",
            content=note or f"进度更新为 {task.progress}%",
            operator=operator,
        )
    )
    db.commit()
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


@router.post("/tasks/{tid}/phase/{pid}")
async def update_phase(
    tid: int,
    pid: int,
    request: Request,
    status: str = Form(...),
    db: Session = Depends(get_db),
):
    """更新阶段状态。标记完成时可顺带填写**办理结果**（打印详情单会展示）。"""
    phase = db.get(TaskPhase, pid)
    task = db.get(Task, tid)
    if not phase or not task:
        return RedirectResponse("/", status_code=303)
    if status not in ("not_started", "doing", "done"):
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("未知的状态值。"), status_code=303
        )

    form = await request.form()
    result = (form.get("result") or "").strip()
    operator = (form.get("operator") or "").strip()

    phase.status = status
    if status == "done":
        # 结果只属于完成态：完成时按表单落库（**选填**，不填默认记「已完成」），
        # 转回未完成一律清空，避免打印单上"未开始"的阶段还挂着上一次的旧结果
        phase.result = result or "已完成"
        phase.finish_date = date.today()
        phase.task.progress = 0  # 占位，下面统一回写
    else:
        phase.result = ""
        if status == "not_started":
            phase.finish_date = None

    note = f"阶段「{phase.name}」更新为 {STATUS_LABELS.get(status, status)}"
    if status == "done":
        note += f"，办理结果：{phase.result}"
    db.add(
        TaskLog(task_id=task.id, action="phase", content=note, operator=operator)
    )
    db.commit()
    svc.sync_task_progress_from_phases(db, task)
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


# ---------------------------------------------------------------- 阶段管理（新增 / 编辑 / 删除 / 排序）


def _load_phase(db: Session, tid: int, pid: int):
    """取任务与阶段并做归属校验。返回 (task, phase, 错误跳转或 None)。"""
    task = db.get(Task, tid)
    if not task:
        return None, None, RedirectResponse("/", status_code=303)
    phase = db.get(TaskPhase, pid)
    if not phase or phase.task_id != task.id:
        return task, None, RedirectResponse(
            f"/tasks/{tid}?err=" + quote("找不到该阶段，可能已被删除。"), status_code=303
        )
    return task, phase, None


def _next_phase_seq(task: Task) -> int:
    return max((p.seq or 0 for p in task.phases), default=0) + 1


@router.post("/tasks/{tid}/phases/add")
async def add_phase(tid: int, request: Request, db: Session = Depends(get_db)):
    """给任务追加一个办理阶段（排在最后）。"""
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("任务已归档闭环，阶段不能再调整。"), status_code=303
        )

    form = await request.form()
    name = (form.get("name") or "").strip()
    if not name:
        return RedirectResponse(f"/tasks/{tid}?err=" + quote("阶段名称不能为空。"), status_code=303)

    due = _as_date(form.get("due") or "")
    dept = (form.get("dept") or "").strip()
    owner = (form.get("owner") or "").strip()
    err = val.check_task_fields(db, owner=owner, dept=dept)
    if err:
        return RedirectResponse(f"/tasks/{tid}?err=" + quote(err), status_code=303)

    db.add(
        TaskPhase(
            task_id=task.id,
            seq=_next_phase_seq(task),
            name=name,
            dept=dept,
            owner=owner,
            due_date=due,
            deliverable=(form.get("deliverable") or "").strip(),
            status="not_started",
        )
    )
    db.add(
        TaskLog(
            task_id=task.id,
            action="phase",
            content=f"新增阶段「{name}」" + (f"，时限 {due.isoformat()}" if due else ""),
            operator=(form.get("operator") or "").strip(),
        )
    )
    db.commit()
    svc.sync_task_progress_from_phases(db, task)
    return RedirectResponse(f"/tasks/{tid}?msg=" + quote(f"已新增阶段「{name}」"), status_code=303)


# (模型属性名, 展示名)——与 TaskPhase 模型字段一致，setattr 才落得到实处
_PHASE_FIELDS = [
    ("name", "名称"),
    ("dept", "承办科室"),
    ("owner", "责任人"),
    ("due_date", "时限"),
    ("deliverable", "交付物"),
    ("result", "办理结果"),
]


@router.post("/tasks/{tid}/phases/{pid}/update")
async def edit_phase(tid: int, pid: int, request: Request, db: Session = Depends(get_db)):
    """修改阶段名称 / 责任人 / 时限 / 交付物，改动留痕。"""
    task, phase, err = _load_phase(db, tid, pid)
    if err:
        return err
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("任务已归档闭环，阶段不能再调整。"), status_code=303
        )

    form = await request.form()
    name = (form.get("name") or "").strip()
    if not name:
        return RedirectResponse(f"/tasks/{tid}?err=" + quote("阶段名称不能为空。"), status_code=303)

    new = {
        "name": name,
        "dept": (form.get("dept") or "").strip(),
        "owner": (form.get("owner") or "").strip(),
        "due_date": _as_date(form.get("due") or ""),
        "deliverable": (form.get("deliverable") or "").strip(),
        "result": (form.get("result") or "").strip(),
    }
    old = {key: getattr(phase, key) for key, _ in _PHASE_FIELDS}

    err = val.check_task_fields(db, owner=new["owner"], dept=new["dept"])
    if not err and new["due_date"] != old["due_date"]:
        err = val.check_date_range(
            new["due_date"], issue=task.issue_date, issue_label="任务下达日期"
        )
    if err:
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote(err + "未保存修改。"), status_code=303
        )

    changed = [label for key, label in _PHASE_FIELDS if new[key] != old[key]]
    for key, _ in _PHASE_FIELDS:
        setattr(phase, key, new[key])

    if changed:
        db.add(
            TaskLog(
                task_id=task.id,
                action="phase",
                content=f"修改阶段「{phase.name}」：" + "、".join(changed),
                operator=(form.get("operator") or "").strip(),
            )
        )
    db.commit()
    svc.sync_task_progress_from_phases(db, task)

    if changed:
        return RedirectResponse(
            f"/tasks/{tid}?msg=" + quote(f"阶段「{phase.name}」已修改（{'、'.join(changed)}），已留痕"),
            status_code=303,
        )
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


@router.post("/tasks/{tid}/phases/{pid}/delete")
def remove_phase(tid: int, pid: int, db: Session = Depends(get_db)):
    """删除一个办理阶段，进度按剩余阶段重算。"""
    task, phase, err = _load_phase(db, tid, pid)
    if err:
        return err
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("任务已归档闭环，阶段不能再调整。"), status_code=303
        )

    name = phase.name
    db.delete(phase)
    db.add(
        TaskLog(
            task_id=task.id,
            action="phase",
            content=f"删除阶段「{name}」",
            operator="",
        )
    )
    db.commit()
    svc.sync_task_progress_from_phases(db, task)
    return RedirectResponse(f"/tasks/{tid}?msg=" + quote(f"已删除阶段「{name}」，进度已重算"), status_code=303)


@router.post("/tasks/{tid}/phases/{pid}/move")
def move_phase(tid: int, pid: int, dir: str = Form(...), db: Session = Depends(get_db)):
    """阶段上移 / 下移。交换后整体重排 seq，顺带修复历史数据里的重复序号。"""
    task, phase, err = _load_phase(db, tid, pid)
    if err:
        return err
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("任务已归档闭环，阶段不能再调整。"), status_code=303
        )

    phases = sorted(task.phases, key=lambda p: (p.seq or 0, p.id))
    idx = next((i for i, p in enumerate(phases) if p.id == phase.id), None)
    if idx is None:
        return RedirectResponse(f"/tasks/{tid}", status_code=303)

    j = idx - 1 if dir == "up" else idx + 1
    if 0 <= j < len(phases):
        # 交换列表位置再整体重排——只换 seq 会被下面的重编号覆盖回去
        phases[idx], phases[j] = phases[j], phases[idx]
        for i, p in enumerate(phases, start=1):
            p.seq = i
        db.add(
            TaskLog(
                task_id=task.id,
                action="phase",
                content=f"调整阶段顺序：「{phase.name}」{'上移' if dir == 'up' else '下移'}",
                operator="",
            )
        )
        db.commit()
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


@router.post("/tasks/{tid}/phases/apply-type")
async def apply_type_to_task(tid: int, request: Request, db: Session = Depends(get_db)):
    """按任务类型一次铺好整套固定阶段。

    重名的阶段跳过（重复点一次不会多出一堆）；各步时限按类型里"预计天数"相对
    倒排，末步对齐任务完成时限。提交上来的类型 id 只认启用中的，不做信任。
    附带把任务本身的类型记录下来（便于台账按类型筛）。
    """
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("任务已归档闭环，阶段不能再调整。"), status_code=303
        )

    form = await request.form()
    raw = (form.get("type_id") or "").strip()
    if not raw.isdigit():
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("没有选择任务类型。"), status_code=303
        )

    ttype = next(
        (t for t in adm.list_task_types(db, only_active=True) if t.id == int(raw)), None
    )
    if not ttype:
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote("所选任务类型已不可用（可能被停用了）。"), status_code=303
        )

    operator = (form.get("operator") or "").strip()
    task.type_id = ttype.id  # 记下来，台账可按类型筛
    result = svc.apply_type_phases(db, task, ttype, operator=operator)
    added, skipped = result["added"], result["skipped"]

    if not added:
        return RedirectResponse(
            f"/tasks/{tid}?msg="
            + quote(f"该类型的阶段都已存在，无需重复铺（{'、'.join(skipped)}）。"),
            status_code=303,
        )
    tip = f"已按「{ttype.name}」铺开 {len(added)} 个阶段：{'、'.join(added)}"
    if skipped:
        tip += f"；{len(skipped)} 个已存在，已跳过"
    return RedirectResponse(f"/tasks/{tid}?msg=" + quote(tip), status_code=303)


@router.post("/tasks/{tid}/derive")
def derive_rectify(
    tid: int,
    title: str = Form(...),
    dept: str = Form(""),
    owner: str = Form(""),
    due: str = Form(""),
    content: str = Form(""),
    deliverable: str = Form(""),
    operator: str = Form(""),
    db: Session = Depends(get_db),
):
    parent = db.get(Task, tid)
    if not parent:
        return RedirectResponse("/", status_code=303)

    err = val.check_task_fields(db, owner=owner, dept=dept)
    if err:
        return RedirectResponse(
            f"/tasks/{tid}?err=" + quote(err + "整改任务未创建。"), status_code=303
        )

    due_date = None
    if due.strip():
        try:
            due_date = date.fromisoformat(due.strip())
        except ValueError:
            due_date = None

    try:
        child = svc.derive_rectify_task(
            db,
            parent,
            title=title.strip(),
            dept=dept,
            owner=owner,
            due_date=due_date,
            content=content,
            deliverable=deliverable,
            operator=operator,
        )
    except ValueError as exc:
        return RedirectResponse(f"/tasks/{tid}?err={quote(str(exc))}", status_code=303)

    return RedirectResponse(f"/tasks/{child.id}", status_code=303)


@router.post("/tasks/{tid}/attachment")
def add_attachment(
    tid: int,
    names: str = Form(""),
    required: str = Form(""),
    db: Session = Depends(get_db),
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    # names 字段缺失（如翻译插件重写 DOM 后丢字段）时不能再抛 422 裸 JSON
    items = [s for s in (names or "").splitlines() if s.strip()]
    if not items:
        return RedirectResponse(f"/tasks/{tid}?err=请先填写材料名称，每行一项", status_code=303)

    svc.add_attachments(db, task, items, required=required.strip() not in ("", "0"))
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


@router.post("/tasks/{tid}/attachment/{aid}/required")
def set_attachment_required(tid: int, aid: int, db: Session = Depends(get_db)):
    """切换材料项的「必交 / 选交」。归档任务只读。"""
    task = db.get(Task, tid)
    att = db.get(TaskAttachment, aid)
    if not task or not att or att.task_id != tid:
        return RedirectResponse(f"/tasks/{tid}", status_code=303)
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("任务已归档，不能再修改是否必交。"), status_code=303
        )
    att.required = not att.required
    db.commit()
    return RedirectResponse(
        f"/tasks/{tid}?up_note=" + quote(f"「{att.name}」已设为" + ("必交" if att.required else "选交")),
        status_code=303,
    )


@router.post("/tasks/{tid}/attachment/{aid}/toggle")
def toggle_attachment(tid: int, aid: int, db: Session = Depends(get_db)):
    att = db.get(TaskAttachment, aid)
    if att:
        if att.files:
            # 已上传真实附件时以附件为准，避免手工状态与文件对不上
            svc.sync_attachment_status(db, att)
            return RedirectResponse(
                f"/tasks/{tid}?up_note="
                + quote(f"「{att.name}」已有附件，提交状态按附件自动判定"),
                status_code=303,
            )

        if att.status == "pending":
            att.status = "uploaded"
            from datetime import datetime

            att.uploaded_at = datetime.now()
        else:
            att.status = "pending"
            att.uploaded_at = None
        db.commit()
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


@router.post("/tasks/{tid}/attachment/{aid}/edit")
def edit_attachment(
    tid: int,
    aid: int,
    name: str = Form(""),
    db: Session = Depends(get_db),
):
    """改佐证材料项名称（2026-12-02 大杨要求）。"""
    task = db.get(Task, tid)
    att = db.get(TaskAttachment, aid)
    if not task or not att or att.task_id != tid:
        return RedirectResponse(f"/tasks/{tid}", status_code=303)
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("任务已归档，不能再修改佐证材料。"), status_code=303
        )

    new_name = (name or "").strip()
    if not new_name:
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("材料名称不能为空。"), status_code=303
        )
    if len(new_name) > 200:
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("材料名称不能超过 200 字。"), status_code=303
        )

    old_name = att.name
    att.name = new_name
    db.commit()
    return RedirectResponse(
        f"/tasks/{tid}?up_note=" + quote(f"材料项「{old_name}」已改名为「{new_name}」"),
        status_code=303,
    )


@router.post("/tasks/{tid}/attachment/{aid}/delete")
def delete_attachment(tid: int, aid: int, db: Session = Depends(get_db)):
    """删除佐证材料项；已上传附件改为「其他佐证」保留，绝不顺手删文件。"""
    task = db.get(Task, tid)
    att = db.get(TaskAttachment, aid)
    if not task or not att or att.task_id != tid:
        return RedirectResponse(f"/tasks/{tid}", status_code=303)
    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("任务已归档，不能再删除佐证材料。"), status_code=303
        )

    name = att.name
    file_count = len(att.files)
    if file_count:
        # 先把附件摘下来变成通用佐证，再删材料项。
        # 不能直接 db.delete(att)：关系上有 delete-orphan，会把真实文件的库记录也带走。
        db.execute(
            update(TaskFile)
            .where(TaskFile.attachment_id == aid)
            .values(attachment_id=None)
        )
        db.flush()
        db.expire(att, ["files"])
    db.delete(att)
    db.commit()
    db.refresh(task)
    archive.write_task_index(db, task)

    note = f"已删除材料项「{name}」"
    if file_count:
        note += f"，{file_count} 个附件保留为「其他佐证」"
    return RedirectResponse(f"/tasks/{tid}?up_note=" + quote(note), status_code=303)


# ---------------------------------------------------------------- 佐证附件（真实文件）


async def _ingest_task_files(
    db: Session,
    task: Task,
    files: list[UploadFile],
    attachment_id: int | None,
    uploader: str = "",
    note: str = "",
) -> tuple[int, list[str], list[str]]:
    """把一批上传文件存进任务佐证目录。返回 (成功数, 错误, 提示)。"""
    ok, errors, notices = 0, [], []

    for f in files[:MAX_FILES_PER_BATCH]:
        try:
            rec = await archive.save_task_upload(
                db, task, f, attachment_id=attachment_id, uploader=uploader, note=note
            )
            db.flush()

            dup = archive.task_duplicate_of(
                db, task.id, rec.checksum, attachment_id=attachment_id, exclude_id=rec.id
            )
            if dup is not None:
                name = rec.name
                archive.delete_stored(rec)
                db.delete(rec)
                db.flush()
                notices.append(f"「{name}」与已存在的「{dup.name}」内容完全相同，已跳过重复上传")
                continue

            ok += 1
        except archive.ArchiveError as exc:
            errors.append(str(exc))
        except Exception as exc:  # 落盘异常也要回显，不能静默丢文件
            errors.append(f"「{f.filename}」上传失败：{exc}")

    if len(files) > MAX_FILES_PER_BATCH:
        notices.append(f"一次最多上传 {MAX_FILES_PER_BATCH} 个文件，超出的已忽略")

    db.commit()
    db.refresh(task)
    svc.sync_task_attachments(db, task)
    archive.write_task_index(db, task)
    return ok, errors, notices


def _task_files_redirect(tid: int, ok: int, errors: list[str], notices: list[str]) -> RedirectResponse:
    bits = []
    if ok:
        bits.append(f"up_ok={ok}")
    if errors:
        bits.append("up_err=" + quote("；".join(errors)))
    if notices:
        bits.append("up_note=" + quote("；".join(notices)))
    params = ("?" + "&".join(bits)) if bits else ""
    return RedirectResponse(f"/tasks/{tid}{params}", status_code=303)


@router.post("/tasks/{tid}/files")
async def task_upload_files(
    tid: int,
    files: list[UploadFile] = File(default=[]),
    attachment_id: int = Form(0),
    uploader: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("任务已归档，不再接收佐证附件。"), status_code=303
        )

    att = None
    if attachment_id:
        att = db.get(TaskAttachment, attachment_id)
        if not att or att.task_id != task.id:
            return RedirectResponse(
                f"/tasks/{tid}?up_err=" + quote("材料项不存在或不属于本条任务。"), status_code=303
            )

    pending = _real_uploads(files)
    if not pending:
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("没有选择文件，或所选文件为空。"), status_code=303
        )

    ok, errors, notices = await _ingest_task_files(
        db, task, pending, att.id if att else None, uploader=uploader, note=note
    )
    return _task_files_redirect(tid, ok, errors, notices)


@router.get("/tasks/{tid}/files/{fid}")
def task_file_get(tid: int, fid: int, mode: str = "download", db: Session = Depends(get_db)):
    """读取佐证附件。mode=inline 浏览器内预览（仅 pdf/图片/文本），其余强制下载。"""
    rec = db.get(TaskFile, fid)
    if not rec or rec.task_id != tid:
        return RedirectResponse(f"/tasks/{tid}", status_code=303)

    path = archive.abs_path(rec)
    if not path.exists():
        return RedirectResponse(
            f"/tasks/{tid}?up_err="
            + quote(f"文件「{rec.name}」在磁盘上找不到，可能已被移动或删除。"),
            status_code=303,
        )

    inline = mode == "inline" and rec.is_previewable
    return FileResponse(
        path,
        media_type=rec.content_type or archive.guess_mime(rec.name),
        filename=rec.name,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.post("/tasks/{tid}/files/{fid}/delete")
def task_file_delete(tid: int, fid: int, db: Session = Depends(get_db)):
    rec = db.get(TaskFile, fid)
    task = db.get(Task, tid)
    if not rec or not task or rec.task_id != tid:
        return RedirectResponse(f"/tasks/{tid}", status_code=303)

    if task.status == "archived":
        return RedirectResponse(
            f"/tasks/{tid}?up_err=" + quote("任务已归档，不能再删除佐证附件。"), status_code=303
        )

    name = rec.name
    archive.delete_stored(rec)
    db.delete(rec)
    db.commit()
    db.refresh(task)
    svc.sync_task_attachments(db, task)
    archive.write_task_index(db, task)
    return RedirectResponse(
        f"/tasks/{tid}?up_note=" + quote(f"已删除佐证附件「{name}」"), status_code=303
    )


@router.get("/tasks/{tid}/files.zip")
def task_files_zip(tid: int, db: Session = Depends(get_db)):
    """整条任务的佐证附件打包下载 —— 迎检、归档时一键盘走。"""
    task = db.get(Task, tid)
    if not task or not task.files:
        return RedirectResponse(f"/tasks/{tid}", status_code=303)

    buf, filename = archive.zip_task_files(task)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"
        },
    )


@router.post("/tasks/{tid}/log")
def add_log(
    tid: int,
    content: str = Form(...),
    operator: str = Form(""),
    db: Session = Depends(get_db),
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    if content.strip():
        db.add(TaskLog(task_id=task.id, action="remark", content=content.strip(), operator=operator))
        db.commit()
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


def _link_back(tid: int, **kw) -> RedirectResponse:
    bits = [f"{k}={quote(str(v))}" for k, v in kw.items() if v not in (None, "")]
    return RedirectResponse(f"/tasks/{tid}" + ("?" + "&".join(bits) if bits else ""), status_code=303)


@router.post("/tasks/{tid}/links")
def add_task_link(
    tid: int,
    request: Request,
    related_id: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    """添加任务内容关联：无向边，添加后两个任务详情页都能看到对方并一键跳转。"""
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)
    user = request.state.user or {}
    vdept = svc.viewer_dept_for(user)
    if not svc.can_view_task(user, task, vdept):
        return RedirectResponse("/", status_code=303)
    who = user.get("display_name") or user.get("username") or ""

    try:
        oid = int((related_id or "").strip())
    except ValueError:
        return _link_back(tid, err="请选择要关联的任务。")
    other = db.get(Task, oid)
    if not other or not svc.can_view_task(user, other, vdept):
        return _link_back(tid, err="关联任务不存在或无权查看。")
    pair = svc.link_pair(task.id, oid)
    if not pair:
        return _link_back(tid, err="不能把任务与自己关联。")
    if db.query(TaskLink).filter(
        TaskLink.task_id == pair[0], TaskLink.related_id == pair[1]
    ).first():
        return _link_back(tid, err=f"已与 {other.code} 建立关联，无需重复添加。")

    memo = (note or "").strip()[:200]
    db.add(TaskLink(
        task_id=pair[0], related_id=pair[1], note=memo, created_by=who,
    ))
    oplog.log(db, entity="task", entity_id=task.id, entity_label=task.code,
              action="link", summary=f"关联任务 {other.code}",
              detail=memo, operator=who)
    db.commit()
    return _link_back(tid, msg=f"已关联任务 {other.code}，两个任务详情页均可快速互跳。")


@router.post("/tasks/{tid}/links/{other_id}/delete")
def delete_task_link(
    tid: int,
    other_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """取消任务内容关联：删掉无向边后两端同步消失。"""
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)
    user = request.state.user or {}
    vdept = svc.viewer_dept_for(user)
    if not svc.can_view_task(user, task, vdept):
        return RedirectResponse("/", status_code=303)
    who = user.get("display_name") or user.get("username") or ""

    pair = svc.link_pair(tid, other_id)
    row = None
    if pair:
        row = db.query(TaskLink).filter(
            TaskLink.task_id == pair[0], TaskLink.related_id == pair[1]
        ).first()
    if not row:
        return _link_back(tid, err="该关联不存在。")

    other = db.get(Task, other_id)
    db.delete(row)
    oplog.log(db, entity="task", entity_id=task.id, entity_label=task.code,
              action="unlink", summary=f"取消关联任务 {other.code if other else other_id}",
              operator=who)
    db.commit()
    return _link_back(tid, msg="已取消任务关联。")
