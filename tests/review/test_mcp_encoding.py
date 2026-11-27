"""MCP stdio 中文编码回归测试（只读，不改业务数据）。

背景：中文 Windows 下 Python 的管道 stdio 默认走系统 ANSI 代码页（cp936/GBK），
而 MCP 客户端按 UTF-8 收发，导致：
  ① 返回的中文标题/科室变成乱码；
  ② 中文 keyword 入参解出代理项，写出时报 surrogates not allowed。

本脚本用 PYTHONIOENCODING=cp936 精确模拟宿主启动环境，走完整 MCP 协议，
对返回字节做严格 UTF-8 解码并校验中文内容。

用法（项目根下）：
    .venv\\Scripts\\python.exe tests\\review\\test_mcp_encoding.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "mcp" / "server.py"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
MCP_JSON = Path("C:/Users/Y/.workbuddy/mcp.json")

PASS = 0
FAIL = 0


def check(label: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        print(f"  FAIL  {label}  {detail[:160]}")


def server_env() -> dict:
    """模拟 WorkBuddy 宿主：中文 Windows ANSI 代码页，不带任何 UTF-8 强制变量。"""
    env = dict(os.environ)
    for k in ("PYTHONIOENCODING", "PYTHONUTF8", "PYTHONCOERCECLOCALE",
              "LANG", "LC_ALL", "LC_CTYPE"):
        env.pop(k, None)
    # 默认复现中文 Windows ANSI 代码页；传 utf8 参数则模拟已按新配置启动的宿主
    env["PYTHONIOENCODING"] = (
        "utf-8" if "utf8" in sys.argv[1:] else "cp936"
    )
    # 令牌从宿主配置读取，不硬编码进测试文件
    try:
        cfg = json.loads(MCP_JSON.read_text(encoding="utf-8"))
        e = cfg["mcpServers"]["task-manager"]["env"]
        env["TASK_MCP_TOKEN"] = e.get("TASK_MCP_TOKEN", "")
        env["TASK_MCP_USER"] = e.get("TASK_MCP_USER", "flow_admin")
    except Exception:
        env["TASK_MCP_TOKEN"] = env.get("TASK_MCP_TOKEN", "")
    return env


def call_server() -> tuple[list[bytes], str]:
    """一次性发完所有消息再关 stdin，server 循环结束自然退出，避免阻塞读。"""
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "encoding-probe", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "list_overdue_tasks", "arguments": {"view": "main", "limit": 3}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "query_tasks",
                    "arguments": {"keyword": "巡检", "limit": 5}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "get_stats", "arguments": {}}},
    ]
    payload = b"".join(
        json.dumps(m, ensure_ascii=False).encode("utf-8") + b"\n" for m in msgs
    )
    proc = subprocess.Popen(
        [str(PY), str(SERVER)],
        cwd=str(ROOT), env=server_env(),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    out, err = proc.communicate(payload, timeout=45)
    return out.splitlines(), err.decode("utf-8", "replace")


def main() -> int:
    mode = "utf-8（新配置）" if "utf8" in sys.argv[1:] else "cp936/GBK（中文 Windows 默认）"
    print(f"=== MCP stdio 中文编码回归测试（宿主编码：{mode}）===\n")
    lines, errtext = call_server()

    print(f"收到 {len(lines)} 条 JSON-RPC 响应\n")
    check("响应条数 >= 5（initialize/tools.list/3 个 call）", len(lines) >= 5,
          f"实际 {len(lines)}；stderr 尾部: {errtext[-300:]}")

    # ① 严格 UTF-8 解码：cp936 输出一定在这里暴露
    decoded: list[str] = []
    bad_bytes = []
    for raw in lines:
        try:
            decoded.append(raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            bad_bytes.append(str(exc))
            decoded.append(raw.decode("utf-8", "replace"))
    check("所有响应字节可严格 UTF-8 解码（无 GBK 乱码）", bool(lines) and not bad_bytes,
          f"响应 {len(lines)} 行；{len(bad_bytes)} 行含非法 UTF-8 字节: {bad_bytes[:1]}")

    msgs = {}
    for text in decoded:
        if "\ufffd" in text and "result" not in text:
            continue
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and obj.get("id") is not None:
                msgs[obj["id"]] = obj
        except json.JSONDecodeError:
            pass
    has = len(msgs) >= 4
    check("JSON-RPC 消息可解析（协议流未被脏字符打断）", has,
          f"可解析 {len(msgs)} 条；服务端可能因 stdin 解码失败直接崩溃")

    def text_of(req_id: int) -> tuple[str, bool]:
        obj = msgs.get(req_id) or {}
        res = obj.get("result") or {}
        content = res.get("content") or []
        return (content[0].get("text", "") if content else ""), bool(res.get("isError"))

    def ck(label: str, ok: bool, detail: str = "") -> None:
        """服务端没响应时，一律判失败，不许空字符串混出假 PASS。"""
        check(label, has and ok, detail if has else "服务端无响应（stdin 解码崩溃）")

    # ② 中文 keyword 不再报错
    kw_text, kw_err = text_of(4)
    ck("中文 keyword「巡检」不返回 isError", not kw_err, kw_text[:200])
    ck("中文 keyword 结果不是编码异常", "UnicodeEncodeError" not in kw_text
       and "surrogates not allowed" not in kw_text, kw_text[:200])
    ck("中文 keyword 能匹配到含「巡检」的任务", "巡检" in kw_text, kw_text[:200])

    # ③ 逾期清单中文正常
    od_text, od_err = text_of(3)
    ck("逾期清单不含替换字符 U+FFFD", "\ufffd" not in od_text and "??" not in od_text,
       od_text[:200])
    ck("逾期清单中文可读（含「信息科」或「大杨」）",
       ("信息科" in od_text or "大杨" in od_text), od_text[:200])
    ck("逾期清单无 mojibake 特征字", "Ϣ" not in od_text and "锟" not in od_text,
       od_text[:200])

    # ④ 工具描述里的中文（tools/list）
    tl = msgs.get(2) or {}
    tl_raw = json.dumps(tl, ensure_ascii=False)
    ck("tools/list 中文描述正常", "任务" in tl_raw or "查询" in tl_raw,
       tl_raw[:160])

    # ⑤ 纯 ASCII 输出（最终免疫层）
    ascii_only = all(all(b < 128 for b in raw) for raw in lines)
    check("JSON-RPC 输出为纯 ASCII（ensure_ascii=True 免疫层）",
          bool(lines) and ascii_only,
          "无响应，或仍有非 ASCII 字节（说明只靠 reconfigure 兜底）")

    print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
    if errtext.strip():
        print("\n--- server stderr（尾部 400 字）---")
        print(errtext[-400:])
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
