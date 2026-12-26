# -*- coding: utf-8 -*-
"""供应商列表「隔行浅底 + 行分割线」样式回归（纯静态断言，不碰数据库）。

只验证 2026-12-22 新增的这段 CSS：作用范围限定、配色走主题变量、
不覆盖全局 table.grid、不影响 A4 派单打印稿。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
RESULTS: list[tuple[bool, str]] = []


def check(name: str, ok: bool) -> None:
    RESULTS.append((bool(ok), name))
    print(("PASS " if ok else "FAIL ") + name)


css = (ROOT / "static" / "css" / "suppliers.css").read_text(encoding="utf-8")
app_css = (ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
shell = (ROOT / "templates" / "suppliers" / "_shell.html").read_text(encoding="utf-8")

# 新增段落：从「列表行辨识」注释到「A4 派单单打印」之前
start = css.find("列表行辨识")
end = css.find("/* A4 派单单打印 */")
block = css[start:end] if start >= 0 and end > start else ""

check("新增行辨识样式段存在", bool(block))
check("斑马纹用 nth-child(even)", "tbody tr:nth-child(even)" in block)
check("偶数行底色走主题变量", "background: var(--bg)" in block)
check("有行分割线", "tbody td { border-bottom: 1px solid var(--border)" in block)
check("表头有下边线", "thead th { border-bottom: 1px solid var(--border)" in block)
check("最后一行不画多余的线", "tr:last-child td { border-bottom: 0" in block)
check("hover 压过斑马纹", "tr:nth-child(n):hover" in block)
check("表格改为 collapse 让线连续", "border-collapse: collapse" in block)
rule_lines = [ln.strip() for ln in block.splitlines() if "{" in ln]
check("规则全部限定 .table-wrap", bool(rule_lines)
      and all(ln.startswith(".table-wrap") for ln in rule_lines))
check("没有写死十六进制颜色", not re.search(r"#[0-9a-fA-F]{3,8}\b", block))
check("全局 table.grid 未被改动", "table.grid tbody tr:hover { background: #FBFAF7; }" in app_css)
check("供应商页面引入 suppliers.css", "asset_url('css/suppliers.css')" in shell)

for name in ("dispatches", "ndas", "staffs"):
    tpl = (ROOT / "templates" / "suppliers" / f"{name}.html").read_text(encoding="utf-8")
    check(f"{name} 列表用 .table-wrap 且无 .grid", 'class="table-wrap"' in tpl and 'class="grid"' not in tpl)
for name in ("dispatch_print", "dispatch_electronic"):
    tpl = (ROOT / "templates" / "suppliers" / f"{name}.html").read_text(encoding="utf-8")
    check(f"{name} 打印稿不受行样式影响", 'class="table-wrap"' not in tpl)

bad = [n for ok, n in RESULTS if not ok]
print(f"\nRESULT {len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
if bad:
    print("FAILED:", " | ".join(bad))
    sys.exit(1)
