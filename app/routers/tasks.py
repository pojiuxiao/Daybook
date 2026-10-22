"""台账、任务详情与办理操作。"""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.config import MAX_FILES_PER_BATCH, MAX_UPLOAD_MB
from app.database import get_db
from app.qparams import qint
from app.models import (
    STATUS_FLOW,
    STATUS_LABELS,
    Department,
    Staff,
    Task,
    TaskAttachment,
    TaskFile,
    TaskLog,
    TaskPhase,
    TaskType,
    TaskTypeStep,
)
from app.services import admin_service as adm
from app.services import archive
from app.services import task_service as svc
from app.templating import templates

router = APIRouter(tags=["tasks"])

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


@router.get("/")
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
    created = svc.materialize_due_tasks(db)
    y = qint(year) or date.today().year
    tid = qint(type_id)

    tasks = svc.query_tasks(
        db, year=y, dept=dept, status=status, keyword=kw, view=view, type_id=tid
    )
    years = list(range(date.today().year, date.today().year - YEARS_BACK, -1))

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "tasks": tasks,
            "stats": svc.stats(db, y),
            "depts": _dept_names(db),
            "types": adm.list_task_types(db, only_active=True),
            "years": years,
            "filters": {
                "year": y,
                "dept": dept,
                "status": status,
                "kw": kw,
                "view": view,
                "type_id": tid or 0,
            },
            "auto_created": len(created),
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
    return templates.TemplateResponse(
        request,
        "task_detail.html",
        {
            **detail,
            "next_statuses": STATUS_FLOW.get(task.status, []),
            "staffs": _staff_names(db),
            "depts": _dept_names(db),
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
    to: str = Form(...),
    operator: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    try:
        svc.change_status(db, task, to, operator=operator, note=note)
    except ValueError as exc:
        return RedirectResponse(f"/tasks/{tid}?err={quote(str(exc))}", status_code=303)

    if to == "done":
        svc.archive_chain_if_closed(db, task, operator)

    return RedirectResponse(f"/tasks/{tid}", status_code=303)


@router.post("/tasks/{tid}/progress")
def update_progress(
    tid: int,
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
    db.add(
        TaskPhase(
            task_id=task.id,
            seq=_next_phase_seq(task),
            name=name,
            dept=(form.get("dept") or "").strip(),
            owner=(form.get("owner") or "").strip(),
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
    db: Session = Depends(get_db),
):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    # names 字段缺失（如翻译插件重写 DOM 后丢字段）时不能再抛 422 裸 JSON
    items = [s for s in (names or "").splitlines() if s.strip()]
    if not items:
        return RedirectResponse(f"/tasks/{tid}?err=请先填写材料名称，每行一项", status_code=303)

    svc.add_attachments(db, task, items)
    return RedirectResponse(f"/tasks/{tid}", status_code=303)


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
