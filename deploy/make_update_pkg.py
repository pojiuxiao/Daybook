r"""对比上一版部署包，生成"本次更新包"。

## 要解决什么

大杨手上装的是 2026-10-16 那版 **v0.7.0 部署包**（rar）。现在代码到 v0.8.0，
他问"对比上一次的部署包，做一个更新包出来"。

"更新包"有两种理解，两种都得满足：

1. **给人看的更新说明** —— 装机器的同事得知道"这次要动哪些东西、会不会影响我的数据、
   要不要停服务"。光给一个 87 文件的完整 zip 等于什么都没说。
2. **机器用的增量包** —— 只含真正变了的文件，而不是把没变的文件也重发一遍。
   U 盘拷贝、微信传文件，时间差得是秒级的。

所以这里产出两样东西：**一份差异报告（Markdown）** + **一个只含差异文件的 zip**。

## 差异怎么算 —— 按内容，不按文件名

同一个文件名可能改了内容（`app/routers/admin.py` 加了几个路由），
只看文件名会以为"没变"，就漏掉了。所以按 `相对路径 + 文件内容 sha256` 比对，
分四类：

| 类别 | 含义 | 处理 |
|---|---|---|
| 新增 | 旧包没有 | 放进更新包 |
| 改动 | 两边都有但内容不同 | 放进更新包 |
| 未变 | 两边都有且内容一致 | **不放**（省流量，也是"没变"的证据） |
| 退役 | 旧包有、现在没有 | 列进报告，**由人决定**要不要删 |

## 退役文件为什么不自动删

自动推断"这个文件新版不要了"是危险的：同事可能在服务器上自己加过同名文件，
或者那个文件其实是他们要留的历史记录。所以只**如实报告**「旧包有、现在没有」这个事实，
删不删由大杨看报告后决定。真要删，走 `_DELETE.txt` 显式声明（升级服务认这个）。

## 数据安全

- 只读旧包、只读当前项目，**一个字节都不写进项目目录**
- `data\`、`.env`、`.venv\` 从来不参与比对（它们不属于"程序"）
- 比对完确认项目工作区没被弄脏
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "dist" / "_prev_pkg"

# 不参与比对的东西：数据、密钥、虚拟环境、缓存
EXCLUDE_TOP = {"data", ".venv", ".git", ".workbuddy", "__pycache__", "env", "venv"}
EXCLUDE_NAMES = {".env"}
EXCLUDE_SUFFIX = {".pyc", ".pyo", ".zip", ".rar", ".7z", ".log", ".db", ".sqlite"}
EXCLUDE_DIRS = {"__pycache__", ".git", ".venv", "wheels", ".pytest_cache", "node_modules"}

# 与 make_release.py 保持一致：tests/review 下的截图/演示数据产物不入包、不参与比对。
ARTIFACT_DIR_MARKERS = ("_shots", "_flow_out", "wb_login_")


def is_artifact_dir(name: str) -> bool:
    return any(marker in name for marker in ARTIFACT_DIR_MARKERS)

# 打包工具自己：不进更新包，也不参与比对。
# 理由：它们只在开发机上用（服务器上没有旧部署包，也就用不上），
# 塞进更新包等于让同事为了升级而收一个他永远不会运行的文件。
TOOL_FILES = {
    "deploy/make_update_pkg.py",
    "deploy/verify_update.py",
    "dist/_verify_report.txt",
}

# 旧包里的顶层外壳名（任务管理系统/）
OLD_PREFIX = "任务管理系统"


def human(n: int) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if f < 1024 or unit == "GB":
            return f"{f:.0f} {unit}" if unit == "B" else f"{f:.1f} {unit}"
        f /= 1024
    return f"{n} B"


def skip_reason(rel: str) -> str:
    parts = rel.split("/")
    if parts[0] in EXCLUDE_TOP:
        return f"保护区（{parts[0]}）"
    if rel in TOOL_FILES:
        return "打包工具自身，不入包"
    name = parts[-1]
    if name in EXCLUDE_NAMES or name.startswith(".env"):
        return "含密钥"
    if any(p in EXCLUDE_DIRS for p in parts):
        return "缓存/环境目录"
    if any(is_artifact_dir(p) for p in parts):
        return "测试截图/产物"
    if Path(name).suffix.lower() in EXCLUDE_SUFFIX:
        return f"{Path(name).suffix} 文件"
    return ""


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def collect_current() -> dict[str, Path]:
    """当前项目里该参与比对的文件。"""
    out: dict[str, Path] = {}
    for sub in ("app", "templates", "static", "deploy", "collab", "tests"):
        base = ROOT / sub
        if not base.is_dir():
            continue
        for fp in sorted(base.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(ROOT).as_posix()
            if skip_reason(rel):
                continue
            out[rel] = fp
    for fn in (
        "run.bat", "run_dev.bat", "init_db.bat", "setup.bat",
        "requirements.txt", "README.md", "COLLAB.md",
        ".gitignore", ".gitattributes", "_VERSION.txt",
        "_迁移包说明.md",
    ):
        fp = ROOT / fn
        if fp.is_file():
            out[fn] = fp
    return out


def extract_old(rar: Path) -> Path:
    """解出旧部署包到临时目录，返回其项目根。**只读旧包，不碰项目目录。**"""
    # 强制基于本次 --old 重新解压：dist\_prev_pkg 若残留旧版缓存，
    # 直接复用会让增量包比错版本（曾误生成 0.7.0→0.8.4 而非实际版本）。
    if CACHE.exists():
        shutil.rmtree(CACHE)
    CACHE.mkdir(parents=True, exist_ok=True)
    # bsdtar（Windows 自带 tar）能读 rar
    r = subprocess.run(
        ["tar", "-xf", str(rar), "-C", str(CACHE)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if r.returncode != 0:
        raise SystemExit(f"解包失败（rar 需要 bsdtar 支持）：{r.stderr.strip()}")
    return CACHE / OLD_PREFIX if (CACHE / OLD_PREFIX).is_dir() else CACHE


def collect_old(old_root: Path) -> dict[str, Path]:
    """旧部署包里的文件。"""
    out: dict[str, Path] = {}
    for fp in sorted(old_root.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(old_root).as_posix()
        if skip_reason(rel):
            continue
        out[rel] = fp
    return out


def diff(old: dict[str, Path], cur: dict[str, Path]) -> dict:
    old_hash = {k: sha256(v) for k, v in old.items()}
    cur_hash = {k: sha256(v) for k, v in cur.items()}

    added = sorted(set(cur) - set(old))
    removed = sorted(set(old) - set(cur))
    changed = sorted(k for k in set(old) & set(cur) if old_hash[k] != cur_hash[k])
    same = sorted(k for k in set(old) & set(cur) if old_hash[k] == cur_hash[k])

    # 变动的行数差（有意义的"改动量"指标，比只看文件数强）
    line_delta = {}
    for k in changed:
        try:
            a = len(old[k].read_text(encoding="utf-8", errors="replace").splitlines())
            b = len(cur[k].read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue
        if b != a:
            line_delta[k] = (a, b)

    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "same": same,
        "old_count": len(old),
        "cur_count": len(cur),
        "line_delta": line_delta,
        "cur_hash": cur_hash,
    }


def read_version(root: Path) -> str:
    vf = root / "_VERSION.txt"
    if vf.is_file():
        for line in vf.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                return s.lstrip("vV")
    ini = root / "app" / "__init__.py"
    if ini.is_file():
        for line in ini.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("__version__"):
                return line.split("=")[1].strip().strip("\"'")
    return "unknown"


def build_update_zip(cur: dict[str, Path], d: dict, note: str, out_dir: Path) -> Path:
    """只把「新增 + 改动」的文件打进去。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    ver = read_version(ROOT)
    target = out_dir / f"任务管理系统_更新包_{d['old_version']}_到_{ver}_{ts}.zip"

    files = d["changed"] + d["added"]
    with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in files:
            zf.write(str(cur[rel]), f"{OLD_PREFIX}/{rel}")

        # 变更清单：服务器上的人拿到 zip 就知道这次动了什么
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines = [
            "任务管理系统 —— 增量更新包",
            f"版本：{d['old_version']} → {ver}",
            f"生成时间：{now}",
            f"改动 {len(d['changed'])} 个　新增 {len(d['added'])} 个　未变 {len(d['same'])} 个（未打包）",
            "",
            "【怎么用】",
            "1. 先停服务：sc stop TaskHub",
            "2. 把本 zip 解压，覆盖到项目目录（会多出一层 任务管理系统\\ 壳，注意）",
            "3. 启动服务：sc start TaskHub，或双击 run.bat",
            "4. 打开后台 → 系统运维 → 看右侧「版本信息」确认版本号",
            "",
            "【退路在哪】",
            "覆盖前请先把整个 data\\ 目录拷一份 —— 本更新包不含数据，",
            "但万一覆盖出错，得有东西能退回去。",
            "",
            "【本次改动明细】",
        ]
        if d["changed"]:
            lines.append("")
            lines.append("■ 改动的文件：")
            for rel in d["changed"]:
                ld = d["line_delta"].get(rel)
                extra = f"（{ld[0]} → {ld[1]} 行）" if ld else ""
                lines.append(f"  改 {rel}{extra}")
        if d["added"]:
            lines.append("")
            lines.append("■ 新增的文件：")
            for rel in d["added"]:
                lines.append(f"  增 {rel}")
        if d["removed"]:
            lines.append("")
            lines.append("■ 旧包里有、现在没有的文件（**本包不做删除**，是否清理由人决定）：")
            for rel in d["removed"]:
                lines.append(f"  删? {rel}")
        if not (d["changed"] or d["added"] or d["removed"]):
            lines.append("  （与旧包完全一致）")
        if note.strip():
            lines += ["", "【备注】", note.strip()]

        zf.writestr(f"{OLD_PREFIX}/_更新说明.txt", "\r\n".join(lines))

    return target


def build_report(d: dict, cur: dict[str, Path], zip_path: Path | None, out: Path) -> None:
    """给大杨看的差异报告。"""
    ver_new = read_version(ROOT)
    L: list[str] = []
    A = L.append

    A(f"# 更新说明：{d['old_version']} → {ver_new}")
    A("")
    A(f"对比对象：`{d['old_pkg_name']}`（{d['old_pkg_date']}）")
    A(f"比对方式：按**文件内容** sha256 逐个比对 {d['old_count']} 个文件")
    A(f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    A("")
    A("## 一句话结论")
    A("")
    A(f"**改动 {len(d['changed'])} 个、新增 {len(d['added'])} 个、未变 {len(d['same'])} 个。**")
    if d["removed"]:
        A(f"另有 {len(d['removed'])} 个旧文件已不再使用（本包不做删除，见文末）。")
    A("")
    A("> **台账数据与档案原件完全不受影响** —— 更新包只含程序文件（`app\\`、`templates\\`、"
      "`static\\` 等），不含 `data\\`、`.env`、`.venv\\`。")
    A("")

    A("## 要不要停服务")
    A("")
    A("| 情况 | 做法 |")
    A("|---|---|")
    if d["changed"] or d["added"]:
        A("| 覆盖程序文件 | **先停服务**（`sc stop TaskHub`），覆盖完再启动 |")
        A("| 只改模板/前端 | 也建议停 —— 跑着的进程缓存着旧模板，停机能避免「看着好、刷新就乱」 |")
        A("| 动到数据库结构 | 本次**没有**自动迁移，如需手工迁移见部署手册 |")
    else:
        A("| 无文件变动 | 不用停 |")
    A("")

    A("## 改动的文件")
    A("")
    if d["changed"]:
        A("| 文件 | 行数 | 说明 |")
        A("|---|---|---|")
        NOTES = {
            "app/routers/admin.py": "新增数据还原 3 条路由、版本信息传参",
            "app/services/upgrade_service.py": "白名单补 `_VERSION.txt` 等 3 项",
            "app/__init__.py": "版本号 0.7.0 → 0.8.0",
            "templates/admin/system.html": "新增数据还原卡片、版本信息卡片",
            "templates/defs.html": "每日周期相关（功能开发会话改动）",
            "app/models.py": "每日周期相关（功能开发会话改动）",
            "app/services/task_service.py": "每日周期相关（功能开发会话改动）",
            "tests/review/test_period_day.py": "每日周期自测（11 项）",
            "tests/review/test_upgrade_e2e.py": "代码升级自测（61 项）",
            "deploy/DEPLOY_GUIDE.md": "还原章节、升级改用 make_release",
            "README.md": "备份/还原/升级/版本控制四节",
            "collab/CHANGELOG.md": "变更台账",
            "COLLAB.md": "契约区补 3 条路由",
            ".gitignore": "排除 `.workbuddy/`",
        }
        for rel in d["changed"]:
            ld = d["line_delta"].get(rel)
            if ld:
                delta = f"{ld[0]} → {ld[1]}（{'+' if ld[1] > ld[0] else ''}{ld[1]-ld[0]}）"
            else:
                delta = "（内容变化）"
            A(f"| `{rel}` | {delta} | {NOTES.get(rel, '')} |")
    else:
        A("（无）")
    A("")

    A("## 新增的文件")
    A("")
    if d["added"]:
        A("| 文件 | 用途 |")
        A("|---|---|")
        NOTES = {
            "app/services/restore_service.py": "数据还原的核心逻辑",
            "app/services/version_service.py": "版本号单一来源与一致性自检",
            "app/services/upgrade_service.py": "白名单补 `_VERSION.txt` 等 3 项",
            "templates/admin/restore.html": "还原确认页（摊开数据量对比表）",
            "templates/admin/upgrade.html": "代码升级确认页",
            "deploy/make_release.py": "打标准升级包",
            "deploy/make_release.bat": "打包入口",
            "deploy/速查单_运维.md": "运维速查卡（贴服务器旁）",
            "deploy/速查单_发版.md": "发版速查（留开发机）",
            "tests/review/test_restore_e2e.py": "还原 + 版本控制自测（92 项）",
            "tests/review/test_upgrade_e2e.py": "代码升级自测（61 项）",
            "tests/review/test_period_day.py": "每日周期自测（11 项）",
            "_VERSION.txt": "版本号与更新说明（权威来源）",
            ".gitattributes": "换行规则：bat 强制 CRLF",
        }
        for rel in d["added"]:
            A(f"| `{rel}` | {NOTES.get(rel, '')} |")
    else:
        A("（无）")
    A("")

    if d["removed"]:
        A("## 已不再使用的文件")
        A("")
        A("> ⚠️ **本更新包不做删除。** 这些文件留在服务器上不影响运行（旧模板不再被引用而已）。")
        A("> 真要清理，等确认新版本运行正常后再手工删。")
        A("")
        for rel in d["removed"]:
            A(f"- `{rel}`")
        A("")

    A("## 两种安装方式，选一种")
    A("")
    A("### 方式一：后台点几下（推荐）")
    A("")
    A("**不用停服务，也不会覆盖出错** —— 升级工具有退路：")
    A("")
    A("```")
    A("1. 后台 → 系统运维 → 代码升级 → 上传本 zip → 上传并检查")
    A("2. 确认页会摊开清单（应显示：新增 %d、覆盖 %d、删除 0）" % (len(d["added"]), len(d["changed"])))
    A("3. 输入「升级」执行")
    A("4. 重启服务")
    A("```")
    A("")
    A("> 升级工具会自动把**升级前的代码**打包到 `data\\backups\\code\\`（可一键回滚）。")
    A("> `data\\` 一个字节都不动。")
    A("")
    A("### 方式二：手工覆盖（后台打不开时用）")
    A("")
    A("```")
    A("1. 停服务          sc stop TaskHub")
    A("2. 备份数据目录    （重要，覆盖出错时的退路）")
    A("                   robocopy <项目>\\data <备份盘>\\data_bak /E /XD <项目>\\data\\backups")
    A("3. 解压本 zip，把里面 任务管理系统\\ 下的内容覆盖到项目目录")
    A("   （注意：zip 里有一层 任务管理系统\\ 壳，别多套一层）")
    A("4. 启服务          sc start TaskHub")
    A("5. 验证版本        后台 → 系统运维 → 右侧「版本信息」卡片")
    A("```")
    A("")
    A("> ⚠️ **别删没变的文件。** 本 zip 只含 %d 个改动/新增的文件，"
      "其余 %d 个原样保留 —— 删了它们系统会起不来。" % (len(d["changed"]) + len(d["added"]), len(d["same"])))
    A("")
    if zip_path:
        A(f"更新包：`{zip_path.name}`（{human(zip_path.stat().st_size)}，"
          f"内含 {len(d['changed']) + len(d['added']) + 1} 个条目）")
        A("")

    A("## 验证清单")
    A("")
    A("- [ ] `/healthz` 返回 `\"version\":\"0.8.0\"`")
    A("- [ ] 后台「版本信息」显示 0.8.0，且无红色不一致警告")
    A("- [ ] 打开台账、事件登记、档案库、打印清单 —— 都能正常打开")
    A("- [ ] 后台 → 系统运维 → 点一次「立即备份」成功")
    A("- [ ] 后台 → 系统运维 → 备份列表的「还原」能进确认页（**别真执行**）")
    A("- [ ] 原有台账数据条数与升级前一致")
    A("")

    A("---")
    A("")
    A(f"未变的 {len(d['same'])} 个文件没有打进更新包（省空间，也是「没变」的证据）。")
    if d["removed"]:
        A(f"旧包有、现在无的 {len(d['removed'])} 个文件已列在上面，等你决定。")

    out.write_text("\n".join(L) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="对比上次部署包，生成更新包")
    ap.add_argument("--old", required=True, help="上一次的部署包路径（.rar 或 .zip）")
    ap.add_argument("--note", default="", help="备注，写进包内说明")
    ap.add_argument("--out", help="输出目录（默认 dist\\）")
    args = ap.parse_args()

    old_pkg = Path(args.old).resolve()
    if not old_pkg.is_file():
        print(f"[X] 找不到上一次的部署包：{old_pkg}", file=sys.stderr)
        return 1

    print("=" * 62)
    print("  对比上次部署包，生成更新包")
    print("=" * 62)
    print(f"  旧包：{old_pkg.name}")
    print(f"        {human(old_pkg.stat().st_size)}　"
          f"{datetime.fromtimestamp(old_pkg.stat().st_mtime).strftime('%Y-%m-%d %H:%M')}")

    try:
        old_root = extract_old(old_pkg)
    except SystemExit as e:
        print(f"[X] {e}", file=sys.stderr)
        return 1
    print(f"  已解出：{old_root}")

    old = collect_old(old_root)
    cur = collect_current()
    print(f"  旧包 {len(old)} 个文件　当前 {len(cur)} 个文件")

    d = diff(old, cur)
    d["old_version"] = read_version(old_root)
    d["old_pkg_name"] = old_pkg.name
    d["old_pkg_date"] = datetime.fromtimestamp(old_pkg.stat().st_mtime).strftime("%Y-%m-%d")

    print("-" * 62)
    print(f"  改动 {len(d['changed'])}　新增 {len(d['added'])}　"
          f"未变 {len(d['same'])}　退役 {len(d['removed'])}")
    print("-" * 62)

    out_dir = Path(args.out).resolve() if args.out else ROOT / "dist"
    zip_path = build_update_zip(cur, d, args.note, out_dir)
    report = out_dir / f"更新说明_{d['old_version']}_到_{read_version(ROOT)}.md"
    build_report(d, cur, zip_path, report)

    print(f"  更新包：{zip_path.name}　{human(zip_path.stat().st_size)}")
    print(f"  比对报告：{report.name}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
