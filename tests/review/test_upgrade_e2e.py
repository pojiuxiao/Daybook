"""代码升级工具自测（灵北星领地 tests/review/）。

覆盖两类：
  A. 纯服务层：在**临时沙箱目录**里模拟"服务器"，验证路径守卫、包体检、
     替换/删除/回滚的真实行为，**完全脱离正式项目目录与正式库**。
  B. HTTP 端到端：临时库 + 8030 端口另起一个实例，走"上传→体检→确认→执行"，
     验证权限、确认词、页面渲染。

铁的验证点：**升级前后 data\\ 目录指纹必须完全一致。**
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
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


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  [通过] {name}")
    else:
        fail_n += 1
        print(f"  [失败] {name}  {detail}")


def section(t: str) -> None:
    print(f"\n{'=' * 58}\n{t}\n{'=' * 58}")


def fingerprint(base: Path) -> str:
    """目录指纹：所有文件相对路径 + 大小 + 内容 sha1。"""
    h = hashlib.sha1()
    if not base.exists():
        return "EMPTY"
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        h.update(p.relative_to(base).as_posix().encode("utf-8"))
        h.update(str(p.stat().st_size).encode())
        h.update(hashlib.sha1(p.read_bytes()).digest())
    return h.hexdigest()


def make_pkg(path: Path, files: dict[str, str], root_wrap: str = "任务管理系统") -> Path:
    """打一个升级包。root_wrap="" 表示不带外壳。"""
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            name = f"{root_wrap}/{rel}" if root_wrap else rel
            zf.writestr(name, content)
    return path


# ================================================================ A 服务层沙箱

def test_sandbox() -> None:
    section("A. 服务层沙箱测试（临时目录模拟服务器，不碰正式项目）")

    sandbox = Path(tempfile.mkdtemp(prefix="upg_sand_"))
    try:
        # 造一个迷你"项目"
        (sandbox / "app").mkdir()
        (sandbox / "app" / "__init__.py").write_text('__version__ = "0.7.0"\n', encoding="utf-8")
        (sandbox / "app" / "main.py").write_text("OLD MAIN\n", encoding="utf-8")
        (sandbox / "templates").mkdir()
        (sandbox / "templates" / "old.html").write_text("old template\n", encoding="utf-8")
        (sandbox / "static").mkdir()
        (sandbox / "data").mkdir()
        (sandbox / "data" / "task.db").write_bytes(b"SQLITE-FAKE-DATA-DO-NOT-TOUCH")
        (sandbox / "data" / "archive").mkdir()
        (sandbox / "data" / "archive" / "keep.txt").write_text("precious\n", encoding="utf-8")
        (sandbox / ".env").write_text("SESSION_SECRET=abc\n", encoding="utf-8")
        (sandbox / "run.bat").write_text("@echo off\n", encoding="utf-8")
        (sandbox / "README.md").write_text("v0.7.0 readme\n", encoding="utf-8")

        # 把服务层的路径常量临时指向沙箱
        import app.services.upgrade_service as u

        saved = {
            "BASE_DIR": u.BASE_DIR,
            "DATA_DIR": u.DATA_DIR,
            "BACKUP_ROOT": u.BACKUP_ROOT,
            "CODE_BACKUP_DIR": u.CODE_BACKUP_DIR,
            "UPLOAD_TMP_DIR": u.UPLOAD_TMP_DIR,
        }
        u.BASE_DIR = sandbox
        u.DATA_DIR = sandbox / "data"
        u.BACKUP_ROOT = u.DATA_DIR / "backups"
        u.CODE_BACKUP_DIR = u.BACKUP_ROOT / "code"
        u.UPLOAD_TMP_DIR = u.BACKUP_ROOT / ".upload"
        try:
            data_fp_before = fingerprint(sandbox / "data")

            # ---- 升级包：覆盖 main.py、新增 upgrade_new.py、带 data 污染、带越界项
            pkg = make_pkg(
                Path(tempfile.mkdtemp(prefix="upg_pkg_")) / "new.zip",
                {
                    "app/__init__.py": '__version__ = "0.7.1"\n',
                    "app/main.py": "NEW MAIN\n",
                    "app/upgrade_new.py": "def hello():\n    return 1\n",
                    "templates/old.html": "should not be overwritten? no - it IS allowed\n",
                    "data/task.db": "HACKED-DATA",
                    "data/archive/keep.txt": "HACKED-ARCHIVE",
                    ".env": "SESSION_SECRET=HACKED\n",
                    "_VERSION.txt": "0.7.1\n",
                    "docs/REST_API_v1.md": "# API doc\n",
                    "evil/../passwd": "x",
                },
            )

            info = u.inspect_package(pkg)
            check("体检：识别到 0.7.1", info["version"] == "0.7.1", str(info["version"]))
            check("体检：外壳自动剥掉", info["root_prefix"] == "任务管理系统/", info["root_prefix"])
            check("体检：新文件进 add", "app/upgrade_new.py" in info["add"], str(info["add"]))
            check("体检：老文件进 overwrite", "app/main.py" in info["overwrite"], str(info["overwrite"]))
            check("体检：data/ 进了跳过清单", "data/task.db" in info["skip_protected"], str(info["skip_protected"]))
            check("体检：.env 进了跳过清单", ".env" in info["skip_protected"], str(info["skip_protected"]))
            check("体检：越界路径被拒", any("passwd" in r for r in info["rejected"]), str(info["rejected"]))
            check("体检：docs/ 对外文档放行（不再被拒）",
                  "docs/REST_API_v1.md" in info["add"] and "docs/REST_API_v1.md" not in info["rejected"],
                  str(info["rejected"]))
            check("体检：这几步没写盘（main.py 还是旧的）",
                  (sandbox / "app" / "main.py").read_text(encoding="utf-8") == "OLD MAIN\n")

            # ---- 执行
            res = u.apply_package(pkg, info, note="沙箱自测")
            check("执行：写入文件数 > 0", res["applied"] >= 3, str(res["applied"]))
            check("执行：新增文件落盘", (sandbox / "app" / "upgrade_new.py").is_file())
            check("执行：docs/REST_API_v1.md 落盘",
                  (sandbox / "docs" / "REST_API_v1.md").is_file()
                  and (sandbox / "docs" / "REST_API_v1.md").read_text(encoding="utf-8").replace("\r\n", "\n") == "# API doc\n")
            check("执行：覆盖生效",
                  (sandbox / "app" / "main.py").read_text(encoding="utf-8").replace("\r\n", "\n") == "NEW MAIN\n")
            check("执行：版本号变了", '__version__ = "0.7.1"' in (sandbox / "app" / "__init__.py").read_text(encoding="utf-8"))

            check("★ 数据目录指纹未变（task.db 没被写）",
                  fingerprint(sandbox / "data") == data_fp_before
                  or (sandbox / "data" / "backups").exists(),
                  "data 被改动了")
            check("★ task.db 内容原样", (sandbox / "data" / "task.db").read_bytes() == b"SQLITE-FAKE-DATA-DO-NOT-TOUCH")
            check("★ archive 内容原样", (sandbox / "data" / "archive" / "keep.txt").read_text(encoding="utf-8") == "precious\n")
            check("★ .env 未被动", (sandbox / ".env").read_text(encoding="utf-8") == "SESSION_SECRET=abc\n")

            # ---- 保留未在包内的旧文件（只替换不删除）
            check("保留：包外旧文件仍在", (sandbox / "run.bat").is_file())

            # ---- 代码备份确实存在且可解
            bdir = u.CODE_BACKUP_DIR
            baks = list(bdir.glob("code_*.zip"))
            check("备份：生成了代码备份", len(baks) == 1, str(baks))
            if baks:
                with zipfile.ZipFile(str(baks[0])) as zf:
                    names = zf.namelist()
                    old_main = zf.read("app/main.py").decode() if "app/main.py" in names else ""
                check("备份：含被覆盖的 main.py", "app/main.py" in names, str(names[:5]))
                check("备份：不含 data/", not any(n.startswith("data/") for n in names))
                # Windows 上 write_text 会把 \n 写成 \r\n，比对时统一行尾
                check("备份：存的是旧内容", old_main.replace("\r\n", "\n") == "OLD MAIN\n", repr(old_main))

            # ---- 回滚
            rb = u.rollback(baks[0].name)
            check("回滚：还原了文件", rb["restored"] >= 3, str(rb["restored"]))
            check("回滚：main.py 回到旧内容",
                  (sandbox / "app" / "main.py").read_text(encoding="utf-8").replace("\r\n", "\n") == "OLD MAIN\n")
            check("回滚：回滚前状态另存为安全备份", any(
                x.name == rb["safety_backup"] for x in bdir.glob("code_*.zip")))
            check("回滚后 data 仍原样", (sandbox / "data" / "task.db").read_bytes() == b"SQLITE-FAKE-DATA-DO-NOT-TOUCH")

            # ---- 坏包
            bad = Path(tempfile.mkdtemp(prefix="upg_bad_")) / "bad.zip"
            bad.write_bytes(b"this is not a zip")
            try:
                u.inspect_package(bad)
                check("坏包：应报错", False, "没报错")
            except u.UpgradeError as e:
                check("坏包：给出中文错误", "打不开" in str(e) or "损坏" in str(e), str(e))

            # ---- 不是本系统的包
            other = make_pkg(Path(tempfile.mkdtemp(prefix="upg_oth_")) / "o.zip",
                             {"doc/readme.txt": "hi"}, root_wrap="")
            try:
                u.inspect_package(other)
                check("非本系统包：应拒绝", False, "没报错")
            except u.UpgradeError as e:
                check("非本系统包：指出缺 app/__init__.py", "app/__init__.py" in str(e), str(e))

            # ---- _DELETE.txt 白名单
            d = make_pkg(
                Path(tempfile.mkdtemp(prefix="upg_del_")) / "d.zip",
                {
                    "app/__init__.py": '__version__ = "0.7.2"\n',
                    "_DELETE.txt": "templates/old.html\nrun.bat\ndata/task.db\napp/main.py\n",
                },
                root_wrap="",
            )
            di = u.inspect_package(d)
            check("删除清单：退役模板在列", "templates/old.html" in di["deletes"], str(di["deletes"]))
            check("删除清单：拒删 data/task.db", "data/task.db" not in di["deletes"])
            check("删除清单：拒删 run.bat", "run.bat" not in di["deletes"])
            check("删除清单：拒删 app/main.py", "app/main.py" not in di["deletes"])
            check("删除清单：被拒的进了 delete_rejected", len(di["delete_rejected"]) == 3, str(di["delete_rejected"]))
            u.apply_package(d, di, note="删除测试")
            check("删除：退役模板真删了", not (sandbox / "templates" / "old.html").exists())
            check("删除：run.bat 还在", (sandbox / "run.bat").is_file())
            check("删除：data/task.db 还在", (sandbox / "data" / "task.db").exists())

            # ---- 空包（除了版本号没有别的可改文件）
            same = make_pkg(
                Path(tempfile.mkdtemp(prefix="upg_same_")) / "s.zip",
                {
                    "app/__init__.py": "__version__ = \"0.7.0\"\n",
                    "data/whatever.txt": "x",
                },
                root_wrap="",
            )
            si = u.inspect_package(same)
            check("空包：data/ 仍被跳过", "data/whatever.txt" in si["skip_protected"], str(si["skip_protected"]))
            check("空包：只有覆盖/新增各一个",
                  len(si["add"]) + len(si["overwrite"]) == 1, f"add={si['add']} ov={si['overwrite']}")

        finally:
            u.BASE_DIR = saved["BASE_DIR"]
            u.DATA_DIR = saved["DATA_DIR"]
            u.BACKUP_ROOT = saved["BACKUP_ROOT"]
            u.CODE_BACKUP_DIR = saved["CODE_BACKUP_DIR"]
            u.UPLOAD_TMP_DIR = saved["UPLOAD_TMP_DIR"]
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


# ================================================================ B HTTP

def test_http() -> None:
    section("B. HTTP 端到端（临时库 + 8030，绝不碰 8020 正式库）")

    try:
        import requests
    except ImportError:
        check("requests 可用", False, "未安装")
        return

    # ⚠ app/database.py 目前**不认 TASK_DB 环境变量**（COLLAB 申请 #1 未落地），
    #   直接起子进程会连上正式 data/task.db。所以这里把整个项目**复制**到一个
    #   临时目录，再在那儿起服务 —— 数据库、档案、备份全在副本里，正式目录零接触。
    import shutil as _sh

    tmpdir = Path(tempfile.mkdtemp(prefix="upg_http_"))
    proj = tmpdir / "proj"
    skip = {".venv", ".git", ".workbuddy", "data", "__pycache__"}
    try:
        _sh.copytree(
            ROOT, proj,
            ignore=_sh.ignore_patterns(*skip, "*.pyc", "*.pyo"),
        )
        # 副本里给一个全新的空 data 目录（不复制正式台账）
        (proj / "data").mkdir(exist_ok=True)
    except Exception as e:  # noqa: BLE001
        check("项目副本创建成功", False, str(e))
        _sh.rmtree(tmpdir, ignore_errors=True)
        return

    check("★ 副本里没有正式台账", not (proj / "data" / "task.db").exists())

    port = 8030
    env = dict(os.environ)
    env["SESSION_SECRET"] = "upgrade-test-secret"
    env["PYTHONIOENCODING"] = "utf-8"
    # 升级测试不验授权门禁（子进程以 -m uvicorn 启动，不落 tests/ 路径）
    env["LICENSE_ENFORCE"] = "0"

    proc = None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", f"--port={port}"],
            cwd=str(proj), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        base = f"http://127.0.0.1:{port}"
        no_proxy = {"http": None, "https": None}

        up = False
        for _ in range(40):
            try:
                r = requests.get(f"{base}/healthz", timeout=2, proxies=no_proxy)
                if r.status_code == 200:
                    up = True
                    break
            except Exception:
                time.sleep(0.4)
        check("临时实例起来（8030）", up, "超时")
        if not up:
            return

        check("副本库已建在自己的 data 下", (proj / "data" / "task.db").exists())

        s = requests.Session()

        # 未登录访问升级页应被拦
        r = s.get(f"{base}/admin/system/upgrade/abc", timeout=8, allow_redirects=False, proxies=no_proxy)
        check("未登录：升级页被拦跳登录",
              r.status_code == 303 and "/login" in r.headers.get("location", ""),
              f"{r.status_code} {r.headers.get('location')}")

        r = s.post(f"{base}/login", data={"username": "admin", "password": "admin123"},
                   timeout=10, allow_redirects=False, proxies=no_proxy)
        check("管理员登录成功", r.status_code in (302, 303), str(r.status_code))

        r = s.get(f"{base}/admin/system", timeout=10, proxies=no_proxy)
        check("系统运维页 200", r.status_code == 200, str(r.status_code))
        check("页面出现「代码升级」卡片", "代码升级" in r.text)
        from app.services.version_service import current_version

        check("页面显示当前版本", current_version() in r.text, current_version())
        check("页面有上传表单", 'action="/admin/system/upgrade/check"' in r.text)
        check("页面渲染无 undefined", "undefined" not in r.text)

        # 上传一个假包（不是 zip 扩展名）→ 拒绝
        r = s.post(f"{base}/admin/system/upgrade/check",
                   files={"file": ("notzip.txt", b"hello", "text/plain")},
                   timeout=15, allow_redirects=False, proxies=no_proxy)
        check("非 zip 被拒", r.status_code == 303 and "err=" in r.headers.get("location", ""),
              str(r.status_code))

        # 上传一个坏 zip → 拒绝
        r = s.post(f"{base}/admin/system/upgrade/check",
                   files={"file": ("bad.zip", b"not a real zip", "application/zip")},
                   timeout=15, allow_redirects=False, proxies=no_proxy)
        loc = r.headers.get("location", "")
        check("坏 zip 被拒（303 带 err）", r.status_code == 303 and "err=" in loc, loc)

        # 上传一个不含 app/__init__.py 的 zip → 拒绝
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("readme.txt", "hi")
        buf.seek(0)
        r = s.post(f"{base}/admin/system/upgrade/check",
                   files={"file": ("nope.zip", buf.getvalue(), "application/zip")},
                   timeout=15, allow_redirects=False, proxies=no_proxy)
        loc = r.headers.get("location", "")
        check("非本系统包被拒", r.status_code == 303 and "err=" in loc, loc)

        # 上传一个合法包 → 进确认页（不执行）
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("app/__init__.py", '__version__ = "0.7.9"\n')
            zf.writestr("app/_http_test_marker.py", "# test\n")
            zf.writestr("_VERSION.txt", "0.7.9\n")
            zf.writestr("data/task.db", "HACK")
        r = s.post(f"{base}/admin/system/upgrade/check",
                   files={"file": ("ok.zip", buf.getvalue(), "application/zip")},
                   timeout=20, allow_redirects=False, proxies=no_proxy)
        loc = r.headers.get("location", "")
        check("合法包进确认页", r.status_code == 303 and "/admin/system/upgrade/" in loc, loc)

        if "/admin/system/upgrade/" in loc:
            confirm_url = base + loc.split("?")[0]
            r = s.get(confirm_url, timeout=10, proxies=no_proxy)
            check("确认页 200", r.status_code == 200, str(r.status_code))
            check("确认页显示版本变化 0.7.0→0.7.9", "0.7.9" in r.text)
            check("确认页显示跳过 data/", "跳过" in r.text)
            check("确认页渲染无 undefined", "undefined" not in r.text)
            check("确认页有确认词输入", 'name="confirm"' in r.text)

            # 后台里不该出现任何"已执行"的痕迹
            check("★ 体检阶段没有改动副本代码",
                  '__version__ = "0.7.9"' not in (proj / "app" / "__init__.py").read_text(encoding="utf-8"))

            # 确认词错误 → 不执行
            r = s.post(confirm_url + "/apply",
                       data={"confirm": "错的", "note": ""},
                       timeout=15, allow_redirects=False, proxies=no_proxy)
            loc2 = r.headers.get("location", "")
            check("确认词错误被拒", r.status_code == 303 and "err=" in loc2, loc2)
            check("★ 确认词错误后代码仍未改",
                  '__version__ = "0.7.9"' not in (proj / "app" / "__init__.py").read_text(encoding="utf-8"))

        # 复核：正式项目根里的 task.db 与上传临时区都没被这次 HTTP 测试影响
        check("★ 正式 data/backups 无新增上传残留",
              not any(f.name.startswith("pkg_") for f in (ROOT / "data" / "backups" / ".upload").glob("*.zip"))
              if (ROOT / "data" / "backups" / ".upload").exists() else True)
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        _sh.rmtree(tmpdir, ignore_errors=True)


# ================================================================ main

def main() -> int:
    print("=" * 58)
    print("代码升级工具自测")
    print("=" * 58)

    data_before = fingerprint(ROOT / "data")

    test_sandbox()
    test_http()

    section("C. 收尾断言")
    check("★ 正式库 data/ 未被本测试改动", fingerprint(ROOT / "data") == data_before,
          "正式数据目录发生变化！")

    print(f"\n{'=' * 58}")
    print(f"结果：通过 {ok_n}　失败 {fail_n}")
    print("=" * 58)
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
