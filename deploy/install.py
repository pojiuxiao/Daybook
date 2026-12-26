"""部署安装脚本的执行体（由 install.bat 调用）。

职责：
  1. 再次确认环境（缺 Python 会在 bat 层拦下）
  2. 建虚拟环境 .venv（已存在则复用）
  3. 升级 pip
  4. 安装依赖：优先离线 wheels 目录，否则在线安装
  5. 生成 .env 配置（随机会话密钥 + 端口）
  6. 初始化数据库并建默认管理员
  7. 打印完成信息与后续步骤

用法：
    python deploy/install.py            # 标准安装
    python deploy/install.py --skip-venv   # 复用当前解释器（不建 venv）
    python deploy/install.py --offline     # 强制离线模式
    python deploy/install.py --online      # 强制在线模式

退出码：0 成功，1 失败
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
VENV_DIR = BASE_DIR / ".venv"
WHEELS_DIR = BASE_DIR / "deploy" / "wheels"
REQUIREMENTS = BASE_DIR / "requirements.txt"
ENV_FILE = BASE_DIR / ".env"

_SUBPROC = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace"}


def say(msg: str = "") -> None:
    print(msg, flush=True)


def head(step: str, title: str) -> None:
    say()
    say("=" * 62)
    say(f"  [{step}] {title}")
    say("=" * 62)


def _fix_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


# ---------------------------------------------------------------- 各步骤


def venv_python() -> Path:
    """返回 venv 里的 python 可执行路径，兼容 Windows 与 Linux 布局。

    Windows: .venv/Scripts/python.exe
    Linux/Mac: .venv/bin/python
    """
    win = VENV_DIR / "Scripts" / "python.exe"
    if win.exists():
        return win
    return VENV_DIR / "bin" / "python"


def step_venv(py: str, skip: bool) -> str:
    """建虚拟环境，返回该环境里的 python 可执行路径。"""
    head("1/6", "准备虚拟环境")
    if skip:
        say(f"  已跳过（使用当前解释器）：{py}")
        return py

    if VENV_DIR.exists() and venv_python().exists():
        say(f"  虚拟环境已存在，复用：{VENV_DIR}")
        return str(venv_python())

    say(f"  创建虚拟环境：{VENV_DIR}")
    r = subprocess.run([py, "-m", "venv", str(VENV_DIR)], timeout=300, **_SUBPROC)
    if r.returncode != 0:
        say(f"  [失败] 创建虚拟环境出错：\n{r.stdout}\n{r.stderr}")
        say("  提示：确认 Python 安装时包含 venv 组件（见 DEPENDENCIES.md）")
        raise SystemExit(1)

    vpy = venv_python()
    if not vpy.exists():
        say(f"  [失败] 虚拟环境创建后找不到 {vpy}")
        raise SystemExit(1)
    say("  [完成] 虚拟环境已创建")
    return str(vpy)


def step_pip(vpy: str) -> None:
    head("2/6", "升级 pip")
    r = subprocess.run(
        [vpy, "-m", "pip", "install", "--upgrade", "pip"],
        timeout=600,
        **_SUBPROC,
    )
    if r.returncode == 0:
        say("  [完成] pip 已是最新")
    else:
        say("  [警告] pip 升级失败（不阻塞，继续装依赖）")
        say(f"         {r.stdout[-500:]}{r.stderr[-500:]}")


def step_deps(vpy: str, mode: str) -> None:
    head("3/6", "安装三方依赖")
    if not REQUIREMENTS.exists():
        say(f"  [失败] 找不到 {REQUIREMENTS}")
        raise SystemExit(1)

    use_offline = False
    if mode == "offline":
        use_offline = True
    elif mode == "online":
        use_offline = False
    else:  # auto
        if WHEELS_DIR.is_dir() and any(WHEELS_DIR.glob("*.whl")):
            use_offline = True

    if use_offline:
        if not (WHEELS_DIR.is_dir() and any(WHEELS_DIR.glob("*.whl"))):
            say(f"  [失败] 离线模式，但 {WHEELS_DIR} 下没有 .whl 文件")
            say("         请在有网机器上执行：")
            say(r"           python -m pip download -r requirements.txt -d deploy\wheels --only-binary=:all:")
            raise SystemExit(1)
        n = len(list(WHEELS_DIR.glob("*.whl")))
        say(f"  离线安装（wheels 目录，共 {n} 个包）")
        cmd = [
            vpy, "-m", "pip", "install", "--no-index",
            f"--find-links={WHEELS_DIR}", "-r", str(REQUIREMENTS),
        ]
    else:
        say("  在线安装（从 pip 源下载）")
        cmd = [vpy, "-m", "pip", "install", "-r", str(REQUIREMENTS)]

    r = subprocess.run(cmd, timeout=1800, **_SUBPROC)
    if r.returncode != 0:
        say("  [失败] 依赖安装失败，输出如下：")
        say((r.stdout or "")[-2500:])
        say((r.stderr or "")[-2500:])
        if not use_offline:
            say()
            say("  如果是网络不通（内网服务器常见），请改走离线方式：")
            say("    1. 在有网机器上下载：")
            say(r"       python -m pip download -r requirements.txt -d deploy\wheels --only-binary=:all:")
            say("    2. 把整个 deploy\\wheels 目录拷到服务器")
            say("    3. 重新运行 install.bat（会自动改用离线包）")
        raise SystemExit(1)
    say("  [完成] 依赖安装成功")


def step_env_file(port: str) -> None:
    head("4/6", "生成配置文件")
    if ENV_FILE.exists():
        say(f"  已存在，保留原样：{ENV_FILE}")
        return
    secret = secrets.token_hex(32)
    content = (
        "# 任务管理系统 - 环境配置\n"
        "# 由 install.bat 自动生成。修改后需重启服务生效。\n"
        "# 注意：本文件含会话密钥，不要外传，不要提交到代码库。\n"
        "\n"
        "# 会话签名密钥（防 cookie 篡改）。换掉会让所有人重新登录。\n"
        f"SESSION_SECRET={secret}\n"
        "\n"
        "# 监听端口（改了要同步改 run.bat 里的 --port）\n"
        f"PORT={port}\n"
    )
    ENV_FILE.write_text(content, encoding="utf-8")
    say(f"  [完成] 已生成 {ENV_FILE}（含随机会话密钥）")
    say("  提示：如需换密钥，改 SESSION_SECRET 后重启即可（用户需重新登录）")


def step_database(vpy: str) -> None:
    head("5/6", "初始化数据库")
    r = subprocess.run(
        [vpy, "-m", "app.seed"], cwd=str(BASE_DIR), timeout=300, **_SUBPROC
    )
    out = (r.stdout or "") + (r.stderr or "")
    say("  " + out.strip().replace("\n", "\n  "))
    if r.returncode != 0:
        say("  [失败] 数据库初始化出错")
        raise SystemExit(1)
    say("  [完成] 数据库已就绪")


def step_verify(vpy: str) -> None:
    head("6/6", "自检")
    code = (
        "import importlib.util as u;"
        "mods=['fastapi','uvicorn','sqlalchemy','jinja2','multipart','openpyxl',"
        "'cryptography','qrcode','PIL'];"
        "miss=[m for m in mods if u.find_spec(m) is None];"
        "print('缺失:',miss) if miss else print('依赖齐全')"
    )
    r = subprocess.run([vpy, "-c", code], timeout=120, **_SUBPROC)
    say("  " + (r.stdout or "").strip())
    if "缺失: []" not in (r.stdout or "") and "依赖齐全" not in (r.stdout or ""):
        say("  [警告] 自检发现依赖不齐，请重跑 install.bat")

    # 确认 app 能被导入（真正的启动前验证）
    r2 = subprocess.run(
        [vpy, "-c", "from app.main import app; print('APP OK', app.version)"],
        cwd=str(BASE_DIR),
        timeout=180,
        **_SUBPROC,
    )
    out2 = ((r2.stdout or "") + (r2.stderr or "")).strip()
    say("  " + out2.replace("\n", "\n  "))
    if r2.returncode == 0 and "APP OK" in (r2.stdout or ""):
        say("  [完成] 应用可正常加载")
    else:
        say("  [警告] 应用加载异常，请检查上面输出")


# ---------------------------------------------------------------- 主流程


def main() -> int:
    _fix_console()
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable, help="基础 Python 解释器")
    ap.add_argument("--skip-venv", action="store_true", help="不建 venv，直接用当前解释器")
    ap.add_argument("--offline", action="store_true", help="强制离线安装")
    ap.add_argument("--online", action="store_true", help="强制在线安装")
    ap.add_argument("--port", default="8020", help="监听端口")
    args = ap.parse_args()

    mode = "auto"
    if args.offline:
        mode = "offline"
    elif args.online:
        mode = "online"

    say("=" * 62)
    say("  任务管理系统 - 部署安装")
    say(f"  项目目录：{BASE_DIR}")
    say(f"  基础解释器：{args.python}")
    say("=" * 62)

    vpy = step_venv(args.python, args.skip_venv)
    step_pip(vpy)
    step_deps(vpy, mode)
    step_env_file(args.port)
    step_database(vpy)
    step_verify(vpy)

    say()
    say("=" * 62)
    say("  安装完成")
    say("=" * 62)
    say()
    say("  下一步：")
    if sys.platform == "win32":
        say("    1. 启动服务：双击 run.bat（或执行 deploy\\install_service.bat 注册开机自启）")
    else:
        say("    1. 启动服务：./deploy/linux/run.sh")
        say("       （开机自启：sudo ./deploy/linux/install_service.sh）")
    say("    2. 浏览器访问：http://<服务器IP>:%s" % args.port)
    say("    3. 用初始账号登录：admin / admin123")
    say("    4. 【重要】登录后立刻到后台改掉初始密码！")
    say()
    say("  常见问题见 deploy\\DEPLOY_GUIDE.md（部署手册）")
    say("=" * 62)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as e:
        code = int(e.code or 0)
    except Exception as exc:  # noqa: BLE001
        say(f"\n[失败] 安装脚本出错：{exc}")
        import traceback

        traceback.print_exc()
        code = 1
    if os.environ.get("NO_PAUSE") != "1":
        try:
            input("\n按回车键关闭...")
        except EOFError:
            pass
    sys.exit(code)
