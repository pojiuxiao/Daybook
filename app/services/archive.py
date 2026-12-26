"""事件文件的存档服务。

设计取舍：
1. **文件落盘，库里只存相对路径**。数据库和文件放在同一个 data/ 目录下，
   整个目录拷到别的机器照样能打开档案 —— 这是"独立部署"的底线。
2. **目录按 年/事件 分层**：`data/archive/docs/2026/doc12/`，
   用资源管理器翻也能看懂，不依赖本系统。
3. **每个事件目录里写一份 `_事件档案目录.txt`**，写明文号、标题、文件清单。
   这样哪怕以后不用这套程序了，翻文件夹也知道这堆扫描件是干什么的。
4. 落盘前先做扩展名与大小校验，写到 `.part` 临时文件再改名，避免半截文件。
"""

from __future__ import annotations

import hashlib
import re
import time
import uuid
import zipfile
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy.orm import Session

from app.config import (
    ALLOWED_EXTS,
    ARCHIVE_DIR,
    DOC_ARCHIVE_SUBDIR,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_MB,
    MIME_TYPES,
    TASK_ARCHIVE_SUBDIR,
)
from app.models import DocFile, IncomingDoc, Task, TaskFile

CHUNK = 1024 * 1024  # 1MB

# Windows 下不允许出现在文件名里的字符
_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_SPACES = re.compile(r"\s+")


class ArchiveError(Exception):
    """存档过程中的可预期错误，路由层捕获后回显给用户。"""


# ---------------------------------------------------------------- 路径与命名


def doc_dir(doc: IncomingDoc) -> Path:
    """某份事件的存档目录：archive/docs/<年>/doc<ID>/"""
    year = doc.received_date.year if doc.received_date else date.today().year
    return ARCHIVE_DIR / DOC_ARCHIVE_SUBDIR / str(year) / f"doc{doc.id}"


def safe_name(raw: str) -> str:
    """把用户上传的文件名洗成一个安全的、保留中文的文件名。"""
    name = (raw or "").strip().replace("\\", "/").split("/")[-1]
    name = _ILLEGAL.sub("_", name)
    name = _SPACES.sub(" ", name).strip(" .")
    if not name:
        name = "未命名文件"
    # 保留扩展名的前提下截断，避免超长文件名把目录撑爆
    stem, dot, ext = name.rpartition(".")
    if dot and len(stem) > 80:
        name = stem[:80] + "." + ext
    elif not dot and len(name) > 80:
        name = name[:80]
    return name


def ext_of(name: str) -> str:
    return Path(name).suffix.lower()


def validate(upload_name: str, size: int) -> str:
    """校验扩展名与大小，返回规范化后的文件名。"""
    name = safe_name(upload_name)
    ext = ext_of(name)
    if not ext:
        raise ArchiveError(f"「{name}」没有扩展名，无法识别文件类型，请先补上扩展名。")
    if ext not in ALLOWED_EXTS:
        raise ArchiveError(
            f"「{name}」的类型 {ext} 不在允许范围内。"
            f"支持：{'、'.join(sorted(ALLOWED_EXTS))}"
        )
    if size > MAX_UPLOAD_BYTES:
        raise ArchiveError(f"「{name}」体积 {human_size(size)}，超过单文件上限 {MAX_UPLOAD_MB}MB。")
    if size == 0:
        raise ArchiveError(f"「{name}」是空文件，未存档。")
    return name


def human_size(n: int | None) -> str:
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} GB"


def abs_path(rec: DocFile) -> Path:
    return ARCHIVE_DIR / rec.stored_path


def guess_mime(name: str) -> str:
    return MIME_TYPES.get(ext_of(name), "application/octet-stream")


# ---------------------------------------------------------------- 落盘


async def _write_upload(upload: UploadFile, target_dir: Path, name: str) -> tuple[Path, int, str]:
    """把上传流落盘：写 .part → 校验 → 改名。

    返回 (最终路径, 字节数, md5)。事件存档与任务佐证共用这一段，
    保证"断电不留半截文件""空文件/超限拦截"两边行为一致。
    """
    target_dir.mkdir(parents=True, exist_ok=True)

    uid = uuid.uuid4().hex[:8]
    tmp = target_dir / f".{uid}.part"
    final = target_dir / f"{uid}_{name}"

    size = 0
    md5 = hashlib.md5()
    try:
        with tmp.open("wb") as fh:
            while True:
                chunk = await upload.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise ArchiveError(
                        f"「{name}」超过单文件上限 {MAX_UPLOAD_MB}MB，已中断存档。"
                    )
                md5.update(chunk)
                fh.write(chunk)

        validate(name, size)  # 拿到真实大小后再验一次
        tmp.replace(final)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()

    return final, size, md5.hexdigest()


async def save_upload(
    db: Session,
    doc: IncomingDoc,
    upload: UploadFile,
    category: str = "original",
    note: str = "",
    uploader: str = "",
) -> DocFile:
    """把一个上传文件存进事件的档案目录，并写一条 DocFile 记录。"""
    name = safe_name(upload.filename or "未命名文件")
    final, size, checksum = await _write_upload(upload, doc_dir(doc), name)

    rec = DocFile(
        doc_id=doc.id,
        name=name,
        stored_path=final.relative_to(ARCHIVE_DIR).as_posix(),
        ext=ext_of(name),
        size=size,
        category=category,
        content_type=guess_mime(name),
        checksum=checksum,
        note=note.strip(),
        uploader=uploader.strip(),
        uploaded_at=datetime.now(),
    )
    db.add(rec)
    return rec


def delete_stored(rec: DocFile) -> None:
    """删除磁盘上的文件（数据库记录由调用方负责）。"""
    p = abs_path(rec)
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


def delete_all_files(doc: IncomingDoc) -> None:
    """删除一份事件的全部存档文件及其目录。"""
    d = doc_dir(doc)
    for rec in list(doc.files):
        delete_stored(rec)
    for leftover in (d.glob("*"),):
        for p in leftover:
            try:
                p.unlink()
            except OSError:
                pass
    try:
        d.rmdir()
    except OSError:
        pass


def duplicate_of(
    db: Session, doc_id: int, checksum: str, exclude_id: int | None = None
) -> DocFile | None:
    """同一份事件里是否已经存过一模一样的内容（按 md5 指纹）。

    换个文件名重传同一份扫描件时，靠这个拦住，避免档案里堆重复件。
    """
    if not checksum:
        return None
    q = db.query(DocFile).filter(DocFile.doc_id == doc_id, DocFile.checksum == checksum)
    if exclude_id:
        q = q.filter(DocFile.id != exclude_id)
    return q.first()


# ---------------------------------------------------------------- 档案目录索引


def write_doc_index(db: Session, doc: IncomingDoc) -> None:
    """在存档目录里写一份人能看懂的档案目录，脱离系统也能查档。"""
    d = doc_dir(doc)
    d.mkdir(parents=True, exist_ok=True)

    lines = [
        "=" * 56,
        f"事件档案目录  生成时间：{datetime.now():%Y-%m-%d %H:%M}",
        "=" * 56,
        f"文　　号：{doc.doc_no or '（未填）'}",
        f"事件标题：{doc.title}",
        f"事件单位：{doc.source_org or '（未填）'}",
        f"收文日期：{doc.received_date.isoformat() if doc.received_date else '（未填）'}",
        f"上报时限：{doc.deadline.isoformat() if doc.deadline else '（未填）'}",
        f"密　　级：{doc.secrecy}　　紧急程度：{doc.urgency}",
        f"督办层级：{doc.supervisor or '（未填）'}",
        f"已拆任务：{doc.task_count} 项",
        "",
        "事件要求摘要：",
        doc.summary or "（未填）",
        "",
        "-" * 56,
        f"存档文件清单（共 {doc.file_count} 个）",
        "-" * 56,
    ]

    for i, f in enumerate(doc.files, start=1):
        lines.append(
            f"{i:>3}. [{f.category_label}] {f.name}　"
            f"{f.size_human}　{Path(f.stored_path).name}"
            f"{'　备注：' + f.note if f.note else ''}"
        )
    if not doc.files:
        lines.append("（暂无存档文件）")

    lines += [
        "",
        f"合计占用：{human_size(doc.files_size)}",
        "=" * 56,
        "",
    ]
    (d / "_事件档案目录.txt").write_text("\n".join(lines), encoding="utf-8")

    # 兼容改名前（v0.7.x 之前叫"来文"）生成的旧索引：同名目录里若还留着旧文件，
    # 顺手清掉，避免一个目录里躺着两份说明。只删系统自己生成的这一个固定文件名。
    legacy = d / "_来文档案目录.txt"
    if legacy.exists() and legacy.is_file():
        legacy.unlink()


# ---------------------------------------------------------------- 打包下载


def zip_doc_files(doc: IncomingDoc) -> tuple[BytesIO, str]:
    """把一份事件的全部存档文件打成一个 zip，返回 (字节流, 建议文件名)。"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # 先放一份目录说明，解压第一眼就能看到
        lines = [
            f"文号：{doc.doc_no or '（未填）'}",
            f"标题：{doc.title}",
            f"事件单位：{doc.source_org or '（未填）'}",
            f"收文日期：{doc.received_date.isoformat() if doc.received_date else '（未填）'}",
            f"文件数：{doc.file_count}　合计：{human_size(doc.files_size)}",
            f"打包时间：{datetime.now():%Y-%m-%d %H:%M}",
            "",
            "文件清单：",
        ]
        for i, f in enumerate(doc.files, start=1):
            lines.append(f"{i}. [{f.category_label}] {f.name}（{f.size_human}）")
        zf.writestr("_档案说明.txt", "\n".join(lines))

        used: set[str] = set()
        for f in doc.files:
            p = abs_path(f)
            if not p.exists():
                continue
            arc = f"{f.category_label}/{f.name}"
            n = 1
            while arc in used:  # 同名文件加序号，别互相覆盖
                stem, dot, ext = f.name.rpartition(".")
                arc = f"{f.category_label}/{stem}({n}){dot}{ext}" if dot else f"{f.category_label}/{f.name}({n})"
                n += 1
            used.add(arc)
            zf.write(p, arcname=arc)

    buf.seek(0)
    stamp = time.strftime("%Y%m%d_%H%M")
    base = safe_name(f"{doc.doc_no or doc.title}")
    return buf, f"事件档案_{base}_{stamp}.zip"


# ---------------------------------------------------------------- 档案库统计


def archive_stats(db: Session, doc_ids: set[int] | None = None) -> dict:
    """档案库总览。

    doc_ids：可见事件 id 集合（R-13 私密事件口径）。传 None 表示不按可见性过滤
    （后台等全局统计用）；档案库/事件登记页传当前用户的可见事件集合，
    这样私密事件的附件数量与体积不会泄露给无权者。
    """
    q = db.query(DocFile)
    if doc_ids is not None:
        q = q.filter(DocFile.doc_id.in_(doc_ids))
    files = q.all()
    total_size = sum(f.size or 0 for f in files)
    return {
        "files": len(files),
        "docs": len({f.doc_id for f in files}),
        "size": total_size,
        "size_human": human_size(total_size),
    }


# ---------------------------------------------------------------- 任务佐证存档
# 与事件档案同一套规矩：落盘在 data/archive/ 下、库里只存相对路径、
# 每个任务目录写一份人能看懂的目录说明、打包时分材料项建子目录。


def task_dir(task: Task) -> Path:
    """某条任务的佐证目录：archive/tasks/task<ID>/"""
    return ARCHIVE_DIR / TASK_ARCHIVE_SUBDIR / f"task{task.id}"


async def save_task_upload(
    db: Session,
    task: Task,
    upload: UploadFile,
    attachment_id: int | None = None,
    uploader: str = "",
    note: str = "",
) -> TaskFile:
    """把一个上传文件存进任务的佐证目录，并写一条 TaskFile 记录。"""
    name = safe_name(upload.filename or "未命名文件")
    final, size, checksum = await _write_upload(upload, task_dir(task), name)

    rec = TaskFile(
        task_id=task.id,
        attachment_id=attachment_id,
        name=name,
        stored_path=final.relative_to(ARCHIVE_DIR).as_posix(),
        ext=ext_of(name),
        size=size,
        content_type=guess_mime(name),
        checksum=checksum,
        note=note.strip(),
        uploader=uploader.strip(),
        uploaded_at=datetime.now(),
    )
    db.add(rec)
    return rec


def task_duplicate_of(
    db: Session,
    task_id: int,
    checksum: str,
    attachment_id: int | None = None,
    exclude_id: int | None = None,
) -> TaskFile | None:
    """同一条任务（同一材料项）里是否已存过内容完全相同的文件。"""
    if not checksum:
        return None
    q = db.query(TaskFile).filter(TaskFile.task_id == task_id, TaskFile.checksum == checksum)
    if attachment_id is not None:
        q = q.filter(TaskFile.attachment_id == attachment_id)
    if exclude_id:
        q = q.filter(TaskFile.id != exclude_id)
    return q.first()


def delete_task_files(task: Task) -> None:
    """删除一条任务的全部佐证文件与目录。"""
    d = task_dir(task)
    for rec in list(task.files):
        delete_stored(rec)
    for p in d.glob("*"):
        try:
            p.unlink()
        except OSError:
            pass
    try:
        d.rmdir()
    except OSError:
        pass


def write_task_index(db: Session, task: Task) -> None:
    """在佐证目录里写一份目录说明，脱离系统也能看懂这堆材料是哪条任务的。"""
    d = task_dir(task)
    d.mkdir(parents=True, exist_ok=True)

    lines = [
        "=" * 56,
        f"任务佐证材料目录  生成时间：{datetime.now():%Y-%m-%d %H:%M}",
        "=" * 56,
        f"任务编号：{task.code}",
        f"任务名称：{task.title}",
        f"责任科室：{task.dept or '（未填）'}　　责任人：{task.owner or '（未填）'}",
        f"当前状态：{task.status_label}　　进度：{task.progress}%",
        f"下达日期：{task.issue_date.isoformat() if task.issue_date else '（未填）'}"
        f"　　完成时限：{task.due_date.isoformat() if task.due_date else '（未填/常态化）'}",
        f"办结日期：{task.finish_date.isoformat() if task.finish_date else '（未办结）'}",
        "",
        "佐证材料清单：",
        "-" * 56,
    ]

    by_att: dict[int | None, list[TaskFile]] = {}
    for f in task.files:
        by_att.setdefault(f.attachment_id, []).append(f)

    if not task.files:
        lines.append("（暂无佐证附件）")
    else:
        for att in task.attachments:
            fs = by_att.get(att.id, [])
            lines.append(f"【{att.name}】{att.status_label}　附件 {len(fs)} 个")
            for i, f in enumerate(fs, start=1):
                lines.append(
                    f"   {i}. ({f.kind_label}) {f.name}　{f.size_human}　{Path(f.stored_path).name}"
                    f"{'　备注：' + f.note if f.note else ''}"
                )
        loose = by_att.get(None, [])
        if loose:
            lines.append(f"【未归入材料项】附件 {len(loose)} 个")
            for i, f in enumerate(loose, start=1):
                lines.append(f"   {i}. ({f.kind_label}) {f.name}　{f.size_human}")

    lines += [
        "",
        f"合计：{len(task.files)} 个附件，占用 {human_size(sum(f.size or 0 for f in task.files))}",
        "=" * 56,
        "",
    ]
    (d / "_任务佐证目录.txt").write_text("\n".join(lines), encoding="utf-8")


def zip_task_files(task: Task) -> tuple[BytesIO, str]:
    """把一条任务的全部佐证附件打包，按材料项建子目录。返回 (字节流, 建议文件名)。"""
    buf = BytesIO()
    by_att: dict[int | None, list[TaskFile]] = {}
    for f in task.files:
        by_att.setdefault(f.attachment_id, []).append(f)

    att_names = {a.id: a.name for a in task.attachments}

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        lines = [
            f"任务编号：{task.code}",
            f"任务名称：{task.title}",
            f"责任科室：{task.dept or '（未填）'}　责任人：{task.owner or '（未填）'}",
            f"当前状态：{task.status_label}",
            f"附件数：{len(task.files)}　合计：{human_size(sum(f.size or 0 for f in task.files))}",
            f"打包时间：{datetime.now():%Y-%m-%d %H:%M}",
            "",
            "附件清单：",
        ]
        for folder, fs in by_att.items():
            label = att_names.get(folder, "未归入材料项")
            for f in fs:
                lines.append(f"[{label}] {f.name}（{f.size_human}）")
        zf.writestr("_佐证材料说明.txt", "\n".join(lines))

        used: set[str] = set()
        for folder, fs in by_att.items():
            sub = safe_name(att_names.get(folder, "未归入材料项")) if folder else ""
            for f in fs:
                p = abs_path(f)
                if not p.exists():
                    continue
                arc = f"{sub}/{f.name}" if sub else f.name
                n = 1
                while arc in used:  # 同名文件加序号，别互相覆盖
                    stem, dot, ext = f.name.rpartition(".")
                    base = f"{sub}/" if sub else ""
                    arc = f"{base}{stem}({n}){dot}{ext}" if dot else f"{base}{f.name}({n})"
                    n += 1
                used.add(arc)
                zf.write(p, arcname=arc)

    buf.seek(0)
    stamp = time.strftime("%Y%m%d_%H%M")
    base = safe_name(f"{task.code}_{task.title}")
    return buf, f"任务佐证_{base}_{stamp}.zip"
