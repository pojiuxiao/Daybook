# -*- coding: utf-8 -*-
"""打 Linux 平台升级包：与 Windows 版共用源码、版本号、白名单，只换启动脚本。

## 双平台原则

- 源码（app/templates/static/deploy/*.py/collab/tests）两平台完全一致，同一份代码打两次。
- Windows 专属文件（*.bat / *.vbs / run_hidden 之类）一律不进 Linux 包。
- Linux 启动脚本在 deploy/linux/ 下，随 deploy/ 白名单自然被收进来，无需改共享脚本。
- 版本号读同一个 _VERSION.txt，绝不单独维护第二份版本。
- sh 文件在 zip 内带可执行位（0755），解压后直接 ./deploy/linux/setup.sh 即可。

## 用法

    python deploy\\make_release_linux.py                       # 用 _VERSION.txt 的说明
    python deploy\\make_release_linux.py --dry-run             # 只看清单，不真打
    python deploy\\make_release_linux.py --out D:\\temp        # 指定输出目录

退出码与 make_release.py 一致：0 成功 / 1 参数 / 2 版本 / 4 打包错。
"""

from __future__ import annotations

import argparse
import sys
import zipfile
from datetime import datetime
from pathlib import Path

# 复用共享脚本的全部基础能力（版本读取 / 白名单收集 / 排除规则 / version 校验）
import make_release as M

LINUX_SCRIPTS = "deploy/linux"

# Windows 专属：这些绝不能进 Linux 包
WINDOWS_ONLY_SUFFIXES = (".bat", ".vbs", ".ps1", ".exe")


def is_windows_only(rel: str) -> bool:
    return rel.lower().endswith(WINDOWS_ONLY_SUFFIXES)


def _linux_note_lines(version: str, files: int, notes: list[str], git_rev: str, extra: str) -> list[str]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        "Task Hub - Linux FULL package (complete code)",
        f"Version: {version}" + (f" (git {git_rev})" if git_rev else ""),
        f"Packed: {now}",
        f"Files: {files}",
        "",
        "[HOW TO USE]",
        "1. Extract the zip into your project directory (keep the deploy/ folder).",
        "   Chinese step-by-step guide: deploy/Linux部署傻瓜手册.md",
        "2. First time only: ./deploy/linux/setup.sh",
        "3. Start service: ./deploy/linux/run.sh",
        "4. Auto start on boot: sudo ./deploy/linux/install_service.sh",
        "",
        "[IMPORTANT]",
        "- Restart the service after upgrading, otherwise new code is not loaded.",
        "- This package does NOT contain data/ (your ledger) or .env (session key).",
        "- Schema changes are applied automatically by the migration scripts.",
        "- Shell scripts keep LF endings and executable bits in this zip.",
    ]
    if notes:
        lines += ["", "[WHAT CHANGED]"] + [f"- {n}" for n in notes]
    if extra:
        lines += ["", extra]
    return lines


def build_linux_release(version: str, notes: list[str], out_dir: Path, dry_run: bool = False, extra_note: str = "") -> dict:
    files, skipped = M.collect_files()

    # 剔除 Windows 专属脚本
    files = [(fp, rel) for fp, rel in files if not is_windows_only(rel)]
    skipped["Windows-only script (.bat/.vbs/.ps1/.exe)"] = sum(
        1 for _, rel in M.collect_files()[0] if is_windows_only(rel)
    )

    if not files:
        raise M.SystemExit2("没有可打包的文件，请确认在项目根目录运行。")

    ts = datetime.now().strftime("%Y%m%d_%H%M")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"任务管理系统_v{version}_Linux_FULL_{ts}.zip"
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

    git_rev = M.git_describe() if False else ""  # Linux 包默认不带 git 信息，保持简洁
    note_lines = _linux_note_lines(version, len(files), notes, git_rev, extra_note)

    try:
        with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fp, rel in files:
                if rel.lower().endswith(".sh"):
                    # sh 带 0755 可执行位，解压后可直接运行
                    info = zipfile.ZipInfo(rel)
                    info.external_attr = (0o755 & 0xFFFF) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(info, fp.read_bytes())
                else:
                    zf.write(str(fp), rel)
            zf.writestr("_包说明.txt", "\n".join(note_lines))
    except Exception as e:  # noqa: BLE001
        target.unlink(missing_ok=True)
        raise M.SystemExit2(f"打包过程出错：{e}")

    size = target.stat().st_size
    return {
        "target": target,
        "files": len(files) + 1,
        "skipped": skipped,
        "raw_bytes": total,
        "size": size,
        "size_human": M.human(size),
        "version": version,
        "list": [rel for _, rel in files],
        "dry_run": False,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="打 Linux 平台升级包（与 Windows 共用源码）")
    ap.add_argument("--out", help="输出目录（默认项目下的 dist\\）")
    ap.add_argument("--note", default="", help="追加一行更新说明（写进 _VERSION.txt）")
    ap.add_argument("--dry-run", action="store_true", help="只列出将要打包的文件，不真打")
    args = ap.parse_args(argv)

    try:
        version, notes = M.read_version()
    except M.SystemExit2 as e:
        M.eprint(f"[X] {e}")
        return M.EXIT_VERSION

    mv = M.module_version()
    if mv and mv != version:
        M.eprint(f"[X] 版本号不一致：_VERSION.txt={version}，app/__init__.py={mv}，先修好再打包。")
        return M.EXIT_MISMATCH

    out_dir = Path(args.out).expanduser() if args.out else M.DEFAULT_OUT_DIR
    try:
        result = build_linux_release(version, notes, out_dir, dry_run=args.dry_run, extra_note=args.note)
    except M.SystemExit2 as e:
        M.eprint(f"[X] {e}")
        return M.EXIT_PACK

    if result["dry_run"]:
        print(f"=== Linux 演练：{result['files']} 个文件（{M.human(result['raw_bytes'])}）→ {result['target'].name}")
        for rel in result["list"]:
            print(f"  {rel}")
        if result["skipped"]:
            print("--- 已排除 ---")
            for reason, n in sorted(result["skipped"].items(), key=lambda x: -x[1]):
                print(f"  {reason}: {n}")
        return M.EXIT_OK

    print("=" * 60)
    print(f"  Linux 全量包（FULL）已打好：v{result['version']}")
    print(f"  文件      ：{result['files']} 个（原始 {M.human(result['raw_bytes'])}）")
    print(f"  压缩后    ：{result['size_human']}")
    print(f"  位置      ：{result['target']}")
    print("=" * 60)
    sh_count = sum(1 for r in result["list"] if r.endswith(".sh"))
    print(f"  Linux 脚本：{sh_count} 个（deploy/linux/，带可执行位）")
    print(f"  已剔除    ：Windows .bat/.vbs/.ps1/.exe 脚本")
    return M.EXIT_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        M.eprint("\n已取消。")
        sys.exit(130)
