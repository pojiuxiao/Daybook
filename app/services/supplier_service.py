"""供应商管理服务：文件存档、派单校验闸、状态机、编号与统计。

口径（2026-12-22 大杨拍板）：
    嵌进任务管理系统 / 院内全代办 / 保密协议一人一份+扫描件 / 派单挂在任务下。
    派单闸：供应商合作中且资质未过期 ＋ 服务人员在职且属于该供应商 ＋ 该人 NDA 有效。
    临期（30 天内）只提醒不拦截，过期/未签一律拦下。
"""

from __future__ import annotations

from datetime import date, datetime
from io import BytesIO
from pathlib import Path
import time
import zipfile

from fastapi import UploadFile
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import ARCHIVE_DIR, SUPPLIER_ARCHIVE_SUBDIR
from app.models import (
    Dispatch,
    DispatchLog,
    DocFile,
    IncomingDoc,
    Supplier,
    SupplierFile,
    SupplierNda,
    SupplierStaff,
    Task,
    TaskAttachment,
    TaskFile,
    TaskLog,
    _as_date,
)
from app.services import archive, oplog, task_service

STAFF_FILE_CATEGORIES = ("license", "qualification", "quote", "contract", "other")
NDA_TITLE_DEFAULT = "个人信息与诊疗数据保密协议"

# 派单状态机（封闭流转；作废必填理由，已验收/已作废为终态）
DISPATCH_TRANSITIONS = {
    "pending": ("accepted", "void"),
    "accepted": ("working", "void"),
    "working": ("accepting", "void"),
    "accepting": ("done", "void"),
    "done": (),
    "void": (),
}

ACTION_TO_STATUS = {
    "accept": "accepted",
    "start": "working",
    "submit": "accepting",
    "finish": "done",
    "void": "void",
}


# ---------------------------------------------------------------- 小工具

def user_name(user) -> str:
    if not user:
        return ""
    if isinstance(user, dict):
        return str(user.get("staff_name") or user.get("display_name") or user.get("username") or "")
    return str(getattr(user, "staff_name", "") or getattr(user, "display_name", "")
               or getattr(user, "username", "") or "")


def as_date(v) -> date | None:
    return _as_date(v)


def parse_date(s: str | None) -> date | None:
    return _as_date((s or "").strip())


def parse_dt(s: str | None) -> datetime | None:
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:16] if len(s) >= 16 else s, fmt)
        except ValueError:
            continue
    return None


def supplier_dir(supplier: Supplier) -> Path:
    return ARCHIVE_DIR / SUPPLIER_ARCHIVE_SUBDIR / f"supplier{supplier.id}"


def nda_dir(supplier: Supplier) -> Path:
    return supplier_dir(supplier) / "ndas"


def abs_path(stored_path: str) -> Path:
    return ARCHIVE_DIR / stored_path


async def save_upload(
    target_dir: Path, upload: UploadFile, uploader: str = ""
) -> dict:
    """把上传文件落盘，返回写库所需字段字典。异常由调用方捕获展示。"""
    name = archive.safe_name(upload.filename or "未命名文件")
    final, size, checksum = await archive._write_upload(upload, target_dir, name)
    return {
        "name": name,
        "stored_path": final.relative_to(ARCHIVE_DIR).as_posix(),
        "ext": archive.ext_of(name),
        "size": size,
        "content_type": archive.guess_mime(name),
        "checksum": checksum,
        "uploader": uploader,
    }


def next_code(db: Session, model, prefix: str, digits: int = 4) -> str:
    """按年月生成流水号：PD-2026-0001 / NDA-2026-001。"""
    ym = date.today().strftime("%Y-%m")
    like = f"{prefix}-{ym}-%"
    col = getattr(model, "code")
    rows = db.query(col).filter(col.like(like)).all()
    max_n = 0
    for (code,) in rows:
        tail = str(code or "").rsplit("-", 1)[-1]
        if tail.isdigit():
            max_n = max(max_n, int(tail))
    return f"{prefix}-{ym}-{str(max_n + 1).zfill(digits)}"


# ---------------------------------------------------------------- 派单校验闸

def latest_nda(db: Session, staff_id: int) -> SupplierNda | None:
    """某人最近一份未作废的保密协议（优先到期日靠后的，再看 id）。"""
    if not staff_id:
        return None
    return (
        db.query(SupplierNda)
        .filter(SupplierNda.staff_id == staff_id, SupplierNda.status != "void")
        .order_by(SupplierNda.expires_on.desc(), SupplierNda.id.desc())
        .first()
    )


def dispatch_gate(db: Session, supplier_id: int, staff_id: int) -> tuple[bool, str, SupplierNda | None]:
    """生成派单前的合规校验。返回 (是否放行, 拦截原因/提醒, 命中的协议)。"""
    sup = db.get(Supplier, supplier_id)
    if not sup:
        return False, "请选择供应商。", None
    if sup.status != "active":
        return False, f"供应商「{sup.name}」当前为「{sup.status_label}」，只有「合作中」才能派单。", None
    if sup.qual_state == "expired":
        return False, f"供应商「{sup.name}」的资质已过期，请先更新资质有效期。", None

    staff = db.get(SupplierStaff, staff_id)
    if not staff:
        return False, "请选择现场服务人员。", None
    if staff.status != "active":
        return False, f"服务人员「{staff.name}」已停用，不能派单。", None
    if staff.supplier_id != sup.id:
        return False, f"服务人员「{staff.name}」不属于「{sup.name}」，请重新选择。", None

    nda = latest_nda(db, staff_id)
    if not nda or nda.state in ("pending", "void"):
        return False, f"「{staff.name}」尚未签署有效保密协议，请先建档并上传签章扫描件。", nda
    if nda.state == "expired":
        return False, f"「{staff.name}」的保密协议已过期（{nda.expires_on}），请先续签。", nda
    if nda.supplier_id != sup.id:
        return False, f"「{staff.name}」的保密协议归属其他供应商，请重新签署本协议。", nda
    return True, "", nda


# ---------------------------------------------------------------- 派单流转

def log_dispatch(db: Session, dispatch_id: int, action: str, operator: str, note: str = "") -> None:
    db.add(DispatchLog(dispatch_id=dispatch_id, action=action, operator=operator, note=note.strip()))


def apply_action(
    db: Session, dispatch: Dispatch, action: str, operator: str, note: str = ""
) -> tuple[bool, str]:
    """推进派单状态。验收/作废同步写任务办理痕迹（TaskLog）。不 commit，由路由提交。"""
    to = ACTION_TO_STATUS.get(action)
    if not to:
        return False, "未知操作。"
    if to not in DISPATCH_TRANSITIONS.get(dispatch.status, ()):
        return False, f"当前「{dispatch.status_label}」不能执行该操作。"
    if action == "void" and not note.strip():
        return False, "作废派单必须填写理由。"

    now = datetime.now()
    dispatch.status = to
    if action == "accept":
        dispatch.accepted_at = now
    elif action == "finish":
        dispatch.finished_at = now
        dispatch.accept_note = note.strip()
    elif action == "void":
        dispatch.void_reason = note.strip()

    log_dispatch(db, dispatch.id, action, operator, note)

    # 关键闭环：生成/验收/作废都往院内任务的办理记录里回写一条，
    # 这样任务详情单、打印稿、台账口径都能看到供应商服务痕迹。
    if action in ("finish", "void"):
        sup = db.get(Supplier, dispatch.supplier_id)
        staff = db.get(SupplierStaff, dispatch.staff_id)
        what = "验收通过" if action == "finish" else f"作废（{note.strip()}）"
        content = (
            f"供应商派单 {dispatch.code}：{sup.name if sup else ''}"
            f"{' / ' + staff.name if staff else ''} {what}"
            + (f"；{note.strip()}" if action == "finish" and note.strip() else "")
        )
        db.add(TaskLog(task_id=dispatch.task_id, action="progress", content=content, operator=operator))
    oplog.log(
        db, entity="dispatch", entity_id=dispatch.id, entity_label=dispatch.code,
        action=action, summary=f"派单 {dispatch.code} 状态变更为「{dispatch.status_label}」",
        operator=operator,
    )
    return True, ""


def pending_task_dispatches(db: Session, task_id: int) -> list[str]:
    """某任务下尚未验收处理的有效派单号（done / void 视为已处理）。"""
    return [
        r[0] for r in db.query(Dispatch.code)
        .filter(Dispatch.task_id == task_id, Dispatch.status.notin_(("done", "void")))
        .order_by(Dispatch.id).all()
    ]


def auto_start_task_on_dispatch(
    db: Session, task: Task, dispatch_code: str, operator: str
) -> bool:
    """生成派单时，未开始的任务自动转为进行中并留痕；返回是否发生流转。

    不 commit，由路由统一提交（change_status 内部会 commit）。
    """
    if task.status != "not_started":
        return False
    from app.services import task_service

    task_service.change_status(
        db,
        task,
        "doing",
        operator=operator,
        note=f"生成供应商派单 {dispatch_code}，自动开始办理",
        action="dispatch",
    )
    return True


# ---------------------------------------------------------------- 统计

def overview(db: Session) -> dict:
    sups = db.query(Supplier).all()
    ndas = db.query(SupplierNda).all()
    dispatches = db.query(Dispatch).all()
    return {
        "suppliers": len(sups),
        "active": sum(1 for s in sups if s.status == "active"),
        "pending": sum(1 for s in sups if s.status == "pending"),
        "qual_soon": sum(1 for s in sups if s.qual_state in ("soon", "expired")),
        "staffs": db.query(func.count(SupplierStaff.id)).scalar() or 0,
        "nda_soon": sum(1 for n in ndas if n.state in ("soon", "expired", "pending")),
        "open_dispatches": sum(1 for d in dispatches if d.status not in ("done", "void")),
    }


# ---------------------------------------------------------------- 电子派单与附件打包


def _archive_file(stored_path: str) -> Path | None:
    """只放行落在 ARCHIVE_DIR 内的真实文件，防路径穿越。"""
    try:
        p = (ARCHIVE_DIR / (stored_path or "")).resolve()
        p.relative_to(ARCHIVE_DIR.resolve())
    except (ValueError, OSError):
        return None
    return p if p.is_file() else None


def dispatch_attachments(db: Session, row: Dispatch, viewer: dict | None = None) -> list[tuple[str, str, Path]]:
    """收集派单随单材料：来源任务佐证 + 关联事件材料（不含协议/资质）。

    返回 [(类别, zip 内路径, 磁盘路径)]。关联事件按 can_view_doc 过滤私密事件。
    """
    items: list[tuple[str, str, Path]] = []

    def add(cat: str, folder: str, name: str, stored: str) -> None:
        p = _archive_file(stored)
        if not p:
            return
        arc = f"{folder}/{archive.safe_name(name or p.name)}" if folder else archive.safe_name(name or p.name)
        items.append((cat, arc, p))

    # 1) 来源任务的佐证附件（按材料项建子目录）
    task = db.get(Task, row.task_id)
    if task:
        att_names = {a.id: a.name for a in db.query(TaskAttachment).all()}
        for f in db.query(TaskFile).filter(TaskFile.task_id == task.id).order_by(TaskFile.id).all():
            sub = "01_任务佐证"
            if f.attachment_id and att_names.get(f.attachment_id):
                sub += "/" + archive.safe_name(att_names[f.attachment_id])
            add("任务佐证", sub, f.name, f.stored_path)

        # 2) 该任务关联事件的材料附件（私密事件按可见性过滤）
        if task.doc_id:
            doc = db.get(IncomingDoc, task.doc_id)
            if doc and task_service.can_view_doc(viewer, doc):
                sub = "02_相关事件材料"
                if getattr(doc, "doc_no", None):
                    sub += "_" + archive.safe_name(doc.doc_no)
                for f in db.query(DocFile).filter(DocFile.doc_id == doc.id).order_by(DocFile.id).all():
                    add("事件材料", sub, f.name, f.stored_path)
    return items


def dispatch_bundle(row: Dispatch, electronic_html: str,
                    items: list[tuple[str, str, Path]]) -> tuple[BytesIO, str]:
    """把电子派单 HTML 与随单附件打成 zip。返回 (字节流, 建议文件名)。"""
    buf = BytesIO()
    e_name = archive.safe_name(f"电子派单_{row.code or row.id}.html")
    lines = [
        "=" * 56,
        f"供应商服务派单材料包　{row.code}",
        "=" * 56,
        f"派单编号：{row.code}",
        f"派单状态：{row.status_label}",
        f"派单人：{row.assigned_by or '—'}　派单时间：{row.assigned_at or '—'}",
        f"打包时间：{datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"0. {e_name}　（离线单文件，双击可打开并打印/另存 PDF）",
    ]
    for i, (cat, arc, _) in enumerate(items, 1):
        lines.append(f"{i}. [{cat}] {arc}")
    lines.append("")

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("_派单材料清单.txt", "\n".join(lines))
        zf.writestr(e_name, electronic_html.encode("utf-8"))
        used: set[str] = set()
        for _cat, arc, path in items:
            name = arc
            n = 1
            while name in used:
                folder, sep, base = arc.rpartition("/")
                stem, dot, ext = base.rpartition(".")
                alt = f"{stem}({n}){dot}{ext}" if dot else f"{base}({n})"
                name = f"{folder}/{alt}" if sep else alt
                n += 1
            used.add(name)
            zf.write(path, arcname=name)

    buf.seek(0)
    stamp = time.strftime("%Y%m%d_%H%M")
    return buf, archive.safe_name(f"派单包_{row.code or row.id}_{stamp}.zip")
