"""档案库 —— 全库检索事件原件、附件与办理佐证。

事件登记页管"这一份文件办得怎么样"，档案库管"东西存在哪、还在不在"。
"""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.auth import require_module
from app.database import get_db
from app.models import DocFile, IncomingDoc
from app.qparams import qint
from app.services import archive
from app.templating import templates

router = APIRouter(tags=["archive"], dependencies=[Depends(require_module("archive"))])

KINDS = {
    "image": ("图片", [".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic"]),
    "pdf": ("PDF", [".pdf", ".ofd"]),
    "word": ("Word", [".doc", ".docx", ".wps", ".rtf"]),
    "sheet": ("表格", [".xls", ".xlsx", ".et", ".csv", ".tsv"]),
    "ppt": ("演示", [".ppt", ".pptx", ".dps"]),
    "zip": ("压缩包", [".zip", ".rar", ".7z"]),
}


@router.get("/archive")
def archive_home(
    request: Request,
    db: Session = Depends(get_db),
    kw: str = "",
    year: str = "",
    category: str = "",
    kind: str = "",
    doc_id: str = "",
    order: str = "new",
):
    q = db.query(DocFile, IncomingDoc).join(IncomingDoc, DocFile.doc_id == IncomingDoc.id)

    doc_id_n = qint(doc_id)
    year_n = qint(year)
    if doc_id_n:
        q = q.filter(DocFile.doc_id == doc_id)
    if kw:
        like = f"%{kw}%"
        q = q.filter(
            or_(
                DocFile.name.like(like),
                DocFile.note.like(like),
                IncomingDoc.title.like(like),
                IncomingDoc.doc_no.like(like),
                IncomingDoc.source_org.like(like),
                IncomingDoc.summary.like(like),
            )
        )
    if year_n:
        q = q.filter(
            IncomingDoc.received_date >= date(year_n, 1, 1),
            IncomingDoc.received_date <= date(year_n, 12, 31),
        )
    if category:
        q = q.filter(DocFile.category == category)
    if kind and kind in KINDS:
        q = q.filter(DocFile.ext.in_(KINDS[kind][1]))

    if order == "big":
        q = q.order_by(DocFile.size.desc())
    elif order == "name":
        q = q.order_by(DocFile.name.asc())
    elif order == "doc":
        q = q.order_by(IncomingDoc.received_date.desc().nullslast(), DocFile.doc_id, DocFile.id)
    else:
        q = q.order_by(DocFile.id.desc())

    rows = q.all()
    stats = archive.archive_stats(db)

    # 还有哪些事件一个字都没挂
    with_files = {r[0] for r in db.query(DocFile.doc_id).distinct().all()}
    empty_docs = [
        d
        for d in db.query(IncomingDoc).order_by(IncomingDoc.received_date.desc().nullslast()).all()
        if d.id not in with_files
    ]

    years = sorted(
        {
            d.received_date.year
            for d in db.query(IncomingDoc).all()
            if d.received_date
        },
        reverse=True,
    ) or [date.today().year]

    return templates.TemplateResponse(
        request,
        "archive.html",
        {
            "rows": rows,
            "stats": stats,
            "empty_docs": empty_docs,
            "years": years,
            "kinds": KINDS,
            "categories": [
                ("original", "事件原件"), ("attachment", "事件附件"), ("evidence", "办理佐证")
            ],
            "filters": {
                "kw": kw, "year": year, "category": category,
                "kind": kind, "order": order, "doc_id": doc_id,
            },
        },
    )


@router.get("/archive/{fid}")
def archive_file(fid: int, mode: str = "download", db: Session = Depends(get_db)):
    """档案库直接读原文件。"""
    rec = db.get(DocFile, fid)
    if not rec:
        return RedirectResponse("/archive", status_code=303)

    path = archive.abs_path(rec)
    if not path.exists():
        return RedirectResponse(
            "/archive?err=" + quote(f"文件「{rec.name}」在磁盘上找不到，可能已被移动或删除。"),
            status_code=303,
        )

    inline = mode == "inline" and rec.is_previewable
    return FileResponse(
        path,
        media_type=rec.content_type or archive.guess_mime(rec.name),
        filename=rec.name,
        content_disposition_type="inline" if inline else "attachment",
    )
