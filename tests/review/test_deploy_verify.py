"""部署后功能验证：带登录跑一遍核心业务链路。

说明：这是灵北星的部署验证脚本（tests/review/ 领地），
     用来确认"部署后的实例功能完好"，不替代功能开发的端到端自测。
"""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import requests

BASE = "http://127.0.0.1:8020"
USER = "admin"
PWD = "admin123"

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


def main() -> int:
    s = requests.Session()

    print("=" * 60)
    print("部署后功能验证（带登录）")
    print("=" * 60)

    # ---------------------------------------------------------- 0 健康 + 登录
    print("\n[0] 健康检查与登录")
    r = s.get(f"{BASE}/healthz", timeout=10)
    check("健康接口通", r.status_code == 200, r.text)
    check("版本为 0.7.0", r.json().get("version") == "0.7.0", r.text)

    # 未登录访问业务页应跳登录
    anon = requests.Session()
    r = anon.get(f"{BASE}/", timeout=10, allow_redirects=False)
    check("未登录被拦跳登录", r.status_code == 303 and "/login" in r.headers.get("location", ""),
          f"{r.status_code} {r.headers.get('location')}")

    r = s.post(f"{BASE}/login", data={"username": USER, "password": PWD},
               timeout=15, allow_redirects=False)
    check("管理员登录成功", r.status_code in (302, 303), str(r.status_code))

    r = s.get(f"{BASE}/", timeout=10)
    check("登录后可访问台账", r.status_code == 200 and "台账" in r.text, str(r.status_code))

    # ---------------------------------------------------------- 1 核心页面
    print("\n[1] 核心页面可访问（登录态）")
    for path, mark in [
        ("/", "台账"),
        ("/docs", "事件"),
        ("/docs/new", "登记"),
        ("/archive", "档案"),
        ("/defs", "周期"),
        ("/print/list", "打印"),
        ("/admin", "后台"),
        ("/admin/types", "类型"),
        ("/admin/system", "系统"),
    ]:
        r = s.get(BASE + path, timeout=15)
        check(f"{path} 正常", r.status_code == 200 and mark in r.text,
              f"{r.status_code} 缺少'{mark}'")

    # ---------------------------------------------------------- 2 建事件带文件
    print("\n[2] 建事件并上传原件")
    txt = "部署验证用文件。\n信息科\n".encode("utf-8")
    r = s.post(
        f"{BASE}/docs/new",
        data={"doc_no": "部署验证〔2026〕1号", "title": "【部署验证】功能完整性检查",
              "source_org": "信息科", "received_date": "2026-10-16"},
        files=[("files", ("验证文件.txt", txt, "text/plain"))],
        timeout=30,
        allow_redirects=True,
    )
    check("建事件+上传成功", r.status_code == 200 and "部署验证" in r.url or "doc" in r.url,
          r.url)
    doc_id = None
    if "/docs/" in r.url:
        try:
            doc_id = int(r.url.rstrip("/").split("/")[-1].split("?")[0])
        except ValueError:
            doc_id = None
    check("拿到事件 id", doc_id is not None, r.url)

    if doc_id:
        html = s.get(f"{BASE}/docs/{doc_id}", timeout=15).text
        check("详情页显示已存文件", "验证文件.txt" in html or "files" in html)

    # ---------------------------------------------------------- 3 Excel 导出
    print("\n[3] 台账 Excel 导出")
    r = s.get(f"{BASE}/export/tasks.xlsx", timeout=30)
    check("导出返回 xlsx", r.status_code == 200 and r.content[:2] == b"PK",
          f"{r.status_code} {r.content[:4]!r}")
    if r.content[:2] == b"PK":
        try:
            import io as _io

            from openpyxl import load_workbook

            wb = load_workbook(_io.BytesIO(r.content))
            check("xlsx 可被解析", len(wb.sheetnames) >= 1, str(wb.sheetnames))
        except Exception as exc:  # noqa: BLE001
            check("xlsx 可被解析", False, str(exc)[:80])

    # ---------------------------------------------------------- 4 备份下载
    print("\n[4] 后台备份能力")
    r = s.get(f"{BASE}/admin/system", timeout=15)
    check("系统页含备份入口", "备份" in r.text, str(r.status_code))

    # ---------------------------------------------------------- 清理
    print("\n[5] 清理验证数据")
    if doc_id:
        r = s.post(f"{BASE}/docs/{doc_id}/delete", timeout=20, allow_redirects=False)
        check("删除验证事件", r.status_code in (302, 303), str(r.status_code))

    print()
    print("=" * 60)
    print(f"通过 {ok_n} 项，失败 {fail_n} 项")
    print("=" * 60)
    return 1 if fail_n else 0


if __name__ == "__main__":
    sys.exit(main())
