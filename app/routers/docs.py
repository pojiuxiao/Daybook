"""事件（任务文件）登记、拆解与文件存档。"""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.config import MAX_FILES_PER_BATCH, MAX_UPLOAD_MB
from app.auth import get_current_user
from app.database import get_db
from app.qparams import qint
from app.models import (
    IMPORTANCE_LEVELS,
    Department,
    DocFile,
    IncomingDoc,
    Staff,
    Task,
    TaskLog,
    TaskPhase,
    User,
)
from app.services import admin_service as adm
from app.services import archive
from app.services import task_service as svc
from app.templating import templates

router = APIRouter(prefix="/docs", tags=["docs"])

FILE_CATEGORIES = ["original", "attachment", "evidence"]


def _as_date(value: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _real_uploads(files: list[UploadFile] | None) -> list[UploadFile]:
    """过滤掉浏览器提交的空 file 项（没选文件时也会占一个位）。"""
    out = []
    for f in files or []:
        if f is None:
            continue
        if not (f.filename or "").strip():
            continue
        out.append(f)
    return out


async def _ingest_files(
    db: Session,
    doc: IncomingDoc,
    files: list[UploadFile],
    category: str = "original",
    uploader: str = "",
) -> tuple[int, list[str], list[str]]:
    """把一批上传文件存进事件档案。返回 (成功数, 错误, 提示)。"""
    ok, errors, notices = 0, [], []

    for f in files[:MAX_FILES_PER_BATCH]:
        try:
            rec = await archive.save_upload(
                db, doc, f, category=category, uploader=uploader
            )
            db.flush()

            dup = archive.duplicate_of(db, doc.id, rec.checksum, exclude_id=rec.id)
            if dup is not None:
                name = rec.name
                archive.delete_stored(rec)
                db.delete(rec)
                db.flush()
                notices.append(f"「{name}」与已存档的「{dup.name}」内容完全相同，已跳过重复存档")
                continue

            ok += 1
        except archive.ArchiveError as exc:
            errors.append(str(exc))
        except Exception as exc:  # 落盘异常也要回显，不能静默丢文件
            errors.append(f"「{f.filename}」存档失败：{exc}")

    if len(files) > MAX_FILES_PER_BATCH:
        notices.append(f"一次最多上传 {MAX_FILES_PER_BATCH} 个文件，超出的已忽略")

    db.commit()
    db.refresh(doc)
    archive.write_doc_index(db, doc)
    return ok, errors, notices


@router.get("")
def doc_list(
    request: Request,
    db: Session = Depends(get_db),
    kw: str = "",
    year: str = "",
    has_file: str = "",
):
    y = qint(year)
    q = db.query(IncomingDoc)
    if kw:
        like = f"%{kw}%"
        q = q.filter(
            or_(
                IncomingDoc.title.like(like),
                IncomingDoc.doc_no.like(like),
                IncomingDoc.source_org.like(like),
            )
        )
    if y:
        q = q.filter(
            IncomingDoc.received_date >= date(y, 1, 1),
            IncomingDoc.received_date <= date(y, 12, 31),
        )

    docs = q.order_by(IncomingDoc.received_date.desc().nullslast(), IncomingDoc.id.desc()).all()
    if has_file == "1":
        docs = [d for d in docs if d.file_count]
    elif has_file == "0":
        docs = [d for d in docs if not d.file_count]

    return templates.TemplateResponse(
        request,
        "docs.html",
        {
            "docs": docs,
            "kw": kw,
            "years": list(range(date.today().year, date.today().year - 5, -1)),
            "year": y or "",
            "has_file": has_file,
            "archive": archive.archive_stats(db),
        },
    )


@router.get("/new")
def doc_new(request: Request):
    return templates.TemplateResponse(
        request,
        "doc_form.html",
        {
            "doc": None,
            "today_str": date.today().isoformat(),
            "max_upload_mb": MAX_UPLOAD_MB,
        },
    )


@router.post("/new")
async def doc_create(
    request: Request,
    title: str = Form(...),
    doc_no: str = Form(""),
    source_org: str = Form(""),
    received_date: str = Form(""),
    deadline: str = Form(""),
    secrecy: str = Form("内部"),
    urgency: str = Form("普通"),
    importance: str = Form("一般"),
    supervisor: str = Form(""),
    summary: str = Form(""),
    remark: str = Form(""),
    uploader: str = Form(""),
    category: str = Form("original"),
    files: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    doc = IncomingDoc(
        title=title.strip(),
        doc_no=doc_no.strip(),
        source_org=source_org.strip(),
        received_date=_as_date(received_date) or date.today(),
        deadline=_as_date(deadline),
        secrecy=secrecy.strip() or "内部",
        urgency=urgency.strip() or "普通",
        importance=(importance.strip() if importance.strip() in IMPORTANCE_LEVELS else "一般"),
        supervisor=supervisor.strip(),
        summary=summary.strip(),
        remark=remark.strip(),
        created_by=(user.username if user else ""),
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)

    pending = _real_uploads(files)
    params = ""
    if pending:
        ok, errors, notices = await _ingest_files(
            db, doc, pending, category=category if category in FILE_CATEGORIES else "original",
            uploader=uploader,
        )
        bits = []
        if ok:
            bits.append(f"up_ok={ok}")
        if errors:
            bits.append("up_err=" + quote("；".join(errors)))
        if notices:
            bits.append("up_note=" + quote("；".join(notices)))
        if bits:
            params = "?" + "&".join(bits)

    return RedirectResponse(f"/docs/{doc.id}{params}", status_code=303)


@router.get("/{doc_id}")
def doc_detail(
    request: Request,
    doc_id: int,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
    up_ok: int = 0,
    up_err: str = "",
    up_note: str = "",
    err: str = "",
    msg: str = "",
):
    doc = db.get(IncomingDoc, doc_id)
    if not doc:
        return RedirectResponse("/docs", status_code=303)

    tasks = (
        db.query(Task)
        .filter(Task.doc_id == doc.id)
        .order_by(Task.issue_date.nullslast(), Task.id)
        .all()
    )
    return templates.TemplateResponse(
        request,
        "doc_detail.html",
        {
            "doc": doc,
            "files": doc.files,
            "files_size": archive.human_size(doc.files_size),
            "tasks": tasks,
            "depts": [
                d.name
                for d in db.query(Department)
                .filter(Department.active.is_(True))
                .order_by(Department.sort)
                .all()
            ],
            "staffs": [
                s.name
                for s in db.query(Staff)
                .filter(Staff.active.is_(True))
                .order_by(Staff.dept)
                .all()
            ],
            "categories": [
                ("original", "事件原件"), ("attachment", "事件附件"), ("evidence", "办理佐证")
            ],
            "max_upload_mb": MAX_UPLOAD_MB,
            # 任务类型：一类任务 = 一套固定步骤。拆解时选类型，整套阶段自动铺好
            "task_types": adm.list_task_types(db, only_active=True),
            "type_steps_json": {
                str(t.id): {
                    "name": t.name,
                    "steps": [
                        {
                            "name": s.name,
                            "dept": s.dept,
                            "owner": s.owner,
                            "days": s.days,
                            "deliverable": s.deliverable,
                        }
                        for s in t.steps
                        if s.active
                    ],
                }
                for t in adm.list_task_types(db, only_active=True)
            },
            "up_ok": up_ok,
            "up_err": up_err,
            "up_note": up_note,
            "err": err,
            "msg": msg,
            # 事件内容只有登记者本人（或管理员）能改
            "can_edit_doc": _can_edit_doc(doc, user),
            "creator_name": _creator_name(db, doc.created_by),
        },
    )


# ---------------------------------------------------------------- 事件内容修改（仅登记者本人 / 管理员）


def _can_edit_doc(doc: IncomingDoc, user) -> bool:
    """登记人本人可改；管理员可改全部。老事件没有登记者记录，只有管理员能改。"""
    if user is None:
        return False
    if user.role == "admin":
        return True
    return bool(doc.created_by) and doc.created_by == user.username


def _creator_name(db: Session, username: str) -> str:
    """登记者显示名：优先显示姓名，查不到就原样显示用户名。"""
    if not username:
        return ""
    u = db.query(User).filter_by(username=username).first()
    return (u.display_name or u.username) if u else username


@router.post("/{doc_id}/edit")
async def doc_edit(
    doc_id: int,
    title: str = Form(...),
    doc_no: str = Form(""),
    source_org: str = Form(""),
    received_date: str = Form(""),
    deadline: str = Form(""),
    secrecy: str = Form("内部"),
    urgency: str = Form("普通"),
    importance: str = Form("一般"),
    supervisor: str = Form(""),
    summary: str = Form(""),
    remark: str = Form(""),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """修改事件本身的信息。只改事件，不回溯改已拆出的任务。"""
    doc = db.get(IncomingDoc, doc_id)
    if not doc:
        return RedirectResponse("/docs", status_code=303)

    if not _can_edit_doc(doc, user):
        return RedirectResponse(
            f"/docs/{doc_id}?err=" + quote("只有登记人本人（或管理员）可以修改事件内容。"),
            status_code=303,
        )

    if not title.strip():
        return RedirectResponse(
            f"/docs/{doc_id}?err=" + quote("事件标题不能为空。"), status_code=303
        )

    doc.title = title.strip()
    doc.doc_no = doc_no.strip()
    doc.source_org = source_org.strip()
    doc.received_date = _as_date(received_date) or doc.received_date
    doc.deadline = _as_date(deadline)
    doc.secrecy = secrecy.strip() or "内部"
    doc.urgency = urgency.strip() or "普通"
    doc.importance = importance.strip() if importance.strip() in IMPORTANCE_LEVELS else "一般"
    doc.supervisor = supervisor.strip()
    doc.summary = summary.strip()
    doc.remark = remark.strip()
    db.commit()

    return RedirectResponse(
        f"/docs/{doc_id}?msg=" + quote("事件内容已保存。"), status_code=303
    )


# ---------------------------------------------------------------- 文件存档


@router.post("/{doc_id}/files")
async def doc_upload_files(
    doc_id: int,
    files: list[UploadFile] = File(default=[]),
    category: str = Form("original"),
    uploader: str = Form(""),
    db: Session = Depends(get_db),
):
    doc = db.get(IncomingDoc, doc_id)
    if not doc:
        return RedirectResponse("/docs", status_code=303)

    pending = _real_uploads(files)
    if not pending:
        return RedirectResponse(
            f"/docs/{doc_id}?up_err=" + quote("没有选择文件，或所选文件为空。"),
            status_code=303,
        )

    ok, errors, notices = await _ingest_files(
        db, doc, pending,
        category=category if category in FILE_CATEGORIES else "original",
        uploader=uploader,
    )
    bits = []
    if ok:
        bits.append(f"up_ok={ok}")
    if errors:
        bits.append("up_err=" + quote("；".join(errors)))
    if notices:
        bits.append("up_note=" + quote("；".join(notices)))
    params = ("?" + "&".join(bits)) if bits else ""
    return RedirectResponse(f"/docs/{doc_id}{params}", status_code=303)


@router.get("/{doc_id}/files/{fid}")
def doc_file_get(
    doc_id: int,
    fid: int,
    mode: str = "download",
    db: Session = Depends(get_db),
):
    """读取原文件。mode=inline 浏览器内预览（仅 pdf/图片/文本），其余强制下载。"""
    rec = db.get(DocFile, fid)
    if not rec or rec.doc_id != doc_id:
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    path = archive.abs_path(rec)
    if not path.exists():
        return RedirectResponse(
            f"/docs/{doc_id}?err=" + quote(f"文件「{rec.name}」在磁盘上找不到，可能已被移动或删除。"),
            status_code=303,
        )

    inline = mode == "inline" and rec.is_previewable
    return FileResponse(
        path,
        media_type=rec.content_type or archive.guess_mime(rec.name),
        filename=rec.name,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.post("/{doc_id}/files/{fid}/delete")
def doc_file_delete(doc_id: int, fid: int, db: Session = Depends(get_db)):
    rec = db.get(DocFile, fid)
    doc = db.get(IncomingDoc, doc_id)
    if not rec or not doc or rec.doc_id != doc_id:
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    name = rec.name
    archive.delete_stored(rec)
    db.delete(rec)
    db.commit()
    db.refresh(doc)
    archive.write_doc_index(db, doc)
    return RedirectResponse(
        f"/docs/{doc_id}?up_note=" + quote(f"已删除存档文件「{name}」"), status_code=303
    )


@router.get("/{doc_id}/files.zip")
def doc_files_zip(doc_id: int, db: Session = Depends(get_db)):
    """整份事件的档案打包下载 —— 迎检、移交时一键盘走。"""
    doc = db.get(IncomingDoc, doc_id)
    if not doc or not doc.files:
        return RedirectResponse(f"/docs/{doc_id}", status_code=303)

    buf, filename = archive.zip_doc_files(doc)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"
        },
    )


# ---------------------------------------------------------------- 拆解与删除


@router.post("/{doc_id}/tasks")
async def doc_add_tasks(doc_id: int, request: Request, db: Session = Depends(get_db)):
    """一次提交拆解出来的多条任务项。"""
    doc = db.get(IncomingDoc, doc_id)
    if not doc:
        return RedirectResponse("/docs", status_code=303)

    form = await request.form()
    titles = form.getlist("title")
    depts = form.getlist("dept")
    owners = form.getlist("owner")
    dues = form.getlist("due")
    prios = form.getlist("priority")
    deliverables = form.getlist("deliverable")
    type_sel = form.getlist("type_id")  # 每行选的任务类型

    def pick(seq, i, default=""):
        return seq[i].strip() if i < len(seq) else default

    # 只认**启用中**的类型，且按 id 严格映射 —— 提交上来的 id 一律不当信任
    type_by_id = {str(t.id): t for t in adm.list_task_types(db, only_active=True)}

    created = 0
    phased = 0
    for i, raw_title in enumerate(titles):
        title = (raw_title or "").strip()
        if not title:
            continue

        due_date = _as_date(pick(dues, i)) or doc.deadline
        ttype = type_by_id.get(pick(type_sel, i))
        task = Task(
            code=svc.next_task_code(db),
            title=title,
            content="",
            deliverable=pick(deliverables, i),
            doc_id=doc.id,
            relation="normal",
            type_id=ttype.id if ttype else None,
            dept=pick(depts, i),
            owner=pick(owners, i),
            priority=pick(prios, i, "mid") or "mid",
            issue_date=date.today(),
            due_date=due_date,
            status="not_started",
            progress=0,
        )
        db.add(task)
        db.flush()

        # 选了任务类型 → 按该类型的固定步骤一次铺好整套阶段（时限自动倒排）
        applied = []
        if ttype:
            applied = svc.apply_type_phases(db, task, ttype, operator="院办")["added"]
            phased += 1 if applied else 0

        db.add(
            TaskLog(
                task_id=task.id,
                action="create",
                content=f"由事件「{doc.title}」拆解生成"
                + (f"，按任务类型「{ttype.name}」铺开 {len(applied)} 个阶段" if applied else ""),
                operator="院办",
            )
        )
        created += 1

    db.commit()
    return RedirectResponse(
        f"/docs/{doc_id}?created={created}&phased={phased}", status_code=303
    )


# ---------------------------------------------------------------- 任务项的修改与删除


# (模型属性名, 展示名)。属性名必须与 Task 模型字段一致，setattr 才落得到实处
_TASK_FIELDS = [
    ("title", "任务名称"),
    ("dept", "责任科室"),
    ("owner", "责任人"),
    ("due_date", "完成时限"),
    ("priority", "优先级"),
    ("deliverable", "交付物要求"),
]


@router.post("/{doc_id}/tasks/{tid}/update")
async def doc_task_update(doc_id: int, tid: int, request: Request, db: Session = Depends(get_db)):
    """修改拆解出来的任务项。改动写入办理记录，台账才对得上。"""
    doc = db.get(IncomingDoc, doc_id)
    task = db.get(Task, tid)
    if not doc or not task or task.doc_id != doc_id:
        return RedirectResponse("/docs", status_code=303)

    form = await request.form()
    title = (form.get("title") or "").strip()
    if not title:
        return RedirectResponse(
            f"/docs/{doc_id}?err=" + quote("任务名称不能为空，未保存修改。"), status_code=303
        )

    priority = (form.get("priority") or "mid").strip()
    if priority not in ("high", "mid", "low"):
        priority = "mid"

    new = {
        "title": title,
        "dept": (form.get("dept") or "").strip(),
        "owner": (form.get("owner") or "").strip(),
        "due_date": _as_date(form.get("due") or ""),
        "priority": priority,
        "deliverable": (form.get("deliverable") or "").strip(),
    }
    old = {key: getattr(task, key) for key, _ in _TASK_FIELDS}

    changed = [label for key, label in _TASK_FIELDS if new[key] != old[key]]
    for key, _ in _TASK_FIELDS:
        setattr(task, key, new[key])

    operator = (form.get("operator") or "").strip()
    if changed:
        db.add(
            TaskLog(
                task_id=task.id,
                action="update",
                content="修改了：" + "、".join(changed),
                operator=operator,
            )
        )
        db.commit()
        return RedirectResponse(
            f"/docs/{doc_id}?msg=" + quote(f"任务项 {task.code} 已修改（{'、'.join(changed)}），已留痕"),
            status_code=303,
        )

    db.commit()
    return RedirectResponse(f"/docs/{doc_id}", status_code=303)


@router.post("/{doc_id}/tasks/{tid}/delete")
def doc_task_delete(doc_id: int, tid: int, db: Session = Depends(get_db)):
    """删除拆解出来的任务项。只有尚未开始办理的才允许删，办理中的走状态机。"""
    doc = db.get(IncomingDoc, doc_id)
    task = db.get(Task, tid)
    if not doc or not task or task.doc_id != doc_id:
        return RedirectResponse("/docs", status_code=303)

    if task.status != "not_started":
        return RedirectResponse(
            f"/docs/{doc_id}?err="
            + quote(f"任务项 {task.code} 已开始办理（{task.status_label}），不能删除；请走办理流程。"),
            status_code=303,
        )

    code, title = task.code, task.title
    db.delete(task)  # 阶段/日志/材料随 cascade 一并清掉
    db.commit()
    return RedirectResponse(
        f"/docs/{doc_id}?msg=" + quote(f"已删除任务项 {code}「{title}」"), status_code=303
    )


@router.post("/{doc_id}/delete")
def doc_delete(doc_id: int, db: Session = Depends(get_db)):
    doc = db.get(IncomingDoc, doc_id)
    if not doc:
        return RedirectResponse("/docs", status_code=303)

    # 已产生任务且任务已开始办理的事件不允许删除
    blocked = [
        t for t in doc.tasks if t.status not in ("not_started",)
    ]
    if blocked:
        return RedirectResponse(f"/docs/{doc_id}?err=已存在已开始办理的任务，不能删除事件", status_code=303)

    # 磁盘上的存档文件一并清掉，别留孤儿文件
    archive.delete_all_files(doc)

    for t in list(doc.tasks):
        db.delete(t)
    db.delete(doc)
    db.commit()
    return RedirectResponse("/docs", status_code=303)
