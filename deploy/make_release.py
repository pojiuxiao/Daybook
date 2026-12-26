# -*- coding: utf-8 -*-
"""打全量包（FULL）：把项目完整代码打成一个能通过后台「代码升级」安装的 zip。

## 为什么要有这个脚本

「代码升级」那个按钮要的是一个 zip。以前拿到这个 zip 的办法是：手动右键压缩
项目文件夹 —— 于是每次都会带上这几样不该带的东西：

- `data\\` 里的**同事的真实台账**（升级服务会跳过，但包里白白多几 MB，
  而且让人以为"升级会覆盖数据"，徒增顾虑）
- `.venv\\` 虚拟环境（几百 MB，压一次要好几分钟）
- `__pycache__\\`、`*.pyc`（无用，还可能让服务器上的旧字节码蒙过关）
- `.env`（**含会话密钥，绝不能进任何包**）
- `.git\\`（几百 MB 的版本库，跟升级无关）

手动打包还漏两件事：`版本号` 靠记性、`退役文件清单` 靠人想。

这个脚本把这五件事一次做完，且**默认拒绝对 data/ 和 .env 下手**。

## 用法

    python deploy\\make_release.py                    # 用 _VERSION.txt 里的说明
    python deploy\\make_release.py --note "修好了 xxx" # 追加一行更新说明
    python deploy\\make_release.py --version 0.8.1    # 临时改版本号（同步写回文件）
    python deploy\\make_release.py --out D:\\temp     # 指定输出目录（默认 dist\\）
    python deploy\\make_release.py --dry-run         # 只看看会打进什么，不真打
    python deploy\\make_release.py --with-git         # 顺便打上 git 版本号信息

也可以直接双击 `deploy\\make_release.bat`（不带参数 = 用 _VERSION.txt 里的说明）。

## 包里放了什么

    zip 根/
      app/  templates/  static/  deploy/  collab/  tests/
      run.bat  run_dev.bat  init_db.bat  setup.bat
      requirements.txt  README.md  COLLAB.md
      _VERSION.txt          ← 版本号 + 更新说明（升级时用来核对）
      _包说明.txt            ← 给人看的：怎么用、退路在哪

刻意**不放** `_DELETE.txt`：那个文件是"新版真的把某个文件干掉了"时才用的，
由人根据实际情况写。脚本不替人做这个决定 —— 猜错了会把不该删的文件删掉。

## 出错怎么办

脚本以退出码表态（供 bat 与 CI 判断）：

    0  成功
    1  参数错 / 找不到项目根
    2  _VERSION.txt 缺失或版本号不合法
    3  版本号与 app/__init__.py 不一致（除非 --force）
    4  打包过程出错
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------- 常量

BASE_DIR = Path(__file__).resolve().parent.parent

VERSION_FILE = BASE_DIR / "_VERSION.txt"
INIT_FILE = BASE_DIR / "app" / "__init__.py"
DEFAULT_OUT_DIR = BASE_DIR / "dist"

# 要打进包里的顶层目录（2026-12-25 起不再包含激活程序）
INCLUDE_TOP_DIRS = (
    "app", "templates", "static", "deploy", "collab", "tests",
)

# 要打进包里的根级单文件
INCLUDE_ROOT_FILES = (
    "run.bat",
    "run_dev.bat",
    "init_db.bat",
    "setup.bat",
    "requirements.txt",
    "README.md",
    "COLLAB.md",
    ".gitignore",
    ".gitattributes",
    "_VERSION.txt",
)

# docs/ 整目录不进包（内部规范文档留开发机）；只把对外对接文档单独纳进来。
# 激活功能已取消，keys/ 不再入包。
INCLUDE_EXTRA_FILES = (
    "docs/REST_API_v1.md",
)

# 任何层级都不打进去的目录名
SKIP_DIR_NAMES = {
    "__pycache__",
    ".git",
    ".venv",
    "venv",
    "env",
    ".idea",
    ".vscode",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".workbuddy",
    "node_modules",
    "wheels",  # deploy/wheels 里的离线包体积大，按需单独传
}

# 任何层级都不打进去的文件后缀 / 前缀
SKIP_SUFFIXES = {".pyc", ".pyo", ".zip", ".rar", ".7z", ".log", ".tmp", ".db", ".sqlite", ".lic"}
SKIP_NAMES = {".env", ".DS_Store", "Thumbs.db", "Desktop.ini", "private.pem"}

# tests/review 下审查/截图/演示数据产物：体积大、服务器用不到，不进升级包。
# 按目录名特征识别，避免每加一批新截图就要改一次清单。
ARTIFACT_DIR_MARKERS = ("_shots", "_flow_out", "wb_login_", "_gen_", "_restore_report")


def is_artifact_dir(name: str) -> bool:
    return any(marker in name for marker in ARTIFACT_DIR_MARKERS)

# 二次兜底：这些顶层绝不打（防止有人往 INCLUDE 里加了危险项）
FORBIDDEN_TOP = {"data", ".venv", ".env", ".git", ".workbuddy", ".activation"}

# 单个升级包上限不在这里管（由 upgrade_service 检查）

# 放进包里、但**不该覆盖到服务器上**的文件。
# `_包说明.txt` 是给"拿到 zip 的人"看的使用说明，只存在于包内；
# 如果让它落到服务器根目录，会变成一个谁也不会更新、还越看越旧的过期文档。
NOT_DEPLOYED_FILES = {"_包说明.txt"}

_VERSION_RE = re.compile(r"^\d+(\.\d+)*([.\-][0-9A-Za-z.]+)?$")

EXIT_OK = 0
EXIT_ARG = 1
EXIT_VERSION = 2
EXIT_MISMATCH = 3
EXIT_PACK = 4


# ---------------------------------------------------------------- 小工具


def human(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return f"{f:.0f} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{n} B"


def eprint(*a):
    """出错信息走 stderr —— 成功信息走 stdout，方便 bat 区分。"""
    print(*a, file=sys.stderr)


def read_version() -> tuple[str, list[str]]:
    """读 _VERSION.txt，返回 (版本号, 更新说明行)。"""
    if not VERSION_FILE.is_file():
        raise SystemExit2(f"找不到 {VERSION_FILE}")
    text = VERSION_FILE.read_text(encoding="utf-8", errors="replace")
    version = ""
    notes: list[str] = []
    seen = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            continue
        if not seen:
            version = line.lstrip("vV")
            seen = True
            continue
        notes.append(line)
    return version, notes


def module_version() -> str:
    """从 app/__init__.py 里正则抠 __version__。"""
    if not INIT_FILE.is_file():
        return ""
    m = re.search(
        r"^__version__\s*=\s*[\"']([^\"']+)[\"']",
        INIT_FILE.read_text(encoding="utf-8", errors="replace"),
        re.MULTILINE,
    )
    return m.group(1) if m else ""


def write_version(version: str, extra_note: str = "") -> None:
    """把版本号写进 _VERSION.txt 与 app/__init__.py（两个地方必须同步）。

    保留 _VERSION.txt 里原有的说明，只改第一行；--note 追加一行。
    """
    text = VERSION_FILE.read_text(encoding="utf-8", errors="replace") if VERSION_FILE.is_file() else f"{version}\n"
    lines = text.splitlines()
    # 找到第一行非注释非空行替换掉
    replaced = False
    for i, line in enumerate(lines):
        s = line.strip()
        if s and not s.startswith("#"):
            lines[i] = version
            replaced = True
            break
    if not replaced:
        lines.insert(0, version)
    if extra_note:
        # 插到最后一个 # 标题段的开头，保持"按标题分段"的结构
        insert_at = None
        for i in range(len(lines) - 1, -1, -1):
            s = lines[i].strip()
            if s.startswith("#"):
                insert_at = i + 1
                break
        if insert_at is None:
            insert_at = len(lines)
            lines.append("")
            lines.append(extra_note)
        else:
            lines.insert(insert_at, extra_note)
    VERSION_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")

    if INIT_FILE.is_file():
        itext = INIT_FILE.read_text(encoding="utf-8", errors="replace")
        itext = re.sub(
            r"^(__version__\s*=\s*[\"'])[^\"']+([\"'])",
            lambda m: f"{m.group(1)}{version}{m.group(2)}",
            itext,
            count=1,
            flags=re.MULTILINE,
        )
        INIT_FILE.write_text(itext, encoding="utf-8")


def git_describe() -> str:
    """有 git 就问一句版本号，写进包里方便追溯；没有就返回空串。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if out.returncode == 0:
            rev = out.stdout.strip()
            dirty = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
            return f"{rev}-dirty" if dirty else rev
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def should_skip(path: Path, rel: str) -> str:
    """判断某个文件要不要跳过，返回跳过原因（空串 = 要打进包）。"""
    top = rel.split("/")[0]
    if top in FORBIDDEN_TOP:
        return f"保护区（{top}）"
    name = path.name
    if rel in NOT_DEPLOYED_FILES or name in NOT_DEPLOYED_FILES:
        return "包内说明文件，不落到服务器"
    if name in SKIP_NAMES:
        return "敏感/系统文件"
    if name.startswith(".env"):
        return "含密钥，绝不入包"
    if name.endswith(".lic") or name.endswith(".fp.json") or rel.startswith(".activation/"):
        return "本机激活状态，绝不入包"
    if any(part in SKIP_DIR_NAMES for part in path.parts):
        return "缓存/环境目录"
    if is_artifact_dir(name) or any(is_artifact_dir(part) for part in path.parts):
        return "测试截图/产物"
    # tests/review 下所有下划线开头的目录/文件都是临时产物（截图/复现/检查脚本）
    if rel.startswith("tests/review/"):
        tail_parts = rel[len("tests/review/"):].split("/")
        if any(p.startswith("_") for p in tail_parts):
            return "测试临时产物"
    if path.suffix.lower() in SKIP_SUFFIXES:
        return f"{path.suffix} 文件"
    return ""


def collect_files() -> tuple[list[tuple[Path, str]], dict]:
    """遍历出要打包的文件清单。返回 ([(磁盘路径, 包内相对路径)], 统计)。"""
    picked: list[tuple[Path, str]] = []
    skipped: dict[str, int] = {}

    def note(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for top in INCLUDE_TOP_DIRS:
        base = BASE_DIR / top
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in _walk(base):
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                try:
                    rel = fp.relative_to(BASE_DIR).as_posix()
                except ValueError:
                    continue
                reason = should_skip(fp, rel)
                if reason:
                    note(reason)
                    continue
                picked.append((fp, rel))

    for fn in INCLUDE_ROOT_FILES:
        fp = BASE_DIR / fn
        if not fp.is_file():
            continue
        reason = should_skip(fp, fn)
        if reason:
            note(reason)
            continue
        picked.append((fp, fn))

    # 对外对接文档等单文件：docs/ 整目录不进包，这里精确挑出来的才进
    for fn in INCLUDE_EXTRA_FILES:
        fp = BASE_DIR / fn
        if not fp.is_file():
            continue
        reason = should_skip(fp, fn)
        if reason:
            note(reason)
            continue
        picked.append((fp, fn))

    return picked, skipped


def _walk(base: Path):
    """os.walk 的安全版：就地剪掉不该进的目录，避免空转。"""
    import os

    for dirpath, dirnames, filenames in os.walk(str(base)):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".env") and not is_artifact_dir(d))
        yield dirpath, dirnames, filenames


# ---------------------------------------------------------------- 主流程


class SystemExit2(Exception):
    """带退出码的错误（自己写的，不是内置那个同名类）。"""


def build_release(
    version: str,
    notes: list[str],
    out_dir: Path,
    dry_run: bool = False,
    with_git: bool = False,
    extra_note: str = "",
) -> dict:
    files, skipped = collect_files()
    if not files:
        raise SystemExit2("没有找到任何要打包的文件，确认在项目根目录下运行。")

    # 包名带版本号和时间戳，方便排序，也一眼知道是哪一版
    # 全量包统一用 FULL 标识，不再叫"升级包"（"升级/更新包"专指 make_update_pkg 的增量包）
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"任务管理系统_v{version}_FULL_{ts}.zip"

    total = sum(fp.stat().st_size for fp, _ in files if fp.is_file())

    if dry_run:
        return {
            "target": target,
            "files": len(files),
            "skipped": skipped,
            "raw_bytes": total,
            "version": version,
            "list": [rel for _, rel in files],
            "dry_run": True,
        }

    git_rev = git_describe() if with_git else ""

    try:
        with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fp, rel in files:
                try:
                    zf.write(str(fp), rel)
                except OSError as e:
                    eprint(f"  ! 跳过读不了的文件：{rel}（{e}）")

            # 人读的使用说明。放在包里，同事拿到 zip 不用问人就知道怎么用。
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            note_lines = [
                "任务管理系统 —— 全量包（FULL，完整代码包）",
                f"版本：{version}" + (f"（git {git_rev}）" if git_rev else ""),
                f"打包时间：{now}",
                f"文件数：{len(files)}",
                "",
                "【怎么用】",
                "1. 服务器上进入后台 → 系统运维 → 代码升级 → 上传本 zip → 上传并检查",
                "2. 看确认页摊开的清单（新增/覆盖/删除/跳过）核对无误",
                "3. 输入「升级」两个字执行",
                "4. ⚠ 执行完请立刻手工重启服务，否则新代码不生效",
                "",
                "【退路在哪】",
                "升级前系统会自动把当前代码打包到 data\\backups\\code\\（保留最近 10 份）。",
                "新版本有问题时，在系统运维页输入「回滚」即可整套退回。",
                "",
                "【这个包不含什么】",
                "data\\（台账数据与档案）、.env（会话密钥）、.venv\\（Python 环境）、.git\\、__pycache__\\",
                "—— 数据库结构变化由升级包内的迁移脚本自动完成（应用升级包后自动执行，无需手工 ALTER）。",
            ]
            if notes:
                note_lines += ["", "【这一版改了什么】"] + [f"{n}" for n in notes]
            if extra_note:
                note_lines += [extra_note]
            zf.writestr("_包说明.txt", "\r\n".join(note_lines))
    except Exception as e:  # noqa: BLE001
        target.unlink(missing_ok=True)
        raise SystemExit2(f"打包过程出错：{e}")

    size = target.stat().st_size
    return {
        "target": target,
        "files": len(files) + 1,  # +1 是包说明
        "skipped": skipped,
        "raw_bytes": total,
        "size": size,
        "size_human": human(size),
        "version": version,
        "list": [rel for _, rel in files],
        "dry_run": False,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="打标准升级包")
    ap.add_argument("--out", help="输出目录（默认项目下的 dist\\）")
    ap.add_argument("--note", default="", help="追加一行更新说明（写进 _VERSION.txt）")
    ap.add_argument("--version", help="临时指定版本号（会同步写回 _VERSION.txt 与 __init__.py）")
    ap.add_argument("--dry-run", action="store_true", help="只列出将要打包的文件，不真打")
    ap.add_argument("--with-git", action="store_true", help="把 git 提交号写进包说明")
    ap.add_argument("--force", action="store_true", help="版本号与 __init__.py 不一致也照样打包")
    args = ap.parse_args(argv)

    try:
        version, notes = read_version()
    except SystemExit2 as e:
        eprint(f"[X] {e}")
        return EXIT_VERSION

    if not version or not _VERSION_RE.match(version):
        eprint(f"[X] _VERSION.txt 第一行不是合法版本号：{version!r}")
        eprint("    应形如 0.8.0 / 1.0.0-beta1")
        return EXIT_VERSION

    mv = module_version()
    if args.version:
        if args.version != version:
            write_version(args.version, extra_note=args.note)
            version = args.version
            mv = module_version()
            print(f"[i] 版本号已改为 {version}（_VERSION.txt 与 app/__init__.py 已同步）")
    if not args.version and args.note:
        write_version(version, extra_note=args.note)
        print(f"[i] 已追加更新说明到 _VERSION.txt")

    if mv and mv != version and not args.force:
        eprint(f"[X] 版本号不一致：_VERSION.txt 写 {version}，app/__init__.py 写 {mv}")
        eprint("    两个地方必须一致（页面上显示的版本要以 _VERSION.txt 为准）。")
        eprint("    修好，或用 --force 强制打包。")
        return EXIT_MISMATCH

    out_dir = Path(args.out).expanduser() if args.out else DEFAULT_OUT_DIR

    try:
        result = build_release(
            version,
            notes,
            out_dir,
            dry_run=args.dry_run,
            with_git=args.with_git,
            extra_note=args.note if args.version else "",
        )
    except SystemExit2 as e:
        eprint(f"[X] {e}")
        return EXIT_PACK

    if result["dry_run"]:
        print(f"=== 演练：将要打包 {result['files']} 个文件（{human(result['raw_bytes'])}）→ {result['target'].name}")
        for rel in result["list"]:
            print(f"  {rel}")
        if result["skipped"]:
            print("--- 已排除 ---")
            for reason, n in sorted(result["skipped"].items(), key=lambda x: -x[1]):
                print(f"  {reason}: {n}")
        return EXIT_OK

    print("=" * 60)
    print(f"  全量包（FULL）已打好：v{result['version']}")
    print(f"  文件      ：{result['files']} 个（原始 {human(result['raw_bytes'])}）")
    print(f"  压缩后    ：{result['size_human']}")
    print(f"  位置      ：{result['target']}")
    print("=" * 60)
    print("  下一步：首次安装可解压即用；升级则把这个 zip 传到服务器，后台 → 系统运维 → 代码升级 → 上传并检查")
    print("  注意：全量包不含 data\\ 台账数据；升级执行后必须手工重启服务。")
    return EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        eprint("\n已取消。")
        sys.exit(130)
