"""环境依赖体检脚本（只检查，不修改任何东西）。

用法（在项目根目录）：
    python deploy/check_env.py
或直接双击：
    deploy\\check_env.bat

输出：逐项检查结果 + 缺失项安装方法 + 退出码
    退出码 0 = 环境齐备，可以安装
    退出码 1 = 有缺失/风险项，需要先处理
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------- 配置

BASE_DIR = Path(__file__).resolve().parent.parent
REQUIRED_PY = (3, 10)
PORT = 8020

# Windows 中文环境下子进程输出多为 GBK，用 errors="replace" 兜住解码异常，
# 否则中文路径/中文提示会把脚本自己弄崩。
_SUBPROC = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace"}

# 必需依赖：import 名 -> pip 包名
REQUIRED_PKGS = [
    ("fastapi", "fastapi", "Web 框架"),
    ("uvicorn", "uvicorn[standard]", "ASGI 服务器"),
    ("sqlalchemy", "sqlalchemy", "ORM 数据库访问"),
    ("jinja2", "jinja2", "页面模板渲染"),
    ("multipart", "python-multipart", "表单与文件上传解析"),
    ("openpyxl", "openpyxl", "台账导出 Excel"),
]

OK = "  [OK]  "
BAD = "  [!!]  "
WARN = "  [??]  "

results: list[tuple[str, str, str]] = []  # (级别, 项目, 说明/建议)


def add(level: str, item: str, note: str = "") -> None:
    results.append((level, item, note))


def _fix_console() -> None:
    """让中文输出在 GBK 控制台下也不报 UnicodeEncodeError。

    Windows cmd 默认代码页 936，套接字输出非 ASCII 会抛异常把脚本打断。
    这里把 stdout/stderr 都换成 errors='replace' 的安全写法。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def line(char: str = "-", n: int = 62) -> None:
    print(char * n)


# ---------------------------------------------------------------- 检查项


def check_python() -> None:
    print("[1/6] Python 运行时")
    v = sys.version_info
    ver = f"{v.major}.{v.minor}.{v.micro}"
    print(f"      当前解释器: {sys.executable}")
    print(f"      版本: {ver}")

    if (v.major, v.minor) >= REQUIRED_PY:
        print(OK + f"Python 版本满足要求（需 >= {REQUIRED_PY[0]}.{REQUIRED_PY[1]}）")
        add("OK", "Python 版本", ver)
    else:
        print(BAD + f"Python 版本过低！需要 >= {REQUIRED_PY[0]}.{REQUIRED_PY[1]}，当前 {ver}")
        print("      安装方法：到 https://www.python.org/downloads/windows/ 下载")
        print(f"      3.11 或 3.12 的 64 位安装包，安装时务必勾选 Add Python to PATH")
        add("BAD", "Python 版本", f"当前 {ver}，需 >= {REQUIRED_PY[0]}.{REQUIRED_PY[1]}")

    if sys.maxsize > 2**32:
        print(OK + "64 位解释器")
    else:
        print(WARN + "32 位解释器（可用，但建议换 64 位）")
        add("WARN", "Python 位数", "32 位")

    # 是否有别的 python 在 PATH 里（避免装错解释器）
    try:
        out = subprocess.run(["where", "python"], timeout=10, **_SUBPROC).stdout.strip()
        paths = [p for p in out.splitlines() if p.strip()]
        if len(paths) > 1:
            print(WARN + f"PATH 里有多个 python（{len(paths)} 个），注意区分：")
            for p in paths[:5]:
                print(f"          {p}")
            add("WARN", "多解释器", f"PATH 下有 {len(paths)} 个 python")
    except Exception:
        pass

    # 当前解释器不在 PATH 里 —— 装 Python 时没勾 "Add to PATH"
    # 这不是致命问题（setup/install/check_env 三个 bat 都会扫常见安装目录），
    # 但如果不提前说出来，运维会以为是"没装 Python"。
    if shutil.which("python") is None and shutil.which("py") is None:
        print(WARN + "当前解释器不在 PATH 里（装 Python 时可能没勾 Add to PATH）")
        print("      安装脚本会自动扫描常见安装目录，通常能正常部署；")
        print("      但建议重新安装并勾选 Add python.exe to PATH，省去后续麻烦。")
        add("WARN", "PATH 缺失", "python / py 都不在 PATH")


def check_pip() -> None:
    print("\n[2/6] pip 包管理器")
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pip", "--version"], timeout=60, **_SUBPROC
        )
        if r.returncode == 0:
            print(OK + r.stdout.strip())
            add("OK", "pip", r.stdout.strip().split()[1] if r.stdout else "")
        else:
            raise RuntimeError(r.stderr.strip()[:200])
    except Exception as exc:
        print(BAD + f"pip 不可用：{exc}")
        print("      安装方法：python -m ensurepip --upgrade")
        add("BAD", "pip", str(exc)[:100])


def check_venv_module() -> None:
    print("\n[3/6] venv 模块（用于建独立虚拟环境）")
    try:
        import venv  # noqa: F401

        print(OK + "venv 模块可用")
        add("OK", "venv 模块", "可用")
    except Exception as exc:
        print(BAD + f"venv 不可用：{exc}")
        print("      安装方法：重新安装 Python 时勾选 pip 与 venv 组件；")
        print("      或将 Python 安装目录下的 Lib\\venv 找回来")
        add("BAD", "venv 模块", str(exc)[:100])


def check_packages() -> None:
    print("\n[4/6] 三方依赖包")
    missing: list[tuple[str, str, str]] = []
    for mod, pkg, desc in REQUIRED_PKGS:
        spec = importlib.util.find_spec(mod)
        if spec is None:
            print(BAD + f"{pkg:22} 未安装   （{desc}）")
            missing.append((mod, pkg, desc))
        else:
            ver = "?"
            try:
                m = __import__(mod)
                ver = getattr(m, "__version__", "?")
            except Exception:
                pass
            print(OK + f"{pkg:22} {ver:12} （{desc}）")

    if missing:
        add("BAD", "依赖包", f"缺 {len(missing)} 个：" + "、".join(p for _, p, _ in missing))
        print()
        print("      >>> 缺失依赖的安装方法 <<<")
        offline = BASE_DIR / "deploy" / "wheels"
        if offline.is_dir() and any(offline.glob("*.whl")):
            print(f"      检测到离线包目录：{offline}")
            print("      离线安装命令：")
            print(r"        .venv\Scripts\python.exe -m pip install --no-index "
                  r"--find-links=deploy\wheels -r requirements.txt")
        else:
            print("      未检测到 deploy\\wheels 离线包目录。")
            print("      有外网时（在线安装）：")
            print(r"        .venv\Scripts\python.exe -m pip install -r requirements.txt")
            print("      无外网时（需先在有网机器上执行，再把 wheels 目录拷过来）：")
            print(r"        python -m pip download -r requirements.txt -d deploy\wheels --only-binary=:all:")
        print()
        print("      【推荐】直接运行 deploy\\install.bat，它会自动判断在线/离线并装齐依赖。")
    else:
        add("OK", "依赖包", "6 个齐全")


def check_port() -> None:
    print(f"\n[5/6] 端口 {PORT} 可用性")
    in_use = False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1.5)
            in_use = s.connect_ex(("127.0.0.1", PORT)) == 0
    except Exception:
        pass

    if in_use:
        print(WARN + f"端口 {PORT} 已被占用（可能已有实例在跑，或别的程序占了）")
        try:
            r = subprocess.run(["netstat", "-ano"], timeout=20, **_SUBPROC)
            for ln in r.stdout.splitlines():
                if f":{PORT}" in ln and "LISTENING" in ln.upper():
                    print(f"          {ln.strip()}")
        except Exception:
            pass
        print("      处理方法：")
        print(f"        看上面 PID，用 taskkill /F /PID <PID> 结束占用进程")
        print(f"        或改端口：编辑 run.bat，把 --port {PORT} 改成别的（如 8021）")
        add("WARN", f"端口 {PORT}", "被占用")
    else:
        print(OK + f"端口 {PORT} 空闲，可用")
        add("OK", f"端口 {PORT}", "空闲")


def check_dirs() -> None:
    print("\n[6/6] 目录与写权限")
    ok_all = True
    for d in (BASE_DIR / "data", BASE_DIR / "data" / "archive"):
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".__wtest"
            probe.write_text("t", encoding="utf-8")
            probe.unlink()
            print(OK + f"可写：{d}")
        except Exception as exc:
            ok_all = False
            print(BAD + f"不可写：{d}  （{exc}）")
    if ok_all:
        add("OK", "目录写权限", "正常")
    else:
        add("BAD", "目录写权限", "有目录不可写")
        print("      处理方法：把项目放到非系统盘（如 D:\\taskhub），")
        print("      或右键程序目录 → 属性 → 安全 → 给当前用户完全控制权限。")

    # 关键文件是否在位
    print()
    for f, name in [
        ("requirements.txt", "依赖清单"),
        ("app/main.py", "应用入口"),
        ("run.bat", "启动脚本"),
    ]:
        p = BASE_DIR / f
        if p.exists():
            print(OK + f"{name}：{f}")
        else:
            print(BAD + f"{name} 缺失：{f}  —— 项目文件不完整！")
            add("BAD", name, f"缺 {f}")


# ---------------------------------------------------------------- 汇总


def summary() -> int:
    print("\n")
    line("=")
    print("  体检汇总")
    line("=")
    bad = [r for r in results if r[0] == "BAD"]
    warn = [r for r in results if r[0] == "WARN"]
    good = [r for r in results if r[0] == "OK"]

    print(f"  通过 {len(good)} 项，警告 {len(warn)} 项，缺失 {len(bad)} 项")

    if bad:
        print("\n  以下问题必须解决后才能安装：")
        for level, item, note in bad:
            print(f"    [缺失] {item}  {note}")
    if warn:
        print("\n  以下问题建议确认（不阻塞安装）：")
        for level, item, note in warn:
            print(f"    [警告] {item}  {note}")

    print()
    if bad:
        print("  结论：环境不满足，请按上面的提示补齐后再运行 install.bat")
        line("=")
        return 1
    print("  结论：环境满足要求，可以运行 deploy\\install.bat 开始部署")
    if warn:
        print("         （有警告项，请确认无碍）")
    line("=")
    return 0


def main() -> int:
    _fix_console()
    line("=")
    print("  任务管理系统 - 部署环境体检")
    print(f"  项目目录：{BASE_DIR}")
    line("=")
    print()
    check_python()
    check_pip()
    check_venv_module()
    check_packages()
    check_port()
    check_dirs()
    return summary()


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # noqa: BLE001
        print(f"\n[!!] 体检脚本自身出错：{exc}")
        code = 1
    # 让窗口停住，双击运行时能看到结果
    if os.environ.get("NO_PAUSE") != "1":
        try:
            input("\n按回车键关闭...")
        except EOFError:
            pass
    sys.exit(code)
