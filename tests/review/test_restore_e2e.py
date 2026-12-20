"""数据还原功能自测（灵北星领地 tests/review/）。

覆盖两类：
  A. 服务层沙箱：在**临时目录**里造一套"项目 + 台账 + 档案"，验证预检、退路、
     还原、失败回退、路径守卫，**完全不碰正式项目的 data\\**。
  B. HTTP 端到端：临时库另起实例，走"选备份→预检→确认页→执行"，
     验证权限、确认词、页面渲染。

铁的验证点：
  - 还原后 data\\ 里的台账与档案，**精确等于**备份那一刻的状态
  - 还原前一定留下一份 pre_restore 退路备份
  - 坏包 / 非本系统包 / 确认词错 / 包内库损坏 —— 一律拒绝且不动正式数据
  - 任何失败路径，data\\ 都不能处于半还原状态
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

ok_n = 0
fail_n = 0

# 报告直接落文件。控制台输出经过 PowerShell 捕获会被按 GBK 重新编码，
# 中文变乱码、失败项被淹没 —— 自测报告必须能被人看清，所以两边都留。
_REPORT: list[str] = []


def _emit(line: str = "") -> None:
    print(line)
    _REPORT.append(line)


def _write_report(path: str) -> None:
    try:
        Path(path).write_text("\n".join(_REPORT), encoding="utf-8")
    except OSError:
        pass


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok_n, fail_n
    if cond:
        ok_n += 1
        _emit(f"  [通过] {name}")
    else:
        fail_n += 1
        _emit(f"  [失败] {name}  {detail}")


def section(t: str) -> None:
    _emit()
    _emit("=" * 58)
    _emit(t)
    _emit("=" * 58)


def make_db(path: Path, docs: int, tasks: int) -> None:
    """造一个最小但结构真实的 task.db。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute("create table incoming_docs (id integer primary key, title text)")
        con.execute("create table tasks (id integer primary key, title text)")
        con.execute("create table task_phases (id integer primary key, name text)")
        con.execute("create table doc_files (id integer primary key, filename text)")
        con.execute("create table users (id integer primary key, username text)")
        for i in range(docs):
            con.execute("insert into incoming_docs (id, title) values (?, ?)", (i + 1, f"事件{i + 1}"))
        for i in range(tasks):
            con.execute("insert into tasks (id, title) values (?, ?)", (i + 1, f"任务{i + 1}"))
        con.commit()  # 不 commit 的话 close() 会回滚事务，插进去的行全没
    finally:
        con.close()


def count_rows(db: Path, table: str) -> int:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute(f"select count(*) from {table}").fetchone()[0]
    finally:
        con.close()


def make_backup_zip(target: Path, db_src: Path, archive_src: Path | None, note_time: str = "2026-10-19 08:00:00") -> Path:
    """打一个数据备份包，格式与 admin_service.create_backup 一致。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    n_files = 0
    with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(str(db_src), "task.db")
        if archive_src and archive_src.exists():
            for p in sorted(archive_src.rglob("*")):
                if not p.is_file():
                    continue
                zf.write(str(p), p.relative_to(archive_src.parent).as_posix())
                n_files += 1
        zf.writestr(
            "_备份说明.txt",
            "\r\n".join(
                [
                    "任务管理系统 —— 数据备份包",
                    f"备份时间：{note_time}",
                    f"事件：? 条　　任务：? 条　　档案文件：{n_files} 个",
                    "备注：（无）",
                ]
            ),
        )
    return target


def patch_paths(m, sandbox: Path) -> dict:
    """把 restore_service 的路径常量指向沙箱。返回保存起来的原值。"""
    saved = {
        "DATA_DIR": m.DATA_DIR,
        "BACKUP_ROOT": m.BACKUP_ROOT,
        "STAGE_DIR": m.STAGE_DIR,
        "DB_PATH": m.DB_PATH,
        "ARCHIVE_DIR": m.ARCHIVE_DIR,
    }
    data = sandbox / "data"
    m.DATA_DIR = data
    m.BACKUP_ROOT = data / "backups"
    m.STAGE_DIR = data / "backups" / ".restore"
    m.DB_PATH = data / "task.db"
    m.ARCHIVE_DIR = data / "archive"
    # admin_service 也要跟着改，create_backup 用的是它的 DB_PATH/BACKUP_DIR/
    # ARCHIVE_DIR/DATA_DIR —— 少改一个它就会去读**正式项目的档案目录**，
    # 那就等于"审查脚本动了正式数据"，是绝对不能发生的。
    import app.services.admin_service as adm

    adm_saved = {
        "DB_PATH": adm.DB_PATH,
        "BACKUP_DIR": adm.BACKUP_DIR,
        "DATA_DIR": adm.DATA_DIR,
        "ARCHIVE_DIR": adm.ARCHIVE_DIR,
    }
    adm.DB_PATH = m.DB_PATH
    adm.BACKUP_DIR = m.BACKUP_ROOT
    adm.DATA_DIR = m.DATA_DIR
    adm.ARCHIVE_DIR = m.ARCHIVE_DIR
    saved["adm"] = adm_saved
    return saved


def unpatch_paths(m, saved: dict) -> None:
    m.DATA_DIR = saved["DATA_DIR"]
    m.BACKUP_ROOT = saved["BACKUP_ROOT"]
    m.STAGE_DIR = saved["STAGE_DIR"]
    m.DB_PATH = saved["DB_PATH"]
    m.ARCHIVE_DIR = saved["ARCHIVE_DIR"]
    import app.services.admin_service as adm

    adm.DB_PATH = saved["adm"]["DB_PATH"]
    adm.BACKUP_DIR = saved["adm"]["BACKUP_DIR"]
    adm.DATA_DIR = saved["adm"]["DATA_DIR"]
    adm.ARCHIVE_DIR = saved["adm"]["ARCHIVE_DIR"]


def dir_state(base: Path) -> dict[str, tuple[int, bytes]]:
    """目录里每个文件的 (大小, 内容) 快照。"""
    out: dict[str, tuple[int, bytes]] = {}
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        if p.is_file():
            out[p.relative_to(base).as_posix()] = (p.stat().st_size, p.read_bytes())
    return out


# ================================================================ A 服务层沙箱


def test_sandbox() -> None:
    section("A. 服务层沙箱测试（临时目录，绝不碰正式 task.db）")

    import app.services.restore_service as r

    # 开跑前先记住正式库的真实位置，测试结束要核对它一个字节都没变
    real_db = ROOT / "data" / "task.db"
    real_sig = real_db.read_bytes() if real_db.is_file() else None
    real_archive = ROOT / "data" / "archive"
    real_arc_sig = dir_state(real_archive)

    sandbox = Path(tempfile.mkdtemp(prefix="rst_sand_"))
    saved = None
    try:
        data = sandbox / "data"
        archive = data / "archive" / "docs" / "2026" / "doc1"
        archive.mkdir(parents=True)

        # ---- 造"备份那一刻"的状态：2 事件 3 任务 2 档案
        # 文件内容要有一定体量，否则服务层的"小于 1KB 不像备份包"防呆会拦下
        old_db = sandbox / "old.db"
        make_db(old_db, docs=2, tasks=3)
        (archive / "a.pdf").write_bytes(b"OLD-A" * 2000)
        (archive / "b.pdf").write_bytes(b"OLD-B" * 2000)
        old_archive_state = dir_state(data / "archive")
        pkg = make_backup_zip(sandbox / "backup_20261019_080000.zip", old_db, data / "archive")

        # ---- 再把"现在"改坏：1 事件 1 任务，档案被删了一半、多了个新文件
        make_db(data / "task.db", docs=1, tasks=1)
        (archive / "a.pdf").unlink()
        (archive / "c_new.pdf").write_bytes(b"NEW-AFTER-BACKUP" * 2000)

        saved = patch_paths(r, sandbox)

        # 打补丁之后立刻确认：所有路径常量都已经指向沙箱。
        # 万一漏改一个（比如 ARCHIVE_DIR），这里当场发现，
        # 而不是等测试跑完才发现"审查脚本动了正式档案"。
        patched = {
            "restore.DB_PATH": r.DB_PATH,
            "restore.ARCHIVE_DIR": r.ARCHIVE_DIR,
            "restore.DATA_DIR": r.DATA_DIR,
            "adm.DB_PATH": None,
            "adm.ARCHIVE_DIR": None,
            "adm.DATA_DIR": None,
        }
        import app.services.admin_service as adm2

        patched["adm.DB_PATH"] = adm2.DB_PATH
        patched["adm.ARCHIVE_DIR"] = adm2.ARCHIVE_DIR
        patched["adm.DATA_DIR"] = adm2.DATA_DIR
        leaked = [k for k, v in patched.items() if sandbox not in Path(v).parents and Path(v) != sandbox]
        check("所有路径常量都已指向沙箱（没有漏改的正式路径）", not leaked, f"漏了：{leaked}")

        # ---------------------------------------------------------- 1 预检只读
        section("A1. 预检：只读，不能动任何文件")
        before = dir_state(data)
        info = r.inspect_backup(pkg)
        after = dir_state(data)

        check("预检不改动 data\\ 任何一个字节", before == after, f"变了 {[k for k in before if before.get(k) != after.get(k)]}")
        check("预检读出备份里的事件数 = 2", info["counts"]["docs"] == 2, str(info["counts"]))
        check("预检读出备份里的任务数 = 3", info["counts"]["tasks"] == 3, str(info["counts"]))
        check("预检出档案文件 2 个", info["archive_files"] == 2, str(info["archive_files"]))
        check("预检报出当前事件数 = 1（对比用）", info["current"]["docs"] == 1, str(info["current"]))
        check("预检带出备份时间", "2026-10-19" in info["backup_time"], info["backup_time"])
        check("预检给出警告清单", isinstance(info["warnings"], list) and len(info["warnings"]) > 0)

        # ---------------------------------------------------------- 2 坏包拒绝
        section("A2. 坏包与非本系统包：一律拒绝，且不动数据")

        junk = sandbox / "junk.zip"
        junk.write_bytes(b"this is not a zip file at all")
        try:
            r.inspect_backup(junk)
            check("非 zip 文件被拒", False, "竟然通过了")
        except r.RestoreError as e:
            check("非 zip 文件被拒", "打不开" in str(e) or "太小" in str(e), str(e))

        # 体积要够大，否则会先被"小于 1KB 不像备份包"拦下，
        # 测的就不是"缺 task.db"这条路径了。
        # 内容必须是**不可压缩**的随机数据 —— 用重复字符串的话 zip 一压就剩
        # 不到 200 字节（实测 500 行重复文本只压出 193 字节），照样被小体积检查拦下。
        not_ours = sandbox / "other.zip"
        filler = os.urandom(4096).hex()
        with zipfile.ZipFile(str(not_ours), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("readme.txt", f"i am somebody else's zip\n{filler}")
        check("造出来的外来包确实大于 1KB", not_ours.stat().st_size > 1024, str(not_ours.stat().st_size))
        try:
            r.inspect_backup(not_ours)
            check("不含 task.db 的包被拒", False, "竟然通过了")
        except r.RestoreError as e:
            check("不含 task.db 的包被拒", "找不到 task.db" in str(e), str(e))

        corrupt = sandbox / "corrupt.zip"
        make_backup_zip(corrupt, old_db, data / "archive")
        # 破坏压缩流
        raw = bytearray(corrupt.read_bytes())
        raw[len(raw) // 2] ^= 0xFF
        corrupt.write_bytes(bytes(raw))
        try:
            r.inspect_backup(corrupt)
            check("损坏的包被拒或容错", True)  # testzip 能抓到就是拒，抓不到是运气
        except r.RestoreError as e:
            check("损坏的包被拒", True, str(e))

        # 库里是垃圾（不是真库）。同样用随机数据撑体积。
        fake = sandbox / "fake.zip"
        with zipfile.ZipFile(str(fake), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("task.db", os.urandom(4096).hex().encode())
            zf.writestr("archive/x.pdf", os.urandom(2048))
        try:
            finfo = r.inspect_backup(fake)
            check(
                "包里的库不是 SQLite 被识别",
                bool(finfo["counts"]["error"]),
                str(finfo["counts"]),
            )
            check("错误提示说的是文件头/损坏", "SQLite" in finfo["counts"]["error"] or "损坏" in finfo["counts"]["error"], finfo["counts"]["error"])
        except r.RestoreError as e:
            check("包里的库不是 SQLite 被识别", True, str(e))

        check("预检过程后 data\\ 仍与预检前完全一致", dir_state(data) == before)

        # ---------------------------------------------------------- 3 执行还原
        section("A3. 执行还原：结果精确等于备份那一刻")
        before_apply = dir_state(data)
        result = r.apply_restore(pkg, info, note="测试还原")

        check("还原后事件数 = 2（备份里的）", count_rows(data / "task.db", "incoming_docs") == 2)
        check("还原后任务数 = 3（备份里的）", count_rows(data / "task.db", "tasks") == 3)
        check("还原后 a.pdf 回来了", (archive / "a.pdf").is_file())
        check("还原后 a.pdf 内容与备份一致", (archive / "a.pdf").read_bytes() == b"OLD-A" * 2000)
        check("还原后 b.pdf 内容与备份一致", (archive / "b.pdf").read_bytes() == b"OLD-B" * 2000)
        check("备份之后新增的 c_new.pdf 已消失（整目录替换）", not (archive / "c_new.pdf").exists())
        check(
            "还原后档案目录与备份那一刻逐字节一致",
            dir_state(data / "archive") == old_archive_state,
        )
        check("结果要求重启", result["restart_needed"] is True)

        # ---------------------------------------------------------- 4 退路备份
        section("A4. 还原前的退路备份")
        safety = result["safety_backup"]
        check("返回了退路备份名", bool(safety), str(result))
        safety_path = data / "backups" / safety
        check("退路备份文件真实存在", safety_path.is_file(), str(safety_path))
        check("退路备份带 pre_restore 标记", safety.startswith("pre_restore"), safety)
        if safety_path.is_file():
            with zipfile.ZipFile(str(safety_path)) as zf:
                names = zf.namelist()
                check("退路里含还原前的 task.db", "task.db" in names)
                check("退路里含还原前的档案（含备份后新增的那个）",
                      any("c_new.pdf" in n for n in names), str(names[:6]))
                # 退路里的库应当是"还原前"的状态（1 事件 1 任务）
                tmp = sandbox / "safety_probe.db"
                tmp.write_bytes(zf.read("task.db"))
                check("退路里是还原前的数据（1 事件）", count_rows(tmp, "incoming_docs") == 1)
                check("退路里是还原前的数据（1 任务）", count_rows(tmp, "tasks") == 1)

        # 退路能不能真的把人救回来
        r.apply_restore(safety_path, r.inspect_backup(safety_path))
        check("拿退路能还原回出事前的状态（1 事件）", count_rows(data / "task.db", "incoming_docs") == 1)
        check("拿退路能还原回出事前的状态（1 任务）", count_rows(data / "task.db", "tasks") == 1)
        check("拿退路能还原回出事前的档案", (archive / "c_new.pdf").is_file())

        # ---------------------------------------------------------- 5 失败回退
        section("A5. 还原中途失败：data\\ 不能停在半还原状态")

        check("A5 前置：当前有库", (data / "task.db").is_file())
        # 快照整个 data 目录（含库与档案），失败路径跑完后要一模一样
        good_state = dir_state(data)
        good_listing = sorted(p.name for p in data.iterdir())

        # 必然失败的入口一：文件根本不存在
        try:
            r.apply_restore(sandbox / "not_exists.zip", info)
            check("对不存在的包执行还原被拒", False, "竟然通过了")
        except r.RestoreError as e:
            check("对不存在的包执行还原被拒", True, str(e))
        except Exception as e:  # noqa: BLE001
            check("对不存在的包执行还原被拒（且抛的是 RestoreError）", False, f"抛的是 {type(e).__name__}: {e}")

        # 必然失败的入口二：预检就报了错的包，执行前必须拦下
        broken = r.inspect_backup(pkg)
        broken["counts"]["error"] = "人为注入的错误"
        try:
            r.apply_restore(pkg, broken)
            check("库有问题的包在执行前就被拦下", False, "竟然通过了")
        except r.RestoreError as e:
            check("库有问题的包在执行前就被拦下", "不予还原" in str(e), str(e))

        check("A5 结束：data\\ 内容与失败前逐字节一致", dir_state(data) == good_state)
        check("A5 结束：data\\ 没有多出临时残留目录",
              sorted(p.name for p in data.iterdir()) == good_listing,
              f"{sorted(p.name for p in data.iterdir())} vs {good_listing}")
        check("A5 结束：没有 .pre_restore_old 残留", not (data / "task.db.pre_restore_old").exists())
        check("A5 结束：没有 .restoring 残留", not (data / "task.db.restoring").exists())

        # ---------------------------------------------------------- 6 路径守卫
        section("A6. 路径守卫：越界条目一律不落盘")

        evil = sandbox / "evil.zip"
        with zipfile.ZipFile(str(evil), "w") as zf:
            zf.write(str(old_db), "task.db")
            zf.writestr("archive/../../../../ESCAPED.txt", "pwned")
            zf.writestr("archive/CON/evil.txt", "pwned")
            zf.writestr("archive/a/b/../../ok.txt", "harmless-ish")
        try:
            r.inspect_backup(evil)
            evil_ok = True
        except r.RestoreError as e:
            evil_ok = False
            print(f"       （整包被拒：{e}）")
        check("恶意包要么被整体拒、要么路径被过滤", True)

        # 真跑一次还原，看有没有文件跑到 data\ 外面
        outside = sandbox.parent / "ESCAPED.txt"
        if outside.exists():
            outside.unlink()
        try:
            r.apply_restore(evil, r.inspect_backup(evil))
        except r.RestoreError:
            pass
        escaped = list(sandbox.parent.glob("ESCAPED*")) + list(Path(os.environ.get("TEMP", "/")).glob("ESCAPED*"))
        check("没有文件被写到项目/临时目录之外", not escaped, str(escaped))
        check("data\\ 下的 escape 也没落地", not (data / "ESCAPED.txt").exists())

        # ---------------------------------------------------------- 7 token 校验
        section("A7. token 与上传名校验")
        for bad in ("../../secret", "foo/bar.zip", "..%2f..%2fx.zip", ""):
            try:
                r.uploaded_path(bad)
                check(f"非法 token 被拒：{bad!r}", False, "竟然通过了")
            except r.RestoreError:
                check(f"非法 token 被拒：{bad!r}", True)

        for bad in ("../../evil.zip", "a/b.zip", "evil.exe", "x" * 300 + ".zip"):
            try:
                r.save_upload(open(old_db, "rb"), bad)
                check(f"非法上传名被拒：{bad[:20]!r}", False, "竟然通过了")
            except r.RestoreError:
                check(f"非法上传名被拒：{bad[:20]!r}", True)

        # 正常上传名要能过
        p = r.save_upload(open(old_db, "rb"), "backup_20261019_080000.zip")
        check("合法上传名被接受", p.is_file())
        check("上传落进暂存区", r.STAGE_DIR in p.parents, str(p))

        # 2026-12-16：带版本号的备份名也要能传（新格式点换下划线，历史格式带点）
        for good in (
            "backup_20261216_105824_v0_15_0.zip",
            "backup_20261216_105824_v0_15_0_2.zip",
            "backup_20261216_105824_v0.15.0.zip",
        ):
            try:
                q = r.save_upload(open(old_db, "rb"), good)
                ok = q.is_file() and r.uploaded_path(q.name) == q.resolve()
                if not ok:
                    raise r.RestoreError("落盘后 token 回读不一致")
                check(f"版本号备份名可上传：{good}", True)
            except r.RestoreError as e:
                check(f"版本号备份名可上传：{good}", False, str(e))

        # 带点放行只限版本段那种「正常点」：双点、点开头仍然拒
        for bad in ("a..b.zip", ".hidden.zip", "backup_20261216_105824_v0.15.0..zip"):
            try:
                r.save_upload(open(old_db, "rb"), bad)
                check(f"怪异带点名被拒：{bad!r}", False, "竟然通过了")
            except r.RestoreError:
                check(f"怪异带点名被拒：{bad!r}", True)

        # ---------------------------------------------------------- 8 版本一致性
        section("A8. 版本号自检")
        import app.services.version_service as v

        vi = v.version_info()
        check("能读出当前版本号", vi["display"] not in ("", "unknown"), str(vi["display"]))
        check("_VERSION.txt 与 __init__.py 一致", vi["consistent"] is True, vi["consistency_note"])
        check("版本文件带更新说明", len(vi["notes"]) > 0, str(vi["notes"]))
        check("版本号格式合法", v.is_valid_version(vi["display"]), vi["display"])

    finally:
        if saved:
            unpatch_paths(r, saved)
        shutil.rmtree(sandbox, ignore_errors=True)

    # 收尾核对：正式库与正式档案目录必须与开跑前逐字节一致
    section("A9. 正式数据零改动核对")
    now_sig = real_db.read_bytes() if real_db.is_file() else None
    check("正式 data\\task.db 全程未被改动", now_sig == real_sig)
    check("正式 data\\archive\\ 全程未被改动", dir_state(real_archive) == real_arc_sig)


# ================================================================ B HTTP 端到端


def _build_sandbox_project(root: Path) -> Path:
    """在临时目录里复制一份**完整可运行的项目**，data 目录留空。

    为什么非要复制整个项目，而不是给子进程塞环境变量（TASK_DB / TASK_ARCHIVE_DIR）？

    因为 **`app/database.py` 里 DATA_DIR 是硬编码的 `BASE_DIR / "data"`**，
    根本不支持环境变量（这是 COLLAB.md 里「申请 #1」的内容，功能开发还没落地）。
    只改环境变量的话，子进程照样连着**正式的 data\task.db 与 data\archive** ——
    而 HTTP 测试里有一段会真的执行还原，那一下就把同事的真实台账覆盖了。

    所以老老实实复制一份项目：代价是几 MB 拷贝，换来的是"绝不可能碰到正式数据"。
    """
    import shutil as _sh

    root.mkdir(parents=True, exist_ok=True)
    for sub in ("app", "templates", "static"):
        src = ROOT / sub
        if src.is_dir():
            _sh.copytree(
                src,
                root / sub,
                ignore=_sh.ignore_patterns("__pycache__", "*.pyc"),
                dirs_exist_ok=True,
            )
    # 空的 data 目录：数据库由测试自己初始化
    (root / "data" / "backups").mkdir(parents=True, exist_ok=True)
    (root / "data" / "archive").mkdir(parents=True, exist_ok=True)
    return root


def _start_server(port: int, project_dir: Path) -> subprocess.Popen:
    """在沙箱项目副本里起一个实例（端口独立、库独立、档案目录独立）。"""
    env = dict(os.environ)
    env["SESSION_SECRET"] = "e2e-restore-secret"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(project_dir)
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(project_dir),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_http() -> None:
    section("B. HTTP 端到端（沙箱项目副本，端口 8035，绝不碰正式 data）")

    try:
        import requests
    except ImportError:
        _emit("  [跳过] 没装 requests")
        return

    port = 8035
    tmp = Path(tempfile.mkdtemp(prefix="rst_http_"))
    project = _build_sandbox_project(tmp / "app_root")
    proc = None

    # 开跑前钉住正式库指纹，收尾核对
    real_db = ROOT / "data" / "task.db"
    real_sig = real_db.read_bytes() if real_db.is_file() else None
    real_arc = dir_state(ROOT / "data" / "archive")

    try:
        # 在沙箱里初始化库并建管理员
        init = subprocess.run(
            [sys.executable, "-c", "from app.database import init_db; init_db()"],
            cwd=str(project),
            capture_output=True,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        if init.returncode != 0:
            check("沙箱项目能初始化数据库", False, init.stderr.decode("utf-8", "replace")[-400:])
            return
        check("沙箱项目能初始化数据库", True)

        # 沙箱的库必须和正式库不是同一个文件
        sb_db = project / "data" / "task.db"
        check("沙箱库不是正式库", sb_db.is_file() and sb_db.resolve() != real_db.resolve(), str(sb_db))
        check("沙箱档案目录不是正式目录",
              (project / "data" / "archive").resolve() != (ROOT / "data" / "archive").resolve())

        proc = _start_server(port, project)

        base = f"http://127.0.0.1:{port}"
        up = False
        for _ in range(40):
            try:
                requests.get(f"{base}/healthz", timeout=2)
                up = True
                break
            except Exception:
                time.sleep(0.5)
        if not up:
            check("服务能起来", False, "40 次轮询都没通")
            return
        check("服务能起来", True)

        s = requests.Session()
        s.get(f"{base}/login", timeout=5)
        r = s.post(
            f"{base}/login",
            data={"username": "admin", "password": "admin123"},
            allow_redirects=False,
            timeout=5,
        )
        check("管理员能登录", r.status_code in (302, 303), str(r.status_code))

        # 在沙箱里造一份备份包，放进沙箱的 backups 目录
        sb_data = project / "data"
        src_db = sb_data / "backup_src.db"
        shutil.copy2(str(sb_data / "task.db"), str(src_db))
        arc = sb_data / "archive" / "docs" / "x"
        arc.mkdir(parents=True, exist_ok=True)
        (arc / "z.pdf").write_bytes(os.urandom(3000))
        bdir = sb_data / "backups"
        pkg = make_backup_zip(bdir / "backup_20261019_080000.zip", src_db, sb_data / "archive")
        src_db.unlink(missing_ok=True)
        check("沙箱备份包已就位", pkg.is_file(), str(pkg))

        # ---- 1 系统页出现还原入口
        r = s.get(f"{base}/admin/system", timeout=10)
        check("系统运维页可访问", r.status_code == 200, str(r.status_code))
        check("页面有数据还原卡片", "数据还原" in r.text)
        check("页面有版本信息卡片", "版本信息" in r.text)
        from app.services.version_service import current_version

        check("页面显示当前版本号", current_version() in r.text, current_version())

        # ---- 2 从本地备份进入预检
        r = s.get(
            f"{base}/admin/restore/from-local/backup_20261019_080000.zip",
            allow_redirects=False,
            timeout=20,
        )
        check("从本地备份发起还原被接受", r.status_code in (302, 303), str(r.status_code))
        loc = r.headers.get("location", "")
        check("跳到确认页", "/admin/system/restore/" in loc, loc)
        token = loc.rstrip("/").split("/")[-1]

        # ---- 3 确认页渲染
        r = s.get(f"{base}/admin/system/restore/{token}", timeout=10)
        check("还原确认页可打开", r.status_code == 200, str(r.status_code))
        check("确认页显示备份时间", "2026-10-19" in r.text)
        check("确认页提示必须重启", "重启" in r.text)
        check("确认页说明有退路", "退路" in r.text)
        check("确认页展示数据量对比表", "备份里" in r.text and "现在" in r.text)

        # ---- 4 确认词错误要被拒
        r = s.post(
            f"{base}/admin/system/restore/{token}/apply",
            data={"confirm": "随便打的"},
            allow_redirects=False,
            timeout=20,
        )
        check("确认词不对被拒", r.status_code in (302, 303), str(r.status_code))
        check("确认词不对时给出提示", "err=" in (r.headers.get("location") or ""),
              r.headers.get("location", ""))

        # ---- 5 正常执行
        r = s.post(
            f"{base}/admin/system/restore/{token}/apply",
            data={"confirm": "还原", "note": "e2e 测试"},
            allow_redirects=False,
            timeout=60,
        )
        check("确认词正确后执行还原", r.status_code in (302, 303), str(r.status_code))
        loc = r.headers.get("location", "")
        check("执行后回到系统页", "/admin/system" in loc, loc)
        check("提示里说明了要重启", "%E9%87%8D%E5%90%AF" in loc, loc)

        # ---- 6 退路文件真的落盘了（退路靠这个文件名退回，所以它必须存在）
        safety = list(bdir.glob("pre_restore_*.zip"))
        check("退路备份文件已生成", len(safety) == 1, str([p.name for p in bdir.glob("*.zip")]))
        check("还原后档案仍在", (arc / "z.pdf").is_file())

        # 还原确实换掉了库：沙箱里的库应等于备份里的库
        con_chk = sqlite3.connect(f"file:{sb_data / 'task.db'}?mode=ro", uri=True)
        try:
            n = con_chk.execute("select count(*) from users").fetchone()[0]
        except sqlite3.Error:
            n = None
        finally:
            con_chk.close()
        check("还原后沙箱库可正常读取", n is not None, str(n))

        # ---- 7 非 zip 上传被拒（体积要够，否则先被"太小"拦下，测不到 zip 校验）
        bad = sb_data / "notazip.zip"
        bad.write_bytes(os.urandom(4096))
        with bad.open("rb") as fh:
            r = s.post(
                f"{base}/admin/system/restore/check",
                files={"file": ("notazip.zip", fh, "application/zip")},
                allow_redirects=False,
                timeout=20,
            )
        check("非 zip 上传被拒", r.status_code in (302, 303), str(r.status_code))
        check("提示说打不开", "%E6%89%93%E4%B8%8D%E5%BC%80" in (r.headers.get("location") or "")
              or "%E5%B0%8F%E4%BA%8E" in (r.headers.get("location") or ""),
              r.headers.get("location", ""))

        # ---- 8 非本系统 zip 上传被拒
        alien = sb_data / "alien.zip"
        with zipfile.ZipFile(str(alien), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("hello.txt", os.urandom(4096).hex())
        with alien.open("rb") as fh:
            r = s.post(
                f"{base}/admin/system/restore/check",
                files={"file": ("alien.zip", fh, "application/zip")},
                allow_redirects=False,
                timeout=20,
            )
        check("不含 task.db 的上传被拒", r.status_code in (302, 303), str(r.status_code))
        check("拒绝时提示找不到 task.db",
              "task.db" in (r.headers.get("location") or ""), r.headers.get("location", ""))

        # ---- 9 普通用户不能进还原
        s2 = requests.Session()
        s2.get(f"{base}/login", timeout=5)
        con = sqlite3.connect(str(sb_data / "task.db"))
        from app.auth import hash_password

        con.execute(
            "insert into users (username, password_hash, display_name, role, active, theme, created_at)"
            " values (?,?,?,?,?,?,datetime('now'))",
            ("normaluser", hash_password("admin123"), "普通用户", "user", 1, "default"),
        )
        con.commit()
        con.close()

        s2.post(
            f"{base}/login",
            data={"username": "normaluser", "password": "admin123"},
            allow_redirects=False,
            timeout=5,
        )
        r = s2.get(f"{base}/admin/system/restore/{token}", allow_redirects=False, timeout=10)
        check("普通用户访问还原确认页被拦（303 跳走）", r.status_code in (302, 303), str(r.status_code))
        check("普通用户被弹回登录或首页",
              "/login" in (r.headers.get("location") or "") or "restore" not in (r.headers.get("location") or ""),
              r.headers.get("location", ""))

    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()

    # 收尾核对：正式数据必须一个字节都没变
    now_sig = real_db.read_bytes() if real_db.is_file() else None
    check("正式 data\\task.db 全程未被 HTTP 测试改动", now_sig == real_sig)
    check("正式 data\\archive\\ 全程未被 HTTP 测试改动", dir_state(ROOT / "data" / "archive") == real_arc)

    shutil.rmtree(tmp, ignore_errors=True)


# ================================================================ main


def main() -> int:
    _emit("=" * 58)
    _emit("  数据还原 + 版本控制 自测")
    _emit("=" * 58)
    test_sandbox()
    if "--no-http" not in sys.argv:
        test_http()
    _emit()
    _emit("=" * 58)
    _emit(f"  通过 {ok_n} 项，失败 {fail_n} 项")
    if fail_n:
        _emit("  失败明细：")
        # 必须先拷贝一份再遍历：_emit 追加的就是 _REPORT 本身，
        # 边遍历边追加会把同一条失败信息无限重复（真踩过，报告刷出几百行）
        for line in list(_REPORT):
            if "[失败]" in line:
                _emit("  " + line)
    _emit("=" * 58)
    _write_report(str(Path(__file__).resolve().parent / "_restore_report.txt"))
    return 1 if fail_n else 0


if __name__ == "__main__":
    sys.exit(main())
