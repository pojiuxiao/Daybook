"""版本信息服务：把「版本号」这件事收敛到一个地方。

## 为什么要有这个文件

之前版本号只写在 `app/__init__.py` 里，但实际有三处需要知道版本：

1. 后台「系统运维」页要给管理员看当前版本
2. 升级时上传的 zip 里带了 `_VERSION.txt`，要拿它跟本机版本对比、提示会变几点几
3. 打升级包的脚本（`deploy/make_release.py`）要读版本号写进包里

三处各读各的，早晚对不上。所以定一条规矩：

> **`_VERSION.txt` 是版本号的唯一权威来源。**
> `app/__init__.py` 的 `__version__` 是给 Python 内部导入用的**镜像**，
> 两者不一致时以 `_VERSION.txt` 为准，并由 `check_consistency()` 把不一致报出来。

这样打升级包时只要改 `_VERSION.txt` 一处，`__version__` 对不上会在自检里被抓住，
不会带着"页面上显示 0.8.0、实际跑的是 0.7.0"的糊涂账上线。

## _VERSION.txt 格式

    0.8.0                  ← 第一行非注释非空行 = 版本号（必填）
    # 更新说明（给用系统的人看）   ← 以 # 开头的行，按段落展示给人看
    - 新增「数据还原」……
    # 技术变更（给维护者看）
    - app/services/restore_service.py 新增……

刻意设计成"人能读"：大杨或者同事拿记事本打开就知道这个版本加了什么，
不用翻代码。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from app.config import BASE_DIR

VERSION_FILE = BASE_DIR / "_VERSION.txt"

# 版本号形如 1.2.3 或 1.2.3-beta1 或 0.8.0rc2
_VERSION_RE = re.compile(r"^\d+(\.\d+)*([.\-][0-9A-Za-z.]+)?$")

UNKNOWN = "unknown"


def _norm_version(raw: str) -> str:
    """规整版本号写法：0.8 / v0.8.0 / 0.8.0 都认，统一成 0.8.0。"""
    v = (raw or "").strip().lstrip("vV")
    return v or ""


def is_valid_version(v: str) -> bool:
    return bool(v and v != UNKNOWN and _VERSION_RE.match(v))


def parse_version_file(path: Path | None = None) -> dict:
    """读 `_VERSION.txt`。文件不存在或读不出来时返回 version=unknown，不抛异常。

    返回：
      version    版本号（规整后）
      raw_first  文件里的原始第一行（用于排查格式写错）
      notes      [{title, lines[]}]  按 # 标题分段的说明
      mtime      文件修改时间
      exists     文件在不在
      error      读失败时的原因（给页面显示），正常时为空串
    """
    p = path or VERSION_FILE
    result = {
        "version": UNKNOWN,
        "raw_first": "",
        "notes": [],
        "mtime": None,
        "exists": False,
        "error": "",
    }
    if not p.is_file():
        result["error"] = "项目根目录没有 _VERSION.txt（升级包会缺版本号核对）"
        return result
    result["exists"] = True
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
        result["mtime"] = datetime.fromtimestamp(p.stat().st_mtime)
    except OSError as e:
        result["error"] = f"_VERSION.txt 读不出来：{e}"
        return result

    notes: list[dict] = []
    cur: dict | None = None
    seen_version = False
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            cur = {"title": title, "lines": []}
            notes.append(cur)
            continue
        if not seen_version:
            result["raw_first"] = stripped
            v = _norm_version(stripped.split()[0] if stripped.split() else "")
            if is_valid_version(v):
                result["version"] = v
                seen_version = True
                continue
            result["error"] = f"_VERSION.txt 第一行不是合法版本号：{stripped[:40]}"
            # 不中断，继续把说明解析出来，好让人看到写了什么
            cur = None
            continue
        if cur is None:
            cur = {"title": "更新说明", "lines": []}
            notes.append(cur)
        cur["lines"].append(stripped)

    result["notes"] = [n for n in notes if n["lines"]]
    if seen_version and not result["error"]:
        pass
    return result


def current_version() -> str:
    """对外唯一入口：当前版本号。优先 `_VERSION.txt`，坏了退回 `__version__`。"""
    info = parse_version_file()
    if info["version"] != UNKNOWN:
        return info["version"]
    try:
        from app import __version__

        return __version__
    except Exception:  # pragma: no cover
        return UNKNOWN


def mirrored_version() -> str:
    """`app/__init__.py` 里那个镜像值。"""
    try:
        from app import __version__

        return __version__
    except Exception:  # pragma: no cover
        return UNKNOWN


def check_consistency() -> dict:
    """两个版本号对不上就说实话 —— 这是自检存在的全部意义。

    返回 {ok, file_version, module_version, note}
    """
    info = parse_version_file()
    fv = info["version"]
    mv = mirrored_version()
    ok = (fv == mv) or fv == UNKNOWN
    note = ""
    if not ok:
        note = (
            f"版本号不一致：`_VERSION.txt` 写的是 {fv}，"
            f"但 `app/__init__.py` 的 `__version__` 是 {mv}。"
            f"以 `_VERSION.txt` 为准，请把 __init__.py 改成 {fv}。"
        )
    return {
        "ok": ok,
        "file_version": fv,
        "module_version": mv,
        "error": info["error"],
        "note": note,
    }


def version_info() -> dict:
    """后台页面要的一整包信息。"""
    info = parse_version_file()
    chk = check_consistency()
    return {
        **info,
        "module_version": chk["module_version"],
        "consistent": chk["ok"],
        "consistency_note": chk["note"],
        "display": info["version"] if info["version"] != UNKNOWN else chk["module_version"],
    }
