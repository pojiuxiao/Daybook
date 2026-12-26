"""全局可调参数。

集中放"需要经常改的数字"，改完重启 run.bat 生效。
"""

from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

# ---------------------------------------------------------------- 文件存档
# 存档根目录。跟 task.db 一样放在 data/ 下 —— 拷走整个目录，档案一起搬走。
ARCHIVE_DIR = DATA_DIR / "archive"
# 事件档案在存档根下的子目录：archive/docs/2026/doc12/xxx.pdf
DOC_ARCHIVE_SUBDIR = "docs"
# 任务佐证在存档根下的子目录：archive/tasks/task12/xxx.pdf
TASK_ARCHIVE_SUBDIR = "tasks"
# 发文原件在存档根下的子目录：archive/issued/2026/issued12/xxx.pdf（2026-11-30）
ISSUED_ARCHIVE_SUBDIR = "issued"
# 资产附件在存档根下的子目录：archive/assets/asset12/xxx.pdf（2026-12-04）
ASSET_ARCHIVE_SUBDIR = "assets"
# 供应商资质与保密协议扫描件：archive/suppliers/supplier12/、ndas/nda12/（2026-12-22）
SUPPLIER_ARCHIVE_SUBDIR = "suppliers"

# 单个文件大小上限（MB）。公文扫描件一般几 MB，留足余量。
MAX_UPLOAD_MB = 100
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

# 一次最多上传几个文件
MAX_FILES_PER_BATCH = 30

# 允许的扩展名。OFD 是公文国标版式，必须留；WPS/ET/DPS 是国产办公格式。
ALLOWED_EXTS = {
    # 文档
    ".pdf", ".ofd", ".doc", ".docx", ".wps", ".rtf", ".txt", ".md",
    # 表格
    ".xls", ".xlsx", ".et", ".csv", ".tsv",
    # 演示
    ".ppt", ".pptx", ".dps",
    # 图片（扫描件）
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic",
    # 压缩包
    ".zip", ".rar", ".7z",
    # 其他常用（公文附件里偶尔出现）
    ".xml", ".json", ".eml", ".msg",
}

# 可以在浏览器里直接预览的扩展名（其余一律走下载）
INLINE_EXTS = {
    ".pdf",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp",
    ".txt",
}

# 预览时用的 MIME 类型
MIME_TYPES = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".bmp": "image/bmp", ".webp": "image/webp",
    ".tif": "image/tiff", ".tiff": "image/tiff",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".zip": "application/zip",
    ".ofd": "application/ofd",
}
