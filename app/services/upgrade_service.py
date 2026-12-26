"""代码升级服务：把新版本的**程序文件**换进来，数据一个字节都不碰。

## 为什么单独做一个服务层

内网服务器不好远程，每次更新代码都得让同事拷 U 盘、停服务、解压、覆盖、再
启服务 —— 中间任何一步手抖，第二天就是"页面打不开"。这里把这件事做成后台
一个按钮：**传包 → 校验 → 备份 → 替换 → 告诉你重启**。

## 四条硬规矩（都是踩过坑才定的）

1. **绝不碰 `data/`。** 升级包里就算带了 `data/`，也一律跳过。台账是命根子，
   代码更新没有资格动它。数据库迁移仍然手工做（大杨定的）。

2. **只替换，不删除。** 升级包里有、服务器上也有的文件 → 覆盖；服务器上有、
   包里没有的 → **原样留着**（可能是同事自己加的东西）。只有包内 `_DELETE.txt`
   里明确列出的路径才删 —— 那是新版真的把某个文件干掉了（比如退役的模板）。

3. **动手前先给自己做备份。** 把将要被覆盖/删除的文件连同路径结构打成一个 zip
   塞进 `data/backups/code/`。升完了发现新版本有问题，一键退回。

4. **重启必须手工。** Python 进程已经把旧模块加载进内存了，磁盘上的 `.py`
   换了、进程里跑的还是老的 —— 而且替身进程根本活不过父进程退出。
   服务起来后才发现问题，那才叫事故。所以这里只负责把文件换好，重启由人按。

## 升级包格式

和部署包一样：zip，可以带一层顶层目录（打包时把整个项目文件夹打进去的情况）：

    zip 根/
      任务管理系统/          ← 可选的一层壳，自动剥掉
        app/  templates/  static/
        run.bat  requirements.txt
        _VERSION.txt         ← 强烈建议带，用来核对版本

判定"哪一层才是项目根"：含 `app/__init__.py` 的那一层。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

from app.config import BASE_DIR, DATA_DIR

# ---------------------------------------------------------------- 路径常量

BACKUP_ROOT = DATA_DIR / "backups"
CODE_BACKUP_DIR = BACKUP_ROOT / "code"
UPLOAD_TMP_DIR = DATA_DIR / "backups" / ".upload"

# ---------------------------------------------------------------- 白名单与护栏

# 允许被升级包覆盖/删除的顶层路径。**data 不在里面，而且下面还有二次拦截。**
ALLOWED_TOP = {
    "app",
    "templates",
    "static",
    "tests",
    "deploy",
    "collab",
    # 对外 API 文档：打包脚本把 docs/REST_API_v1.md 精确打进包（docs/ 其他内部文档不进包），
    # 但升级白名单之前漏了 docs，网页升级会把它判成「拒绝（越界）」跳过 →
    # 版本号和 API 路由都上去了，接口文档却没落盘。补齐，和发布包保持一致。
    "docs",
}
# 允许被覆盖的根级单文件
ALLOWED_ROOT_FILES = {
    "run.bat",
    "run_dev.bat",
    "init_db.bat",
    "setup.bat",
    "requirements.txt",
    "README.md",
    "COLLAB.md",
    # 版本号文件必须能随升级一起换过去。少了这一条，服务器上的
    # _VERSION.txt 会永远停在装机器时的那个版本 —— 后台「版本信息」卡片
    # 显示的版本号从此跟实际跑的程序对不上，而且越升越离谱。
    # （实测：打好的升级包被 inspect_package 判成"拒绝"，就是这个漏项。）
    "_VERSION.txt",
    # 版本库的两份配置：跟着程序一起走，内网机器上也能正常提交
    ".gitignore",
    ".gitattributes",
}

# 无论如何都不许碰的（数据、虚拟环境、会话密钥、版本库）
PROTECTED_TOP = {
    "data",
    ".venv",
    ".git",
    ".workbuddy",
    ".activation",
    ".env",
    "__pycache__",
}
# 通配保护的目录名（出现在任意层级都要跳过）
PROTECTED_DIR_NAMES = {"__pycache__", ".git", ".venv", "node_modules"}
PROTECTED_SUFFIXES = {".pyc", ".pyo", ".db", ".db-wal", ".db-shm", ".sqlite", ".lic"}
PROTECTED_NAMES = {"private.pem"}
# 2026-12-25 取消激活功能：keys/ 下不再随包分发任何公钥或门禁配置
ALLOWED_KEY_FILES = set()

# 绝对不许被删的根级条目。
# 注意：这里只放**数据/环境/致命入口**，不能把 app、templates 整个列进来 ——
# 新版真删掉了某个退役模板（templates/admin/phases.html）时必须放行，
# 而 "app/main.py" 这种核心文件由 ALLOWED_ROOT_FILES 的根级规则 +
# 目录级白名单共同把关，不靠这张表。
NEVER_DELETE_TOP = (
    {"data", ".venv", ".git", ".workbuddy", ".activation", ".env", "__pycache__"}
    | {"requirements.txt", "run.bat", "run_dev.bat", "init_db.bat", "setup.bat"}
)

# 包内清单文件名
DELETE_LIST_NAME = "_DELETE.txt"
VERSION_FILE_NAME = "_VERSION.txt"

# 顶层目录名不许以这些开头（Windows 保留设备名 + 我们自己用的隐藏名）
_BAD_NAME_RE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.IGNORECASE)

# zip 内路径里出现这些片段一律拒绝（防穿越 / 防写到 Windows 特殊位置）
_BAD_SEGMENTS = {"", ".", ".."}

# 单个升级包上限（MB）。代码zip 一般几百 KB，50MB 已经非常宽裕。
MAX_ZIP_MB = 50


class UpgradeError(Exception):
    """升级过程中的可读错误（直接展示给管理员）。"""


# ---------------------------------------------------------------- 小工具


def _human(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return f"{f:.0f} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{n} B"


def _norm(name: str) -> str:
    """zip 内路径归一：反斜杠转正斜杠，去掉开头的 ./ 与 /。"""
    s = (name or "").replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _is_bad_path(rel: str) -> bool:
    """路径安全校验：拒绝穿越、绝对路径、盘符、Windows 保留名。"""
    if not rel:
        return True
    if ":" in rel:  # C:/ 或 ADS（file.txt:stream）
        return True
    parts = rel.split("/")
    for p in parts:
        if p in _BAD_SEGMENTS:
            return True
        if _BAD_NAME_RE.match(p):
            return True
        # Windows 不允许的字符
        if any(ch in p for ch in '<>"|?*'):
            return True
        if p.endswith(" ") or p.endswith("."):
            return True
    return False


def _is_protected(rel: str) -> bool:
    """这个相对路径是不是"绝对不许碰"的数据/环境文件。"""
    parts = rel.split("/")
    if not parts:
        return True
    if parts[0] in PROTECTED_TOP:
        return True
    if parts[0].startswith(".env"):
        return True
    for p in parts[:-1]:
        if p in PROTECTED_DIR_NAMES:
            return True
    name = parts[-1]
    low = name.lower()
    if name in PROTECTED_NAMES or low.endswith(".fp.json"):
        return True
    for suf in PROTECTED_SUFFIXES:
        if low.endswith(suf):
            return True
    # 数据目录深层也不许碰（双保险，虽然 data 已经在 PROTECTED_TOP 拦了）
    if "archive" in parts[:-1]:
        return True
    return False


def _allowed_target(rel: str, for_delete: bool = False) -> bool:
    """判这个相对路径是否落在允许升级的范围内。

    删除的判定比写入**更宽容一点**：允许删根级的任意原有单文件（比如退役的 bat、
    旧文档），但根级条目仍不许是目录/受保护文件 —— 那由 NEVER_DELETE_TOP 拦。
    """
    parts = rel.split("/")
    if len(parts) == 1:
        if for_delete:
            return parts[0] not in NEVER_DELETE_TOP
        return parts[0] in ALLOWED_ROOT_FILES
    if parts[0] == "keys":
        return rel in ALLOWED_KEY_FILES
    return parts[0] in ALLOWED_TOP


def _never_delete(rel: str) -> bool:
    """这个路径是不是"就算删档写了也不许删"的。

    两种情形：
    - 根级条目本身就是禁区（data、requirements.txt、run.bat ...）
    - 根级之下的**核心入口/配置**（app/main.py、requirements.txt 之类）删了系统就起不来
    """
    parts = rel.split("/")
    if parts[0] in NEVER_DELETE_TOP:
        return True
    if len(parts) >= 2 and parts[0] == "app" and parts[1] in {"__init__.py", "main.py", "config.py", "database.py"}:
        return True
    if len(parts) == 2 and parts[0] == "templates" and parts[1] == "base.html":
        return True
    if parts[0] in {"keys", "activation_core", "pc_adapter"}:
        return True
    return False


def _ensure_inside(base: Path, target: Path) -> None:
    """最后一道保险：解析后的真实路径必须还在项目根内。"""
    try:
        target.resolve().relative_to(base.resolve())
    except (ValueError, OSError):
        raise UpgradeError(f"路径越界，已拒绝：{target}")


def _read_version_file(root: Path) -> str:
    """读过包里的 _VERSION.txt（有就读第一行，没有就空）。"""
    p = root / VERSION_FILE_NAME
    if not p.is_file():
        return ""
    try:
        txt = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in txt.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line[:60]
    return ""


def current_version() -> str:
    """当前跑着的版本号（读 app/__init__.py）。"""
    try:
        from app import __version__

        return __version__
    except Exception:  # pragma: no cover - 只在极端坏环境下触发
        return "unknown"


def running_code_info() -> dict:
    """当前代码状态：版本号 + 最近一次改动时间（用来提示"该重启了"）。"""
    newest = 0.0
    newest_file = ""
    for sub in ("app", "templates", "static"):
        base = BASE_DIR / sub
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in PROTECTED_DIR_NAMES]
            for fn in filenames:
                if fn.endswith((".pyc", ".pyo")):
                    continue
                fp = Path(dirpath) / fn
                try:
                    m = fp.stat().st_mtime
                except OSError:
                    continue
                if m > newest:
                    newest = m
                    newest_file = str(fp.relative_to(BASE_DIR))
    return {
        "version": current_version(),
        "newest_mtime": newest,
        "newest_time": datetime.fromtimestamp(newest) if newest else None,
        "newest_file": newest_file,
    }


# ---------------------------------------------------------------- 包检查


def inspect_package(zip_path: Path) -> dict:
    """只读体检：解开前先把包看明白，把要发生的事提前说清楚。

    返回：
      ok / version / root_prefix / 将新增 / 将覆盖 / 将删除 / 跳过（受保护） / 警告
    """
    if not zip_path.exists():
        raise UpgradeError("升级包不存在。")
    size = zip_path.stat().st_size
    if size > MAX_ZIP_MB * 1024 * 1024:
        raise UpgradeError(f"升级包 {_human(size)} 超过上限 {MAX_ZIP_MB} MB，不像是代码包。")

    try:
        zf = zipfile.ZipFile(str(zip_path))
    except (zipfile.BadZipFile, OSError) as e:
        raise UpgradeError(f"升级包打不开，可能不是 zip 或文件已损坏：{e}")

    with zf:
        bad = zf.testzip()
        if bad is not None:
            raise UpgradeError(f"升级包已损坏，第一个出错的条目：{bad}")

        names = [_norm(n) for n in zf.namelist()]
        files = [n for n in names if n and not n.endswith("/")]

        # 判项目根：含 app/__init__.py 的那一层
        root_prefix = ""
        candidates = []
        for n in files:
            if n == "app/__init__.py":
                candidates.append("")
            elif n.endswith("/app/__init__.py"):
                candidates.append(n[: -len("app/__init__.py")])
        if not candidates:
            raise UpgradeError(
                "这不是本系统的升级包：里面找不到 app/__init__.py。"
                "请确认打的是整个项目目录（不是只打 app 子目录）。"
            )
        # 取最短的那个（层级最浅），避免嵌套壳套壳选错
        root_prefix = sorted(candidates, key=len)[0]

        add, overwrite, skip_protected, rejected = [], [], [], []
        for n in files:
            rel = n[len(root_prefix):] if root_prefix else n
            if not rel:
                continue
            if _is_bad_path(rel):
                rejected.append(n)
                continue
            if _is_protected(rel):
                skip_protected.append(rel)
                continue
            if not _allowed_target(rel):
                rejected.append(rel)
                continue
            target = BASE_DIR / rel
            (overwrite if target.exists() else add).append(rel)

        # 读删除清单
        deletes, delete_rejected = [], []
        del_name = (root_prefix + DELETE_LIST_NAME) if root_prefix else DELETE_LIST_NAME
        if del_name in names:
            raw = zf.read(del_name).decode("utf-8", errors="replace")
            for line in raw.splitlines():
                s = _norm(line.strip())
                if not s or s.startswith("#"):
                    continue
                if (
                    _is_bad_path(s)
                    or _is_protected(s)
                    or _never_delete(s)
                    or not _allowed_target(s, for_delete=True)
                    or not (BASE_DIR / s).exists()
                ):
                    delete_rejected.append(s)
                    continue
                if s not in deletes:
                    deletes.append(s)

        version = ""
        ver_name = (root_prefix + VERSION_FILE_NAME) if root_prefix else VERSION_FILE_NAME
        if ver_name in names:
            try:
                for line in zf.read(ver_name).decode("utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        version = line[:60]
                        break
            except (KeyError, OSError):
                version = ""

        # 包里是不是带了 data 目录 —— 提醒一句，让我们知道它被跳过了
        bundled_data = [n for n in files if (n[len(root_prefix):] if root_prefix else n).split("/")[0] == "data"]

    cur = current_version()
    warnings = []
    if skip_protected:
        warnings.append(
            f"包里有 {len(skip_protected)} 个受保护文件（data/、.env、虚拟环境等）已被跳过，不会动。"
        )
    if bundled_data:
        warnings.append("包里带了 data/ 目录 —— 台账数据不会被覆盖（这是有意的）。数据库迁移仍需手工做。")
    if version and cur and version != cur:
        warnings.append(f"版本号将从 {cur} 变成 {version}。")
    if not version:
        warnings.append("包里没有 _VERSION.txt，无法核对版本号。")

    return {
        "zip_name": zip_path.name,
        "zip_size": size,
        "zip_size_human": _human(size),
        "root_prefix": root_prefix,
        "version": version,
        "current_version": cur,
        "add": sorted(add),
        "overwrite": sorted(overwrite),
        "deletes": sorted(deletes),
        "skip_protected": sorted(skip_protected),
        "rejected": sorted(rejected),
        "delete_rejected": sorted(delete_rejected),
        "warnings": warnings,
    }


# ---------------------------------------------------------------- 代码备份


def _code_files() -> list[str]:
    """要纳入"升级前代码备份"的相对路径清单（只收会被升级动到的范围）。"""
    out: list[str] = []
    for sub in sorted(ALLOWED_TOP):
        base = BASE_DIR / sub
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in PROTECTED_DIR_NAMES)
            for fn in sorted(filenames):
                if fn.endswith((".pyc", ".pyo")):
                    continue
                fp = Path(dirpath) / fn
                try:
                    rel = fp.relative_to(BASE_DIR).as_posix()
                except ValueError:
                    continue
                out.append(rel)
    for fn in sorted(ALLOWED_ROOT_FILES):
        if (BASE_DIR / fn).is_file():
            out.append(fn)
    return out


def backup_code(note: str = "") -> dict:
    """把当前代码打成一个 zip 存进 data/backups/code/。返回 {name, size_human, files}。"""
    CODE_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = f"code_{ts}_{current_version()}.zip"
    seq = 2
    while (CODE_BACKUP_DIR / name).exists():
        name = f"code_{ts}_{current_version()}_{seq}.zip"
        seq += 1
    target = CODE_BACKUP_DIR / name

    files = _code_files()
    try:
        with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED) as zf:
            for rel in files:
                fp = BASE_DIR / rel
                if not fp.is_file():
                    continue
                try:
                    zf.write(str(fp), rel)
                except OSError:
                    continue  # 单个文件读不了不该让整份备份失败
            zf.writestr(
                "_代码备份说明.txt",
                "\r\n".join(
                    [
                        "任务管理系统 —— 升级前代码备份",
                        f"备份时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                        f"版本：{current_version()}　　代码文件：{len(files)} 个",
                        f"备注：{note.strip() or '（无）'}",
                        "",
                        "这个包只含程序代码，不含 data\\ 台账数据（台账另有备份）。",
                        "回滚方法：把本 zip 解压覆盖回项目根目录，然后重启服务。",
                    ]
                ),
            )
    except Exception:
        target.unlink(missing_ok=True)
        raise
    size = target.stat().st_size
    return {"name": name, "size": size, "size_human": _human(size), "files": len(files)}


def list_code_backups(limit: int = 10) -> list[dict]:
    if not CODE_BACKUP_DIR.exists():
        return []
    rows = []
    for p in sorted(CODE_BACKUP_DIR.glob("code_*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
        try:
            st = p.stat()
        except OSError:
            continue
        rows.append(
            {
                "name": p.name,
                "size_human": _human(st.st_size),
                "created_at": datetime.fromtimestamp(st.st_mtime),
            }
        )
    return rows


def prune_code_backups(keep: int = 10) -> int:
    """只留最近 keep 份代码备份，多的删掉。"""
    if not CODE_BACKUP_DIR.exists():
        return 0
    files = sorted(CODE_BACKUP_DIR.glob("code_*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)
    removed = 0
    for p in files[keep:]:
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed


# ---------------------------------------------------------------- 数据库快照


def db_snapshot_note() -> dict:
    """升级前给台账库补一个一致性快照（只读，不改库）。失败不阻断升级，但要告诉人。"""
    db_path = DATA_DIR / "task.db"
    if not db_path.exists():
        return {"ok": False, "msg": "没找到 data\\task.db（系统可能还没初始化）。"}
    snap = DATA_DIR / "backups" / f"task_before_upgrade_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    try:
        snap.parent.mkdir(parents=True, exist_ok=True)
        src = sqlite3.connect(str(db_path))
        try:
            dst = sqlite3.connect(str(snap))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return {"ok": True, "msg": f"已给台账库做快照：{snap.name}（{_human(snap.stat().st_size)}）", "path": str(snap)}
    except Exception as e:  # noqa: BLE001 - 快照只是保险，失败不该挡住升级
        return {"ok": False, "msg": f"台账库快照失败（不影响代码升级）：{e}"}


def _run_db_migrate(timeout: int = 120) -> dict:
    """替换完文件后，用独立进程跑数据库迁移（保证用的是刚换上的新版代码）。

    当前升级进程还是旧模块，import 到的是旧 db_migrate / 旧迁移；用 subprocess 起一个
    新解释器进程、cwd 切到项目根，它 import 的就是磁盘上刚换上的那份。
    失败不阻断代码升级（代码已换好），但结果会进 summary 让页面红字提示。
    """
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "app.db_migrate_cli", "run"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except Exception as e:  # noqa: BLE001
        return {"applied": [], "skipped": [], "error": f"无法启动迁移进程：{e}", "count": 0}

    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        err = out or (proc.stderr or "") or "未知错误"
        return {
            "applied": [],
            "skipped": [],
            "error": f"迁移进程返回 {proc.returncode}：{err[:500]}",
            "count": 0,
        }
    try:
        data = json.loads(out)
        if not isinstance(data, dict):
            raise ValueError("不是 JSON 对象")
        return data
    except Exception as e:  # noqa: BLE001
        return {"applied": [], "skipped": [], "error": f"迁移输出无法解析：{out[:500]}（{e}）", "count": 0}


# ---------------------------------------------------------------- 应用升级


def apply_package(zip_path: Path, info: dict, note: str = "") -> dict:
    """按体检结果动真格：备份 → 替换 → 删除 → 清理。

    返回 summary（给页面展示）。任何一步失败都会尝试把已覆盖的文件还原。
    """
    if not info.get("add") and not info.get("overwrite") and not info.get("deletes"):
        raise UpgradeError("这个包里没有需要更新的代码文件（可能版本相同，或内容全被跳过了）。")

    # ---- 1) 升级前代码备份（失败就中止，宁可升不了也不能没退路）
    bak = backup_code(note=f"升级前自动备份。{note}".strip())

    # ---- 2) 台账库快照（失败只提示，不阻断）
    db_note = db_snapshot_note()

    # ---- 3) 解开到临时目录（先全部落盘，再统一替换，避免半途而废）
    UPLOAD_TMP_DIR.mkdir(parents=True, exist_ok=True)
    stage = UPLOAD_TMP_DIR / f"stage_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}"
    applied: list[str] = []
    deleted: list[str] = []
    try:
        with zipfile.ZipFile(str(zip_path)) as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                rel = _norm(member.filename)
                prefix = info.get("root_prefix") or ""
                if prefix and rel.startswith(prefix):
                    rel = rel[len(prefix):]
                if not rel:
                    continue

                is_delete_list = rel == DELETE_LIST_NAME
                if is_delete_list:
                    continue

                if not (
                    rel in info["add"]
                    or rel in info["overwrite"]
                    or rel in info["deletes"]
                ):
                    continue  # 体检时说好不动的，一律不动

                target = stage / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as fin, open(target, "wb") as fout:
                    shutil.copyfileobj(fin, fout, length=1024 * 256)

        # ---- 4) 正式替换
        for rel in info["add"] + info["overwrite"]:
            src = stage / rel
            if not src.is_file():
                raise UpgradeError(f"解包不完整，缺少 {rel}，已中止（未改任何文件）。")
            dst = BASE_DIR / rel
            _ensure_inside(BASE_DIR, dst)
            if _is_protected(rel):
                raise UpgradeError(f"内部错误：试图写入受保护路径 {rel}，已中止。")
            dst.parent.mkdir(parents=True, exist_ok=True)
            # 先写临时文件再原子替换，避免出现"写了一半的 .py"
            tmp = dst.with_name(dst.name + ".upgrading")
            shutil.copy2(str(src), str(tmp))
            os.replace(str(tmp), str(dst))
            applied.append(rel)

        # ---- 5) 删除退役文件
        for rel in info["deletes"]:
            dst = BASE_DIR / rel
            _ensure_inside(BASE_DIR, dst)
            if dst.is_file() and not _is_protected(rel):
                dst.unlink()
                deleted.append(rel)

    except Exception as e:
        # 回滚：用刚做的那份备份把已覆盖的文件恢复原样
        restored, failed = _rollback_from(bak["name"], applied)
        raise UpgradeError(
            f"升级失败：{e}\n\n已自动回滚 {restored} 个文件"
            + (f"，另有 {failed} 个需要手工从 data\\backups\\code\\{bak['name']} 恢复" if failed else "")
        )
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    prune_code_backups(keep=10)

    # ---- 6) 数据库迁移（独立进程跑，保证用的是刚换上的新版代码）
    db_migrate = _run_db_migrate()

    return {
        "applied": len(applied),
        "deleted": len(deleted),
        "backup": bak,
        "db_note": db_note,
        "db_migrate": db_migrate,
        "version_before": info.get("current_version") or current_version(),
        "version_after": info.get("version") or "",
        "applied_files": applied[:40],
        "deleted_files": deleted,
        "restart_needed": True,
    }


def _rollback_from(backup_name: str, rels: list[str]) -> tuple[int, int]:
    """从指定代码备份里把给定文件还原。返回 (成功数, 失败数)。"""
    p = CODE_BACKUP_DIR / backup_name
    if not p.is_file():
        return 0, len(rels)
    ok = fail = 0
    try:
        with zipfile.ZipFile(str(p)) as zf:
            have = set(_norm(n) for n in zf.namelist())
            for rel in rels:
                if rel not in have:
                    fail += 1
                    continue
                try:
                    dst = BASE_DIR / rel
                    _ensure_inside(BASE_DIR, dst)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(rel) as fin, open(dst, "wb") as fout:
                        shutil.copyfileobj(fin, fout, length=1024 * 256)
                    ok += 1
                except Exception:  # noqa: BLE001
                    fail += 1
    except Exception:  # noqa: BLE001
        return 0, len(rels)
    return ok, fail


def rollback(backup_name: str) -> dict:
    """把某份代码备份整套覆盖回去（人工回滚入口）。"""
    if not re.match(r"^code_\d{8}_\d{6}[0-9A-Za-z_.\-]*\.zip$", backup_name or ""):
        raise UpgradeError("代码备份文件名不合法。")
    p = (CODE_BACKUP_DIR / backup_name).resolve()
    try:
        p.relative_to(CODE_BACKUP_DIR.resolve())
    except ValueError:
        raise UpgradeError("代码备份路径不合法。")
    if not p.is_file():
        raise UpgradeError("代码备份不存在。")

    # 回滚前先给"当前状态"再做一份备份 —— 回滚错了还能再回来
    safety = backup_code(note=f"回滚到 {backup_name} 之前的安全备份")

    restored = 0
    with zipfile.ZipFile(str(p)) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            rel = _norm(member.filename)
            if not rel or rel.endswith("_代码备份说明.txt"):
                continue
            if _is_bad_path(rel) or _is_protected(rel) or not _allowed_target(rel):
                continue
            dst = BASE_DIR / rel
            _ensure_inside(BASE_DIR, dst)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".rolling")
            with zf.open(member) as fin, open(tmp, "wb") as fout:
                shutil.copyfileobj(fin, fout, length=1024 * 256)
            os.replace(str(tmp), str(dst))
            restored += 1

    return {"restored": restored, "safety_backup": safety["name"], "source": backup_name}
