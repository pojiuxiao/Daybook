"""更新包真实性验证：拿旧部署包起一个 v0.7.0 副本，用更新包真升级一遍。

## 为什么必须真跑

「改动 11、新增 15」是我用 sha256 算出来的结论。但有两件事算不出来：

1. **升级服务眼里的"新增/覆盖"跟我的"新增/改动"不是一回事。**
   我是在当前项目上算的 —— 文件当然都在，于是全被判成"覆盖"。
   放到真的 v0.7.0 目录上跑，那 15 个新文件才会正确显示为"新增"。
   这两件事不一致，说明我必须在真环境里验一次，不能拿推理代替。

2. **升级执行本身有没有副作用。**
   更新包只含 26 个文件，执行时会覆盖它们；而 63 个未变文件**必须原封不动**。
   要是执行过程误伤到未变文件（比如某个白名单逻辑写得太宽），diff 比对根本发现不了 ——
   因为我拿的是"执行前后的项目"，而比对脚本比的是"旧包 vs 当前"。

所以这个脚本做三件事：
  ① 把旧部署包铺成一份真实的 v0.7.0 副本（连 data\ 都造上）
  ② 对它执行更新包（走 upgrade_service 的正式路径）
  ③ 三方比对：v0.7.0原样 / 升级前指纹 / 升级后结果
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OLD_PREFIX = "任务管理系统"
ok_n = 0
fail_n = 0
REPORT: list[str] = []


def emit(line: str = "") -> None:
    print(line)
    REPORT.append(line)


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok_n, fail_n
    if cond:
        ok_n += 1
        emit(f"  [通过] {name}")
    else:
        fail_n += 1
        emit(f"  [失败] {name}  {detail}")


def section(t: str) -> None:
    emit()
    emit("=" * 62)
    emit(t)
    emit("=" * 62)


def fingerprint(base: Path, skip_dirs: set[str] | None = None) -> dict[str, str]:
    """目录内容指纹：相对路径 -> sha256。"""
    skip_dirs = skip_dirs or set()
    out: dict[str, str] = {}
    if not base.exists():
        return out
    for fp in sorted(base.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(base).as_posix()
        if any(p in skip_dirs for p in rel.split("/")):
            continue
        h = hashlib.sha256()
        h.update(fp.read_bytes())
        out[rel] = h.hexdigest()
    return out


def main(old_pkg: Path, upd_pkg: Path) -> int:
    import app.services.upgrade_service as upg

    tmp = Path(tempfile.mkdtemp(prefix="upd_verify_"))
    try:
        # ---------------------------------------------------------- ① 铺 v0.7.0
        section("① 把旧部署包铺成真实的 v0.7.0 副本")
        stage = tmp / "old"
        stage.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(
            ["tar", "-xf", str(old_pkg), "-C", str(stage)],
            capture_output=True, text=True, timeout=120,
        )
        check("旧包解出成功", r.returncode == 0, r.stderr.strip()[:200])

        v70 = stage / OLD_PREFIX
        check("旧包项目根存在", v70.is_dir(), str(stage))

        # 造一份 data\（模拟服务器上真实存在的台账）
        data = v70 / "data"
        (data / "archive" / "docs" / "2026" / "doc1").mkdir(parents=True, exist_ok=True)
        (data / "backups" / "code").mkdir(parents=True, exist_ok=True)
        import sqlite3

        con = sqlite3.connect(str(data / "task.db"))
        con.execute("create table incoming_docs (id integer primary key, title text)")
        con.execute("create table tasks (id integer primary key, title text)")
        for i in range(3):
            con.execute("insert into incoming_docs (id,title) values (?,?)", (i + 1, f"事件{i+1}"))
        for i in range(5):
            con.execute("insert into tasks (id,title) values (?,?)", (i + 1, f"任务{i+1}"))
        con.commit()
        con.close()
        (data / "archive" / "docs" / "2026" / "doc1" / "a.pdf").write_bytes(b"OLD-FILE-CONTENT")
        (v70 / ".env").write_text("SESSION_SECRET=pretend-secret\nPORT=8020\n")
        (data / "task.db.pre" ).write_bytes(b"marker")

        check("v0.7.0 副本已就位", (v70 / "app" / "main.py").is_file())
        check("v0.7.0 版本号是 0.7.0",
              '__version__ = "0.7.0"' in (v70 / "app" / "__init__.py").read_text(encoding="utf-8"))
        check("v0.7.0 里没有 _VERSION.txt（那时还没引入）",
              not (v70 / "_VERSION.txt").is_file())
        check("v0.7.0 里没有 restore_service.py",
              not (v70 / "app" / "services" / "restore_service.py").is_file())

        # 指纹基线
        fp_before = fingerprint(v70)
        data_fp_before = fingerprint(data)
        env_before = (v70 / ".env").read_text(encoding="utf-8")
        emit(f"  v0.7.0 共 {len(fp_before)} 个文件（含 data 与 .env）")

        # ---------------------------------------------------------- ② 在真 0.7.0 上体检
        section("② 在真实的 v0.7.0 上做包体检")
        # 体检要在这个副本上跑，得把服务层的路径指过去
        saved = {
            "BASE_DIR": upg.BASE_DIR,
            "UPLOAD_TMP_DIR": upg.UPLOAD_TMP_DIR,
            "CODE_BACKUP_DIR": upg.CODE_BACKUP_DIR,
        }
        upg.BASE_DIR = v70
        upg.UPLOAD_TMP_DIR = v70 / "data" / "backups" / ".upload"
        upg.CODE_BACKUP_DIR = v70 / "data" / "backups" / "code"

        staged_pkg = v70 / "data" / "backups" / ".upload" / "update.zip"
        staged_pkg.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(upd_pkg), str(staged_pkg))

        try:
            info = upg.inspect_package(staged_pkg)
        except Exception as e:  # noqa: BLE001
            check("体检不抛异常", False, f"{type(e).__name__}: {e}")
            return 1

        check("体检不抛异常", True)
        check("识别出外壳目录", info["root_prefix"] == OLD_PREFIX + "/", repr(info["root_prefix"]))
        check("读出包内版本号 0.8.0", info["version"] == "0.8.0", info["version"])

        # 新增/覆盖的个数**从包内容现算**，不写死数字。
        # 一开始写死了 15，结果把打包工具自身排除掉之后变成 14，断言就红了 ——
        # 这种"因为做对了而失败"的假警报，比没有断言更耗人。
        with zipfile.ZipFile(str(staged_pkg)) as z:
            in_zip = {
                n[len(OLD_PREFIX) + 1:]
                for n in z.namelist()
                if n.startswith(OLD_PREFIX + "/") and not n.endswith("/")
            }
        # `_更新说明.txt` 是给"拿到 zip 的人"看的，不该落到服务器上，
        # 升级服务会把它列进 rejected —— 所以现算时要跟服务口径对齐，把它剔掉。
        note_file = "_更新说明.txt"
        deployable = in_zip - {note_file}
        exp_new = sorted(deployable - set(fp_before))
        exp_ovr = sorted(deployable & set(fp_before))
        check(f"识别出新增 {len(exp_new)} 个（v0.7.0 上确实没有）",
              sorted(info["add"]) == exp_new, f"算出 {len(exp_new)}，服务报 {len(info['add'])}")
        check(f"识别出覆盖 {len(exp_ovr)} 个",
              sorted(info["overwrite"]) == exp_ovr, f"算出 {len(exp_ovr)}，服务报 {len(info['overwrite'])}")
        check("没有既不新增也不覆盖的漏网文件",
              len(info["add"]) + len(info["overwrite"]) == len(deployable),
              f"应落盘 {len(deployable)}，服务认了 {len(info['add']) + len(info['overwrite'])}")
        check("包内文件 = 应落盘 + 更新说明",
              len(in_zip) == len(deployable) + 1, f"包内 {len(in_zip)}，应落盘 {len(deployable)}")
        check("不删任何文件", len(info["deletes"]) == 0, str(info["deletes"]))
        # `_更新说明.txt` 被判"拒绝"是**正确行为**：它是给拿到 zip 的人看的说明，
        # 不该落到服务器上变成一个越看越旧的过期文档。白名单只放行真正的程序文件。
        check("唯一被拒的是包内说明文件（正确）",
              info["rejected"] == ["_更新说明.txt"], str(info["rejected"]))
        check("data/ 零触碰", len(info["skip_protected"]) == 0, str(info["skip_protected"]))

        emit()
        emit("  升级服务眼中的【新增】（v0.7.0 上原本没有的）：")
        for f in info["add"]:
            emit(f"    + {f}")
        emit("  升级服务眼中的【覆盖】：")
        for f in info["overwrite"]:
            emit(f"    ~ {f}")

        # ---------------------------------------------------------- ③ 真执行升级
        section("③ 真执行升级（走 apply_package 正式路径）")
        try:
            result = upg.apply_package(staged_pkg, info, note="更新包真实性验证")
            check("升级执行成功", True)
            emit(f"  写入 {result['applied']} 个，删除 {result['deleted']} 个")
            emit(f"  代码备份：{result['backup']['name']}（{result['backup']['files']} 个文件）")
            emit(f"  台账快照：{result['db_note'].get('msg','')}")
        except Exception as e:  # noqa: BLE001
            check("升级执行成功", False, f"{type(e).__name__}: {e}")
            upg.BASE_DIR = saved["BASE_DIR"]
            return 1
        finally:
            upg.BASE_DIR = saved["BASE_DIR"]
            upg.UPLOAD_TMP_DIR = saved["UPLOAD_TMP_DIR"]
            upg.CODE_BACKUP_DIR = saved["CODE_BACKUP_DIR"]

        # ---------------------------------------------------------- ④ 验结果
        section("④ 验升级结果")
        check("版本号已变成 0.8.0",
              '__version__ = "0.8.0"' in (v70 / "app" / "__init__.py").read_text(encoding="utf-8"))
        check("_VERSION.txt 已落地", (v70 / "_VERSION.txt").is_file())
        check("restore_service.py 已落地", (v70 / "app" / "services" / "restore_service.py").is_file())
        check("restore.html 已落地", (v70 / "templates" / "admin" / "restore.html").is_file())
        check("make_release.bat 已落地", (v70 / "deploy" / "make_release.bat").is_file())
        check("速查单已落地", (v70 / "deploy" / "速查单_运维.md").is_file())

        check(".env 内容完全未变", (v70 / ".env").read_text(encoding="utf-8") == env_before)
        check("台账库仍可打开且条数不变", _count(v70 / "data" / "task.db", "incoming_docs") == 3)

        # ---- data\ 的正确断言
        #
        # 写这条断言时踩过一次坑：一开始拿"整个 data\ 指纹"直接比，
        # 结果报"升级过程碰了 data\"。查下去发现业务数据（task.db、archive/）
        # **一个字节都没变**，变的是升级工具自己写进去的：
        #   - backups\code\code_*.zip   升级前的代码备份（设计如此，是退路）
        #   - backups\.upload\*.zip     升级包的临时副本
        # 所以正确的口径是分两路看：**业务数据不许变，备份目录新增属正常。**
        after_all = fingerprint(v70 / "data")
        biz_before = {k: v for k, v in data_fp_before.items() if not k.startswith("backups/")}
        biz_after = {k: v for k, v in after_all.items() if not k.startswith("backups/")}
        check("业务数据（task.db + archive\\）逐字节未变", biz_before == biz_after,
              f"业务数据被改：{[k for k in biz_before if biz_before.get(k) != biz_after.get(k)]}")
        new_in_backups = sorted(set(after_all) - set(data_fp_before))
        emit(f"  backups\\ 下新增（升级工具自己写的退路，属正常）：")
        for k in new_in_backups:
            emit(f"    + {k}")
        check("升级前留了代码备份",
              any(k.startswith("backups/code/code_") for k in new_in_backups), str(new_in_backups))

        fp_after = fingerprint(v70)
        # 63 个未变文件必须原封不动
        touched = {k for k in fp_before if fp_before[k] != fp_after.get(k)}
        expected_touched = set(info["add"]) | set(info["overwrite"])
        unexpected = touched - expected_touched
        check("没有误伤未变文件", not unexpected, f"意外改动：{sorted(unexpected)[:8]}")

        # 未变文件必须一个不少地还在
        added_paths = set(info["add"]) | set(info["overwrite"])
        missing = {k for k in fp_before if k not in added_paths} - set(fp_after)
        check("未变文件一个都没丢", not missing, f"丢失：{sorted(missing)[:8]}")

        # ---------------------------------------------------------- ⑤ 与当前项目一致
        section("⑤ 升级结果与当前项目是否一致")
        cur = ROOT
        mismatch = []
        for rel in sorted(added_paths):
            a = v70 / rel
            b = cur / rel
            if not b.is_file():
                mismatch.append((rel, "当前项目里没有"))
            elif a.read_bytes() != b.read_bytes():
                mismatch.append((rel, "内容不同"))
        check(f"{len(added_paths)} 个更新文件与当前项目逐一字节一致", not mismatch,
              str(mismatch[:5]))

        # 更新包里绝不能出现的东西（出现了就是打包逻辑漏了，是严重事故）
        section("⑤b 更新包内容的安全性复核")
        with zipfile.ZipFile(str(staged_pkg)) as z:
            allnames = z.namelist()
        bad = [
            n for n in allnames
            if "/data/" in n or n.endswith("/data")
            or ".env" in n
            or ".venv" in n
            or "__pycache__" in n
            or ".pyc" in n
        ]
        check("包内无 data/、.env、.venv、__pycache__、.pyc", not bad, str(bad[:8]))
        check("包内无打包工具自身",
              not any("make_update_pkg" in n or "verify_update" in n for n in allnames),
              str([n for n in allnames if "make_update" in n]))
        check("包内含更新说明（给拿到 zip 的人看）",
              any(n.endswith("_更新说明.txt") for n in allnames))

        # ---------------------------------------------------------- ⑥ 新代码能起来吗
        section("⑥ 用升级后的副本起服务，确认能跑")
        r2 = subprocess.run(
            [sys.executable, "-c", "from app.main import app; print('IMPORT OK', app.version)"],
            cwd=str(v70), capture_output=True, text=True, timeout=90,
            env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"},
        )
        check("升级后的代码能正常导入", "IMPORT OK 0.8.0" in r2.stdout,
              (r2.stdout + r2.stderr)[-300:])

        emit()
        emit("=" * 62)
        emit(f"  通过 {ok_n} 项，失败 {fail_n} 项")
        emit("=" * 62)
        Path(ROOT / "dist" / "_verify_report.txt").write_text(
            "\n".join(REPORT), encoding="utf-8")
        return 1 if fail_n else 0

    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _count(db: Path, table: str) -> int:
    import sqlite3

    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return con.execute(f"select count(*) from {table}").fetchone()[0]
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return -1


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("用法：python verify_update.py <旧部署包> <更新包>")
        sys.exit(1)
    sys.exit(main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()))
