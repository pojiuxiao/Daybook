"""发文模块服务：科室授权判定 + 发文附件落盘 + 导入事件时复制附件。

设计要点：
1. 发文附件独立存 archive/issued/<年>/issued<ID>/，与事件档案分开，互不干扰。
2. 授权判定统一走这里：admin/privileged 全放行；普通用户按 users.dept
   → departments.can_issue 查，宁可少放行不可越权。
3. 来文导入时把发文附件**复制**（不是移动）到事件档案，发文原件仍在。
"""

from __future__ import annotations

import shutil
import uuid
from datetime import date
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy.orm import Session

from app.config import ARCHIVE_DIR, ISSUED_ARCHIVE_SUBDIR
from app.models import Department, DocFile, IncomingDoc, IssuedDoc, IssuedFile
from app.services import archive


class IssuedError(Exception):
    """发文模块的可预期错误，路由层捕获回显。"""


# ---------------------------------------------------------------- 授权


def can_user_issue(user, db: Session) -> bool:
    """该用户能否发文：管理员/特权全放行，普通用户看本科室 can_issue。"""
    if not user:
        return False
    role = user.get("role") if isinstance(user, dict) else getattr(user, "role", "")
    if role in ("admin", "privileged"):
        return True
    dept = (user.get("dept") if isinstance(user, dict) else getattr(user, "dept", "")) or ""
    dept = str(dept).strip()
    if not dept:
        return False
    row = db.query(Department).filter(Department.name == dept).first()
    return bool(row and row.active and row.can_issue)


def user_dept(user) -> str:
    if not user:
        return ""
    return str((user.get("dept") if isinstance(user, dict) else getattr(user, "dept", "")) or "").strip()


def is_manager(user) -> bool:
    role = user.get("role") if isinstance(user, dict) else getattr(user, "role", "")
    return role in ("admin", "privileged")


# ---------------------------------------------------------------- 路径


def issued_dir(issued: IssuedDoc) -> Path:
    year = issued.issue_date.year if issued.issue_date else date.today().year
    return ARCHIVE_DIR / ISSUED_ARCHIVE_SUBDIR / str(year) / f"issued{issued.id}"


def abs_path(rec: IssuedFile) -> Path:
    return ARCHIVE_DIR / rec.stored_path


# ---------------------------------------------------------------- 落盘


async def save_upload(
    db: Session,
    issued: IssuedDoc,
    upload: UploadFile,
    category: str = "original",
    uploader: str = "",
) -> IssuedFile:
    """把一个上传文件存进发文档案目录，写一条 IssuedFile 记录。"""
    name = archive.safe_name(upload.filename or "未命名文件")
    final, size, checksum = await archive._write_upload(upload, issued_dir(issued), name)
    rec = IssuedFile(
        issued_id=issued.id,
        name=name,
        stored_path=final.relative_to(ARCHIVE_DIR).as_posix(),
        ext=archive.ext_of(name),
        size=size,
        category=category if category in ("original", "attachment", "evidence") else "original",
        content_type=archive.guess_mime(name),
        checksum=checksum,
        uploader=uploader,
    )
    db.add(rec)
    return rec


def delete_stored(rec: IssuedFile) -> None:
    p = abs_path(rec)
    if p.exists():
        p.unlink(missing_ok=True)


# ---------------------------------------------------------------- 导入事件


def copy_files_to_doc(db: Session, issued: IssuedDoc, doc: IncomingDoc, uploader: str = "") -> int:
    """把发文的所有附件复制到事件档案，返回成功复制的个数。

    用 shutil.copy2 保留原文件；文件名加 uuid 前缀避免与事件已有附件重名。
    跳过已存在内容完全相同的文件（按 md5 比）。
    """
    from app.services import archive as doc_archive

    target_dir = doc_archive.doc_dir(doc)
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for f in issued.files:
        src = abs_path(f)
        if not src.exists():
            continue
        # 同内容跳过（事件档案里已有同 md5）
        if doc_archive.duplicate_of(db, doc.id, f.checksum):
            continue
        uid = uuid.uuid4().hex[:8]
        final = target_dir / f"{uid}_{f.name}"
        shutil.copy2(src, final)
        db.add(
            DocFile(
                doc_id=doc.id,
                name=f.name,
                stored_path=final.relative_to(ARCHIVE_DIR).as_posix(),
                ext=f.ext,
                size=f.size,
                category=f.category,
                content_type=f.content_type,
                checksum=f.checksum,
                note=f"自发文「{issued.title}」导入",
                uploader=uploader,
            )
        )
        copied += 1
    db.flush()
    return copied


def mark_received(row: IssuedDoc, dept: str) -> bool:
    """给一条发文登记「某科室已接收」（即已一键导入生成事件）。幂等。

    只追加科室名，不改原来的 receive_depts；一个发文可有多个接收科室，
    各科室分别导入，互不影响提醒。
    """
    dept = (dept or "").strip()
    if not dept or not row:
        return False
    already = row.received_list
    if dept in already:
        return False
    row.received_depts = ",".join(already + [dept])
    return True


def pending_receipts(db: Session, user) -> list[IssuedDoc]:
    """当前用户关心的「未接收来文」：已发给自己科室、但本科室还没导入的发文。

    - 普通用户：只看自己科室的待接收，避免看到别科室的来文。
    - 管理员/特权用户且绑定了科室：同样只看本科室，跟页面上的来文列表口径一致。
    - 管理员/特权用户未绑定科室：看全部发文里尚未被任何接收科室导入的，便于代管。
    """
    rows = visible_issued(db, user)
    dept = user_dept(user)
    if dept:
        return [
            r for r in rows
            if dept in r.receive_list and dept not in r.received_list
        ]
    if is_manager(user):
        return [
            r for r in rows
            if any(d not in r.received_list for d in r.receive_list)
        ]
    return []


def visible_issued(db: Session, user) -> list[IssuedDoc]:
    """当前用户可「接收」的发文列表：管理员全部；普通用户收件科室含其科室。"""
    from sqlalchemy import or_

    q = db.query(IssuedDoc)
    if is_manager(user):
        return q.order_by(IssuedDoc.issue_date.desc().nullslast(), IssuedDoc.id.desc()).all()
    dept = user_dept(user)
    if not dept:
        return []
    # 逗号分隔的 receive_depts：用 like 精确匹配分段，避免「信息科」误命中「信息科中心」
    like = f"%{dept}%"
    rows = q.filter(IssuedDoc.receive_depts.like(like)).all()
    return [
        r for r in rows
        if dept in r.receive_list
    ]
