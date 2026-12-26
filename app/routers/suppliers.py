"""供应商管理路由（2026-12-22，首期 MVP）。

四视图：供应商台账 / 服务人员 / 保密协议 / 派单管理。
权限：走第 8 个业务模块 `suppliers`（科室开通 ∩ 人员授权，管理员/特权直通）。
院内全代办：无供应商登录门户；派单挂在任务下，验收回写 TaskLog。
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth import require_module
from app.config import ARCHIVE_DIR, SUPPLIER_ARCHIVE_SUBDIR
from app.database import get_db
from app.models import (
    DISPATCH_STATUS_LABELS,
    NDA_STATUS_LABELS,
    STAFF_STATUS_LABELS,
    SUPPLIER_STATUS_LABELS,
    Dispatch,
    DispatchLog,
    Supplier,
    SupplierFile,
    SupplierNda,
    SupplierStaff,
    Task,
    TaskLog,
)
from app.qparams import qint
from app.services import oplog
from app.services import supplier_service as svc
from app.templating import templates

router = APIRouter(prefix="/suppliers", tags=["suppliers"],
                   dependencies=[Depends(require_module("suppliers"))])


# ---------------------------------------------------------------- 工具


def _back(url: str, **kw) -> RedirectResponse:
    bits = []
    for k, v in kw.items():
        if v not in (None, ""):
            bits.append(f"{k}={quote(str(v))}")
    return RedirectResponse(url + ("?" + "&".join(bits) if bits else ""), status_code=303)


def _who(request: Request) -> str:
    return svc.user_name(request.state.user)


def _safe_download(stored_path: str) -> Path | None:
    """只放行落在 ARCHIVE_DIR 内的相对路径。"""
    try:
        p = (ARCHIVE_DIR / stored_path).resolve()
        p.relative_to(ARCHIVE_DIR.resolve())
    except (ValueError, OSError):
        return None
    return p if p.is_file() else None


def _base_ctx(request: Request, db: Session, **extra) -> dict:
    ctx = {
        "request": request,
        "stats": svc.overview(db),
        "supplier_statuses": SUPPLIER_STATUS_LABELS,
        "staff_statuses": STAFF_STATUS_LABELS,
        "nda_statuses": NDA_STATUS_LABELS,
        "dispatch_statuses": DISPATCH_STATUS_LABELS,
        "today": date.today(),
    }
    ctx.update(extra)
    return ctx


# ---------------------------------------------------------------- 供应商台账


@router.get("")
def overview(request: Request, db: Session = Depends(get_db),
             kw: str = "", status: str = ""):
    q = db.query(Supplier)
    kw = (kw or "").strip()
    if kw:
        like = f"%{kw}%"
        q = q.filter(or_(Supplier.name.like(like), Supplier.category.like(like),
                         Supplier.contact.like(like), Supplier.phone.like(like),
                         Supplier.credit_code.like(like)))
    if status in SUPPLIER_STATUS_LABELS:
        q = q.filter(Supplier.status == status)
    rows = q.order_by(Supplier.id.desc()).all()
    counts = {s.id: {
        "staffs": db.query(SupplierStaff).filter_by(supplier_id=s.id, status="active").count(),
        "ndas": db.query(SupplierNda).filter_by(supplier_id=s.id).count(),
        "dispatches": db.query(Dispatch).filter(Dispatch.supplier_id == s.id,
                                                Dispatch.status.notin_(("done", "void"))).count(),
    } for s in rows}
    return templates.TemplateResponse(
        request, "suppliers/overview.html",
        _base_ctx(request, db, view="overview", rows=rows, counts=counts,
                  kw=kw, status=status, err=request.query_params.get("err", ""),
                  ok=request.query_params.get("ok", ""),
                  gate_err=request.query_params.get("gate_err", "")),
    )


@router.get("/new")
def supplier_new(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "suppliers/supplier_form.html",
        _base_ctx(request, db, view="overview", row=None, files=[],
                  err=request.query_params.get("err", "")),
    )


@router.post("/new")
async def supplier_create(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(""),
    credit_code: str = Form(""),
    category: str = Form(""),
    contact: str = Form(""),
    phone: str = Form(""),
    address: str = Form(""),
    qualification_expiry: str = Form(""),
    status: str = Form("pending"),
    note: str = Form(""),
    files: list[UploadFile] | None = File(None),
):
    name = name.strip()
    if not name:
        return _back("/suppliers/new", err="供应商名称不能为空。")
    if status not in SUPPLIER_STATUS_LABELS:
        status = "pending"
    row = Supplier(
        name=name, credit_code=credit_code.strip(), category=category.strip(),
        contact=contact.strip(), phone=phone.strip(), address=address.strip(),
        qualification_expiry=svc.parse_date(qualification_expiry),
        status=status, note=note.strip(),
    )
    db.add(row)
    db.flush()
    up_err = ""
    for f in files or []:
        if not (f.filename or "").strip():
            continue
        try:
            info = await svc.save_upload(svc.supplier_dir(row), f, _who(request))
            db.add(SupplierFile(supplier_id=row.id, **info))
        except Exception as e:  # noqa: BLE001
            up_err = str(e)
            break
    oplog.log(db, entity="supplier", entity_id=row.id, entity_label=row.name,
              action="create", summary=f"建档供应商「{row.name}」", operator=_who(request))
    db.commit()
    return _back("/suppliers", ok=f"已建档供应商「{row.name}」。", err=up_err)


@router.get("/{sid:int}/edit")
def supplier_edit(sid: int, request: Request, db: Session = Depends(get_db)):
    row = db.get(Supplier, sid)
    if not row:
        return _back("/suppliers", err="供应商不存在。")
    files = db.query(SupplierFile).filter_by(supplier_id=sid).order_by(SupplierFile.id.desc()).all()
    return templates.TemplateResponse(
        request, "suppliers/supplier_form.html",
        _base_ctx(request, db, view="overview", row=row, files=files, err=""),
    )


@router.post("/{sid:int}/edit")
async def supplier_update(
    sid: int, request: Request, db: Session = Depends(get_db),
    name: str = Form(""), credit_code: str = Form(""), category: str = Form(""),
    contact: str = Form(""), phone: str = Form(""), address: str = Form(""),
    qualification_expiry: str = Form(""), status: str = Form("pending"),
    note: str = Form(""), files: list[UploadFile] | None = File(None),
):
    row = db.get(Supplier, sid)
    if not row:
        return _back("/suppliers", err="供应商不存在。")
    name = name.strip()
    if not name:
        return _back(f"/suppliers/{sid}/edit", err="供应商名称不能为空。")
    row.name = name
    row.credit_code = credit_code.strip()
    row.category = category.strip()
    row.contact = contact.strip()
    row.phone = phone.strip()
    row.address = address.strip()
    row.qualification_expiry = svc.parse_date(qualification_expiry)
    row.status = status if status in SUPPLIER_STATUS_LABELS else row.status
    row.note = note.strip()
    row.updated_at = datetime.now()
    up_err = ""
    for f in files or []:
        if not (f.filename or "").strip():
            continue
        try:
            info = await svc.save_upload(svc.supplier_dir(row), f, _who(request))
            db.add(SupplierFile(supplier_id=row.id, **info))
        except Exception as e:  # noqa: BLE001
            up_err = str(e)
            break
    oplog.log(db, entity="supplier", entity_id=row.id, entity_label=row.name,
              action="update", summary=f"修改供应商「{row.name}」", operator=_who(request))
    db.commit()
    return _back(f"/suppliers/{sid}/edit", ok="已保存修改。", err=up_err)


@router.post("/{sid:int}/status")
def supplier_status(sid: int, request: Request, db: Session = Depends(get_db),
                    status: str = Form("")):
    row = db.get(Supplier, sid)
    if not row:
        return _back("/suppliers", err="供应商不存在。")
    if status not in SUPPLIER_STATUS_LABELS:
        return _back("/suppliers", err="未知状态。")
    old = row.status_label
    row.status = status
    row.updated_at = datetime.now()
    oplog.log(db, entity="supplier", entity_id=row.id, entity_label=row.name,
              action="toggle", summary=f"供应商「{row.name}」：{old} → {row.status_label}",
              operator=_who(request))
    db.commit()
    return _back("/suppliers", ok=f"「{row.name}」已设为「{row.status_label}」。")


@router.get("/{sid:int}/files/{fid:int}")
def supplier_file_download(sid: int, fid: int, db: Session = Depends(get_db),
                           mode: str = ""):
    rec = db.query(SupplierFile).filter_by(id=fid, supplier_id=sid).first()
    if not rec:
        return _back("/suppliers", err="附件不存在。")
    p = _safe_download(rec.stored_path)
    if not p:
        return _back("/suppliers", err="附件文件已丢失。")
    if mode == "inline" and rec.ext.lower() in (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".txt"):
        return FileResponse(p, media_type=rec.content_type or "application/octet-stream")
    return FileResponse(p, filename=rec.name, media_type=rec.content_type or "application/octet-stream")


@router.post("/{sid:int}/files/{fid:int}/delete")
def supplier_file_delete(sid: int, fid: int, request: Request, db: Session = Depends(get_db)):
    rec = db.query(SupplierFile).filter_by(id=fid, supplier_id=sid).first()
    if not rec:
        return _back("/suppliers", err="附件不存在。")
    db.delete(rec)
    oplog.log(db, entity="supplier", entity_id=sid, action="delete",
              summary=f"删除供应商附件「{rec.name}」", operator=_who(request))
    db.commit()
    return _back(f"/suppliers/{sid}/edit", ok="已删除附件。")


# ---------------------------------------------------------------- 服务人员


@router.get("/staffs")
def staffs(request: Request, db: Session = Depends(get_db),
           kw: str = "", supplier_id: str = ""):
    q = db.query(SupplierStaff)
    kw = (kw or "").strip()
    sid = qint(supplier_id)
    if kw:
        like = f"%{kw}%"
        q = q.filter(or_(SupplierStaff.name.like(like), SupplierStaff.role.like(like),
                         SupplierStaff.phone.like(like)))
    if sid:
        q = q.filter(SupplierStaff.supplier_id == sid)
    rows = q.order_by(SupplierStaff.supplier_id, SupplierStaff.id.desc()).all()
    sups = db.query(Supplier).order_by(Supplier.name).all()
    sup_map = {s.id: s for s in sups}
    nda_map = {p.id: svc.latest_nda(db, p.id) for p in rows}
    return templates.TemplateResponse(
        request, "suppliers/staffs.html",
        _base_ctx(request, db, view="staffs", rows=rows, sups=sups, sup_map=sup_map,
                  nda_map=nda_map, kw=kw, sid=sid,
                  err=request.query_params.get("err", ""), ok=request.query_params.get("ok", "")),
    )


@router.post("/staffs/new")
async def staff_create(
    request: Request, db: Session = Depends(get_db),
    supplier_id: str = Form(""), name: str = Form(""), role: str = Form(""),
    phone: str = Form(""), entry_permit_expiry: str = Form(""), note: str = Form(""),
):
    sid = qint(supplier_id)
    sup = db.get(Supplier, sid) if sid else None
    if not sup:
        return _back("/suppliers/staffs", err="请选择所属供应商。")
    if not name.strip():
        return _back("/suppliers/staffs", err="服务人员姓名不能为空。")
    row = SupplierStaff(
        supplier_id=sid, name=name.strip(), role=role.strip(), phone=phone.strip(),
        entry_permit_expiry=svc.parse_date(entry_permit_expiry), note=note.strip(),
    )
    db.add(row)
    oplog.log(db, entity="supplier", entity_id=sid, entity_label=sup.name,
              action="create", summary=f"登记服务人员「{row.name}」", operator=_who(request))
    db.commit()
    return _back("/suppliers/staffs", ok=f"已登记服务人员「{row.name}」，请记得补签保密协议。")


@router.post("/staffs/{pid:int}/status")
def staff_status(pid: int, request: Request, db: Session = Depends(get_db),
                 status: str = Form("")):
    row = db.get(SupplierStaff, pid)
    if not row:
        return _back("/suppliers/staffs", err="服务人员不存在。")
    if status not in STAFF_STATUS_LABELS:
        return _back("/suppliers/staffs", err="未知状态。")
    row.status = status
    oplog.log(db, entity="supplier", entity_id=row.supplier_id, entity_label=row.name,
              action="toggle", summary=f"服务人员「{row.name}」：{row.status_label}",
              operator=_who(request))
    db.commit()
    return _back("/suppliers/staffs", ok=f"「{row.name}」已设为「{row.status_label}」。")


# ---------------------------------------------------------------- 保密协议


@router.get("/ndas")
def ndas(request: Request, db: Session = Depends(get_db),
         kw: str = "", state: str = "", staff_id: str = "", supplier_id: str = ""):
    q = db.query(SupplierNda)
    kw = (kw or "").strip()
    pid = qint(staff_id)
    sup_id = qint(supplier_id)
    if kw:
        like = f"%{kw}%"
        q = q.filter(or_(SupplierNda.code.like(like), SupplierNda.name.like(like)))
    if pid:
        q = q.filter(SupplierNda.staff_id == pid)
    if sup_id:
        q = q.filter(SupplierNda.supplier_id == sup_id)
    rows = q.order_by(SupplierNda.expires_on, SupplierNda.id.desc()).all()
    if state:
        rows = [r for r in rows if r.state == state]
    staffs_all = db.query(SupplierStaff).order_by(SupplierStaff.supplier_id, SupplierStaff.name).all()
    sups = db.query(Supplier).order_by(Supplier.name).all()
    staff_map = {p.id: p for p in staffs_all}
    sup_map = {s.id: s for s in sups}
    return templates.TemplateResponse(
        request, "suppliers/ndas.html",
        _base_ctx(request, db, view="ndas", rows=rows, staffs=staffs_all,
                  staff_map=staff_map, sup_map=sup_map, kw=kw, state=state, pid=pid,
                  sup_id=sup_id,
                  err=request.query_params.get("err", ""), ok=request.query_params.get("ok", "")),
    )


@router.post("/ndas/new")
async def nda_create(
    request: Request, db: Session = Depends(get_db),
    staff_id: str = Form(""), code: str = Form(""), signed_on: str = Form(""),
    expires_on: str = Form(""), name: str = Form(""), note: str = Form(""),
    scan: UploadFile | None = File(None),
):
    pid = qint(staff_id)
    staff = db.get(SupplierStaff, pid) if pid else None
    if not staff:
        return _back("/suppliers/ndas", err="请选择关联的服务人员。")
    if not expires_on.strip():
        return _back("/suppliers/ndas", err="协议到期日不能为空。")
    sup = db.get(Supplier, staff.supplier_id)
    row = SupplierNda(
        staff_id=pid, supplier_id=staff.supplier_id,
        code=code.strip() or svc.next_code(db, SupplierNda, "NDA", 3),
        signed_on=svc.parse_date(signed_on), expires_on=svc.parse_date(expires_on),
        status="valid" if svc.parse_date(signed_on) else "pending",
        name=name.strip() or svc.NDA_TITLE_DEFAULT, note=note.strip(),
    )
    db.add(row)
    db.flush()
    up_err = ""
    if scan and (scan.filename or "").strip():
        try:
            target = (svc.nda_dir(sup) if sup
                      else ARCHIVE_DIR / SUPPLIER_ARCHIVE_SUBDIR / f"supplier{staff.supplier_id}" / "ndas")
            info = await svc.save_upload(target, scan, _who(request))
            row.name = info["name"]
            row.stored_path = info["stored_path"]
        except Exception as e:  # noqa: BLE001
            up_err = str(e)
    oplog.log(db, entity="supplier", entity_id=staff.supplier_id, entity_label=staff.name,
              action="create", summary=f"登记保密协议「{row.code}」（{staff.name}）",
              operator=_who(request))
    db.commit()
    return _back("/suppliers/ndas", ok=f"已登记协议「{row.code}」。", err=up_err)


@router.post("/ndas/{nid:int}/void")
def nda_void(nid: int, request: Request, db: Session = Depends(get_db)):
    row = db.get(SupplierNda, nid)
    if not row:
        return _back("/suppliers/ndas", err="协议不存在。")
    row.status = "void"
    oplog.log(db, entity="supplier", entity_id=row.supplier_id, entity_label=row.code,
              action="update", summary=f"作废保密协议「{row.code}」", operator=_who(request))
    db.commit()
    return _back("/suppliers/ndas", ok=f"协议「{row.code}」已作废。")


@router.get("/ndas/{nid:int}/file")
def nda_file(nid: int, db: Session = Depends(get_db), mode: str = ""):
    row = db.get(SupplierNda, nid)
    if not row or not row.stored_path:
        return _back("/suppliers/ndas", err="协议扫描件不存在。")
    p = _safe_download(row.stored_path)
    if not p:
        return _back("/suppliers/ndas", err="协议扫描件已丢失。")
    mime = svc.archive.guess_mime(row.name or p.name)
    if mime == "application/octet-stream":
        mime = svc.archive.guess_mime(p.name)
    # 预览只放行图片与 PDF；其余类型（如 ofd）仍可下载，绝不内联
    if mode == "inline" and p.suffix.lower() in (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp"):
        return FileResponse(p, media_type=mime,
                            headers={"Content-Disposition": "inline",
                                     "X-Content-Type-Options": "nosniff"})
    return FileResponse(p, filename=row.name or f"NDA-{nid}{p.suffix}", media_type=mime,
                        headers={"X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------- 派单管理


@router.get("/dispatches")
def dispatches(request: Request, db: Session = Depends(get_db),
               kw: str = "", status: str = "", supplier_id: str = ""):
    q = db.query(Dispatch)
    kw = (kw or "").strip()
    sid = qint(supplier_id)
    if kw:
        like = f"%{kw}%"
        q = q.filter(or_(Dispatch.code.like(like), Dispatch.accept_note.like(like)))
    if status in DISPATCH_STATUS_LABELS:
        q = q.filter(Dispatch.status == status)
    if sid:
        q = q.filter(Dispatch.supplier_id == sid)
    rows = q.order_by(Dispatch.id.desc()).all()
    sups = db.query(Supplier).order_by(Supplier.name).all()
    tasks = {t.id: t for t in db.query(Task).all()}
    sup_map = {s.id: s for s in sups}
    staff_map = {p.id: p for p in db.query(SupplierStaff).all()}
    nda_map = {n.id: n for n in db.query(SupplierNda).all()}
    return templates.TemplateResponse(
        request, "suppliers/dispatches.html",
        _base_ctx(request, db, view="dispatches", rows=rows, sups=sups,
                  sup_map=sup_map, staff_map=staff_map, nda_map=nda_map, task_map=tasks,
                  kw=kw, status=status, sid=sid,
                  err=request.query_params.get("err", ""), ok=request.query_params.get("ok", "")),
    )


@router.get("/dispatches/new")
def dispatch_new(request: Request, db: Session = Depends(get_db),
                 task_id: str = "", supplier_id: str = "", staff_id: str = ""):
    tid = qint(task_id)
    sid = qint(supplier_id)
    pid = qint(staff_id)
    task = db.get(Task, tid) if tid else None
    sup = db.get(Supplier, sid) if sid else None
    staff = db.get(SupplierStaff, pid) if pid else None
    tasks = (
        db.query(Task)
        .filter(Task.status != "archived")
        .order_by(Task.id.desc())
        .limit(300)
        .all()
    )
    sups = db.query(Supplier).order_by(Supplier.name).all()
    staffs = db.query(SupplierStaff).filter_by(status="active").order_by(SupplierStaff.name).all()
    gate_ok, gate_msg, nda = (False, "", None)
    if sid and pid:
        gate_ok, gate_msg, nda = svc.dispatch_gate(db, sid, pid)
    return templates.TemplateResponse(
        request, "suppliers/dispatch_form.html",
        _base_ctx(request, db, view="dispatches", tasks=tasks, sups=sups, staffs=staffs,
                  task=task, sup=sup, staff=staff, nda=nda,
                  gate_ok=gate_ok, gate_msg=gate_msg,
                  err=request.query_params.get("err", "")),
    )


@router.post("/dispatches/new")
def dispatch_create(
    request: Request, db: Session = Depends(get_db),
    task_id: str = Form(""), supplier_id: str = Form(""), staff_id: str = Form(""),
    due_at: str = Form(""), note: str = Form(""),
):
    tid, sid, pid = qint(task_id), qint(supplier_id), qint(staff_id)
    task = db.get(Task, tid) if tid else None
    if not task:
        return _back("/suppliers/dispatches/new", err="请选择来源任务。")
    gate_ok, gate_msg, nda = svc.dispatch_gate(db, sid or 0, pid or 0)
    if not gate_ok:
        return _back("/suppliers/dispatches/new", err=gate_msg,
                     task_id=tid, supplier_id=sid, staff_id=pid)

    row = Dispatch(
        code=svc.next_code(db, Dispatch, "PD", 4),
        task_id=tid, supplier_id=sid, staff_id=pid, nda_id=nda.id if nda else 0,
        status="pending", assigned_by=_who(request), assigned_at=datetime.now(),
        due_at=svc.parse_dt(due_at),
    )
    db.add(row)
    db.flush()
    svc.log_dispatch(db, row.id, "create", _who(request), note)
    content = f"生成供应商派单 {row.code}：{db.get(Supplier, sid).name} / {db.get(SupplierStaff, pid).name}"
    if note.strip():
        content += f"；{note.strip()}"
    db.add(TaskLog(task_id=tid, action="dispatch", content=content, operator=_who(request)))
    oplog.log(db, entity="dispatch", entity_id=row.id, entity_label=row.code,
              action="create", summary=content, operator=_who(request))
    started = svc.auto_start_task_on_dispatch(db, task, row.code, _who(request))
    if not started:
        db.commit()
    suffix = "，来源任务已自动开始办理" if started else ""
    return _back("/suppliers/dispatches", ok=f"派单 {row.code} 已生成{suffix}。")


@router.post("/dispatches/{did:int}/action")
def dispatch_action(did: int, request: Request, db: Session = Depends(get_db),
                    action: str = Form(""), note: str = Form("")):
    row = db.get(Dispatch, did)
    if not row:
        return _back("/suppliers/dispatches", err="派单不存在。")
    ok, msg = svc.apply_action(db, row, action, _who(request), note)
    if not ok:
        return _back("/suppliers/dispatches", err=msg)
    db.commit()
    extra = ""
    if action in ("finish", "void"):
        task = db.get(Task, row.task_id)
        if task and task.status == "doing" and not svc.pending_task_dispatches(db, task.id):
            extra = "；该任务派单已全部处理，现在可以提交审核"
    return _back("/suppliers/dispatches",
                 ok=f"派单 {row.code} 已更新为「{row.status_label}」{extra}。")


def _dispatch_detail(db: Session, did: int) -> dict:
    row = db.get(Dispatch, did)
    if not row:
        return {}
    return {
        "row": row,
        "task": db.get(Task, row.task_id),
        "supplier": db.get(Supplier, row.supplier_id),
        "staff": db.get(SupplierStaff, row.staff_id),
        "nda": db.get(SupplierNda, row.nda_id) if row.nda_id else None,
        "logs": db.query(DispatchLog).filter_by(dispatch_id=did).order_by(DispatchLog.id).all(),
    }


@router.get("/dispatches/{did:int}/print")
def dispatch_print(did: int, request: Request, db: Session = Depends(get_db)):
    data = _dispatch_detail(db, did)
    if not data:
        return _back("/suppliers/dispatches", err="派单不存在。")
    data["request"] = request
    data["who"] = _who(request)
    data["today"] = date.today()
    return templates.TemplateResponse(request, "suppliers/dispatch_print.html", data)


def _electronic_html(request: Request, db: Session, did: int) -> tuple[str, list] | None:
    data = _dispatch_detail(db, did)
    if not data:
        return None
    items = svc.dispatch_attachments(db, data["row"], viewer=request.state.user)
    data.update({
        "request": request,
        "who": _who(request),
        "today": date.today(),
        "bundle_files": [(cat, arc) for cat, arc, _ in items],
    })
    return templates.get_template("suppliers/dispatch_electronic.html").render(data), items


@router.get("/dispatches/{did:int}/electronic")
def dispatch_electronic(did: int, request: Request, db: Session = Depends(get_db)):
    res = _electronic_html(request, db, did)
    if res is None:
        return _back("/suppliers/dispatches", err="派单不存在。")
    html, _items = res
    row = db.get(Dispatch, did)
    fname = f"电子派单_{row.code or did}.html"
    return Response(content=html, media_type="text/html; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(fname)}",
                             "X-Content-Type-Options": "nosniff"})


@router.get("/dispatches/{did:int}/bundle")
def dispatch_bundle_download(did: int, request: Request, db: Session = Depends(get_db)):
    res = _electronic_html(request, db, did)
    if res is None:
        return _back("/suppliers/dispatches", err="派单不存在。")
    html, items = res
    row = db.get(Dispatch, did)
    buf, fname = svc.dispatch_bundle(row, html, items)
    return Response(content=buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(fname)}"})
