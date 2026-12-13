"""发文登记模块（2026-11-30）。

授权：只有本科室 departments.can_issue=1 的用户（或管理员/特权用户）
能看到侧栏入口并新建发文；已发出的文件按「发文科室」可见——
本科室人员看本科室发的，管理员全部。接收科室在「从发文导入」里看到并发起导入。
"""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_module
from app.config import INLINE_EXTS, MAX_FILES_PER_BATCH, MAX_UPLOAD_MB
from app.database import get_db
from app.models import (
    IMPORTANCE_LEVELS,
    Department,
    IssuedDoc,
    IssuedFile,
    OpLog,
)
from app.qparams import qint
from app.services import archive as doc_archive
from app.services import issued_service as isvc
from app.services import oplog
from app.templating import templates

router = APIRouter(prefix="/issued", tags=["issued"],
                   dependencies=[Depends(require_module("issued"))])


def _as_date(value: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _real_uploads(files: list[UploadFile] | None) -> list[UploadFile]:
    return [f for f in (files or []) if f is not None and (f.filename or "").strip()]


def _back(url: str, **kw) -> RedirectResponse:
    bits = []
    for k, v in kw.items():
        if v not in (None, ""):
            bits.append(f"{k}=" + quote(str(v)))
    return RedirectResponse(url + ("?" + "&".join(bits) if bits else ""), status_code=303)


def _username(user) -> str:
    """路由里的 user 有时是 ORM 对象、有时是 request.state.user 的 dict 快照。

    2026-12-01：编辑/删除页把 user 覆盖成 dict 后仍点 `.username` 导致 500，统一走这里。
    """
    if not user:
        return ""
    if isinstance(user, dict):
        return str(user.get("username") or "")
    return str(getattr(user, "username", "") or "")


def _can_view(row: IssuedDoc, user: dict, db: Session) -> bool:
    """可见性：管理员全部；本科室发的能看到；接收科室也能看到（便于核对发文）。"""
    if isvc.is_manager(user):
        return True
    dept = isvc.user_dept(user)
    if not dept:
        return False
    return (row.issuer_dept or "").strip() == dept or dept in row.receive_list


def _require_issue(request: Request, db: Session) -> RedirectResponse | None:
    """无发文权限时返回 303 首页并带提示；否则 None。"""
    user = request.state.user or {}
    if not isvc.can_user_issue(user, db):
        return _back("/", err="您所在科室未开放发文权限，如需发文请联系管理员在「人员与科室」里开通。")
    return None


@router.get("")
def issued_list(
    request: Request,
    db: Session = Depends(get_db),
    kw: str = "",
    year: str = "",
    dept: str = "",
):
    denied = _require_issue(request, db)
    if denied:
        return denied
    user = request.state.user or {}
    y = qint(year)
    q = db.query(IssuedDoc)
    if kw:
        like = f"%{kw}%"
        q = q.filter(or_(
            IssuedDoc.title.like(like),
            IssuedDoc.doc_no.like(like),
            IssuedDoc.issuer_dept.like(like),
            IssuedDoc.receive_depts.like(like),
        ))
    if y:
        q = q.filter(
            IssuedDoc.issue_date >= date(y, 1, 1),
            IssuedDoc.issue_date <= date(y, 12, 31),
        )
    if dept:
        q = q.filter(IssuedDoc.issuer_dept == dept)

    rows = q.order_by(
        IssuedDoc.issue_date.desc().nullslast(), IssuedDoc.id.desc()
    ).all()
    rows = [r for r in rows if _can_view(r, user, db)]
    depts = [d.name for d in db.query(Department).filter_by(active=True).order_by(Department.sort).all()]
    return templates.TemplateResponse(request, "issued/list.html", {
        "rows": rows, "kw": kw, "year": y or "", "dept": dept,
        "years": list(range(date.today().year, date.today().year - 5, -1)),
        "depts": depts,
        "err": request.query_params.get("err", ""),
        "ok": request.query_params.get("ok", ""),
        "can_new": isvc.can_user_issue(user, db),
    })


@router.get("/new")
def issued_new(request: Request, db: Session = Depends(get_db)):
    denied = _require_issue(request, db)
    if denied:
        return denied
    user = request.state.user or {}
    depts = [d.name for d in db.query(Department).filter_by(active=True).order_by(Department.sort).all()]
    return templates.TemplateResponse(request, "issued/form.html", {
        "row": None,
        "today_str": date.today().isoformat(),
        "depts": depts,
        "default_issuer": isvc.user_dept(user) if not isvc.is_manager(user) else "",
        "max_upload_mb": MAX_UPLOAD_MB,
    })


@router.post("/new")
async def issued_create(
    request: Request,
    title: str = Form(""),
    doc_no: str = Form(""),
    issuer_dept: str = Form(""),
    receive_depts: list[str] = Form([]),
    issue_date: str = Form(""),
    deadline: str = Form(""),
    secrecy: str = Form("内部"),
    urgency: str = Form("普通"),
    importance: str = Form("一般"),
    summary: str = Form(""),
    remark: str = Form(""),
    category: str = Form("original"),
    files: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    denied = _require_issue(request, db)
    if denied:
        return denied
    title = (title or "").strip()
    if not title:
        return _back("/issued/new", err="发文标题不能为空。")
    ud = isvc.user_dept(user)
    # 普通用户强制用本科室发文，防冒用其他科室
    issuer = ud if not isvc.is_manager(user) else (issuer_dept or "").strip()
    if not issuer:
        return _back("/issued/new", err="请填写发文科室。")
    receives = [d.strip() for d in receive_depts if d and d.strip()]
    if not receives:
        return _back("/issued/new", err="请至少选择一个接收科室。")

    row = IssuedDoc(
        title=title,
        doc_no=(doc_no or "").strip(),
        issuer_dept=issuer,
        receive_depts=",".join(receives),
        issue_date=_as_date(issue_date) or date.today(),
        deadline=_as_date(deadline),
        secrecy=(secrecy or "").strip() or "内部",
        urgency=(urgency or "").strip() or "普通",
        importance=(importance or "").strip() if importance in IMPORTANCE_LEVELS else "一般",
        summary=(summary or "").strip(),
        remark=(remark or "").strip(),
        created_by=_username(user),
    )
    db.add(row)
    db.flush()
    oplog.log(db, entity="issued", entity_id=row.id, entity_label=row.title,
              action="create", summary=f"发文「{row.title}」",
              detail=f"发文科室 {row.issuer_dept}；接收 {row.receive_depts}",
              operator=_username(user))
    db.commit()

    pending = _real_uploads(files)
    params = {}
    if pending:
        ok, errors, notices = 0, [], []
        for f in pending[:MAX_FILES_PER_BATCH]:
            try:
                rec = await isvc.save_upload(
                    db, row, f,
                    category=category if category in ("original", "attachment", "evidence") else "original",
                    uploader=_username(user),
                )
                db.flush()
                dup = db.query(IssuedFile).filter(
                    IssuedFile.issued_id == row.id,
                    IssuedFile.checksum == rec.checksum,
                    IssuedFile.id != rec.id,
                ).first()
                if dup is not None:
                    isvc.delete_stored(rec)
                    db.delete(rec)
                    db.flush()
                    notices.append(f"「{rec.name}」内容重复，已跳过")
                else:
                    ok += 1
            except doc_archive.ArchiveError as exc:
                errors.append(str(exc))
            except Exception as exc:
                errors.append(f"「{f.filename}」存档失败：{exc}")
        db.commit()
        if ok:
            params["up_ok"] = ok
        if errors:
            params["up_err"] = "；".join(errors)
        if notices:
            params["up_note"] = "；".join(notices)
        if len(pending) > MAX_FILES_PER_BATCH:
            params["up_note"] = (params.get("up_note", "") + f"；一次最多 {MAX_FILES_PER_BATCH} 个文件").strip("；")
    params["ok"] = f"发文「{title}」已登记。"
    return _back(f"/issued/{row.id}", **params)


def _receipt_rows(row: IssuedDoc, db: Session) -> tuple[list[dict], int, int]:
    """汇总每个接收科室的接收状态 + 催收留痕（2026-12-09）。

    接收状态取自 IssuedDoc 的两列：receive_list=应接收、received_list=已接收；
    催收次数/时间取自审计日志里 entity=issued、action=urge、detail=科室名 的记录，
    不新增表、不加列，老库零迁移即可用。返回 (明细, 已接收数, 应接收数)。
    """
    received = set(row.received_list)
    logs = (
        db.query(OpLog)
        .filter(OpLog.entity == "issued", OpLog.entity_id == row.id, OpLog.action == "urge")
        .order_by(OpLog.created_at.asc())
        .all()
    )
    urge: dict[str, dict] = {}
    for log in logs:
        dept = (log.detail or "").strip()
        if not dept:
            continue
        item = urge.setdefault(dept, {"count": 0, "last_at": None, "by": ""})
        item["count"] += 1
        item["last_at"] = log.created_at
        item["by"] = log.operator or ""
    rows = []
    for dept in row.receive_list:
        item = urge.get(dept, {})
        rows.append({
            "dept": dept,
            "received": dept in received,
            "urge_count": item.get("count", 0),
            "last_urge_at": item.get("last_at"),
            "urge_by": item.get("by", ""),
        })
    return rows, sum(1 for r in rows if r["received"]), len(rows)


@router.get("/{iid}")
def issued_detail(
    request: Request,
    iid: int,
    db: Session = Depends(get_db),
):
    row = db.get(IssuedDoc, iid)
    user = request.state.user or {}
    if not row or not _can_view(row, user, db):
        return _back("/issued", err="发文不存在或无权查看。")
    receipts, recv_done, recv_total = _receipt_rows(row, db)
    can_manage = isvc.is_manager(user) or (row.issuer_dept == isvc.user_dept(user))
    return templates.TemplateResponse(request, "issued/detail.html", {
        "row": row,
        "files": row.files,
        "files_size": row.files_size,
        "files_size_human": doc_archive.human_size(row.files_size),
        "receive_list": row.receive_list,
        "receipts": receipts,
        "recv_done": recv_done,
        "recv_total": recv_total,
        "can_edit": can_manage,
        "can_urge": can_manage,
        "err": request.query_params.get("err", ""),
        "ok": request.query_params.get("ok", ""),
    })


@router.post("/{iid}/urge")
def issued_urge(
    request: Request,
    iid: int,
    dept: str = Form(""),
    db: Session = Depends(get_db),
):
    """催收某个还没接收的科室（2026-12-09）。

    只有发文科室人员 / 管理员可催；已接收的科室不重复催。每次催收写一条
    action='urge' 的审计日志（detail 存科室名，供详情页统计次数与最近时间），
    与顶部「待接收」提醒同源：催了不会自动改成已接收，仍要对方导入事件才算。
    """
    row = db.get(IssuedDoc, iid)
    user = request.state.user or {}
    if not row or not _can_view(row, user, db):
        return _back("/issued", err="发文不存在或无权查看。")
    if not (isvc.is_manager(user) or row.issuer_dept == isvc.user_dept(user)):
        return _back(f"/issued/{iid}", err="只有发文科室或管理员可以催收接收科室。")
    dept = (dept or "").strip()
    if dept not in row.receive_list:
        return _back(f"/issued/{iid}", err="催收对象不在接收科室名单里。")
    if dept in row.received_list:
        return _back(f"/issued/{iid}", err="该科室已接收，无需催收。")
    count = (
        db.query(OpLog)
        .filter(OpLog.entity == "issued", OpLog.entity_id == iid,
                OpLog.action == "urge", OpLog.detail == dept)
        .count() + 1
    )
    oplog.log(db, entity="issued", entity_id=iid, entity_label=row.title,
              action="urge", summary=f"催收「{dept}」接收发文「{row.title}」",
              detail=dept, operator=_username(user))
    db.commit()
    return _back(f"/issued/{iid}", ok=f"已催收「{dept}」（第 {count} 次）。")


@router.get("/{iid}/edit")
def issued_edit_form(request: Request, iid: int, db: Session = Depends(get_db)):
    row = db.get(IssuedDoc, iid)
    user = request.state.user or {}
    if not row:
        return _back("/issued", err="发文不存在。")
    if not (isvc.is_manager(user) or row.issuer_dept == isvc.user_dept(user)):
        return _back("/issued", err="只能修改本科室发出的文件。")
    depts = [d.name for d in db.query(Department).filter_by(active=True).order_by(Department.sort).all()]
    return templates.TemplateResponse(request, "issued/form.html", {
        "row": row,
        "today_str": date.today().isoformat(),
        "depts": depts,
        "default_issuer": row.issuer_dept,
        "max_upload_mb": MAX_UPLOAD_MB,
    })


@router.post("/{iid}/edit")
async def issued_edit(
    request: Request,
    iid: int,
    title: str = Form(""),
    doc_no: str = Form(""),
    issuer_dept: str = Form(""),
    receive_depts: list[str] = Form([]),
    issue_date: str = Form(""),
    deadline: str = Form(""),
    secrecy: str = Form("内部"),
    urgency: str = Form("普通"),
    importance: str = Form("一般"),
    summary: str = Form(""),
    remark: str = Form(""),
    category: str = Form("original"),
    files: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    row = db.get(IssuedDoc, iid)
    user = request.state.user or {}
    if not row:
        return _back("/issued", err="发文不存在。")
    if not (isvc.is_manager(user) or row.issuer_dept == isvc.user_dept(user)):
        return _back("/issued", err="只能修改本科室发出的文件。")
    if not (title or "").strip():
        return _back(f"/issued/{iid}/edit", err="发文标题不能为空。")
    receives = [d.strip() for d in receive_depts if d and d.strip()]
    if not receives:
        return _back(f"/issued/{iid}/edit", err="请至少选择一个接收科室。")
    row.title = title.strip()
    row.doc_no = (doc_no or "").strip()
    if isvc.is_manager(user):
        row.issuer_dept = (issuer_dept or "").strip() or row.issuer_dept
    row.receive_depts = ",".join(receives)
    row.issue_date = _as_date(issue_date) or row.issue_date
    row.deadline = _as_date(deadline)
    row.secrecy = (secrecy or "").strip() or "内部"
    row.urgency = (urgency or "").strip() or "普通"
    row.importance = importance if importance in IMPORTANCE_LEVELS else "一般"
    row.summary = (summary or "").strip()
    row.remark = (remark or "").strip()
    oplog.log(db, entity="issued", entity_id=row.id, entity_label=row.title,
              action="update", summary=f"修改发文「{row.title}」",
              operator=_username(user))
    db.commit()

    pending = _real_uploads(files)
    if pending:
        for f in pending[:MAX_FILES_PER_BATCH]:
            try:
                rec = await isvc.save_upload(
                    db, row, f,
                    category=category if category in ("original", "attachment", "evidence") else "original",
                    uploader=_username(user),
                )
                db.flush()
            except Exception as exc:
                return _back(f"/issued/{iid}", err=f"附件「{f.filename}」失败：{exc}")
        db.commit()
    return _back(f"/issued/{iid}", ok="发文已保存。")


@router.post("/{iid}/delete")
def issued_delete(request: Request, iid: int, db: Session = Depends(get_db)):
    row = db.get(IssuedDoc, iid)
    user = request.state.user or {}
    if not row:
        return _back("/issued", err="发文不存在。")
    if not (isvc.is_manager(user) or row.issuer_dept == isvc.user_dept(user)):
        return _back("/issued", err="只能删除本科室发出的文件。")
    # 删库记录 + 删磁盘文件；级联会处理 issued_files 记录，但磁盘要手动清
    for f in list(row.files):
        isvc.delete_stored(f)
    oplog.log(db, entity="issued", entity_id=row.id, entity_label=row.title,
              action="delete", summary=f"删除发文「{row.title}」",
              operator=_username(user))
    db.delete(row)
    db.commit()
    return _back("/issued", ok="发文已删除。")


@router.get("/{iid}/files/{fid}")
def issued_file_get(iid: int, fid: int, mode: str = "download", db: Session = Depends(get_db)):
    rec = db.get(IssuedFile, fid)
    if not rec or rec.issued_id != iid:
        return RedirectResponse("/issued", status_code=303)
    path = isvc.abs_path(rec)
    if not path.exists():
        return _back(f"/issued/{iid}", err=f"文件「{rec.name}」在磁盘上找不到。")
    inline = mode == "inline" and rec.ext.lower() in INLINE_EXTS
    return FileResponse(
        path,
        media_type=rec.content_type or doc_archive.guess_mime(rec.name),
        filename=rec.name,
        content_disposition_type="inline" if inline else "attachment",
    )


@router.get("/{iid}/files.zip")
def issued_files_zip(iid: int, db: Session = Depends(get_db)):
    """整份发文档案打包下载。"""
    from io import BytesIO
    import zipfile

    row = db.get(IssuedDoc, iid)
    if not row or not row.files:
        return RedirectResponse("/issued", status_code=303)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in row.files:
            p = isvc.abs_path(f)
            if p.exists():
                zf.write(p, arcname=f.name)
    buf.seek(0)
    filename = f"发文_{row.doc_no or row.id}_{row.title[:20]}.zip"
    return StreamingResponse(
        buf, media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )
