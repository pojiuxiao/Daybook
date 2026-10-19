"""事件文件存档功能的端到端自测。

跑之前先启动服务（run.bat 或 uvicorn --port 8020），然后：

    python tests/test_archive_e2e.py

脚本会自己造几份测试文件、走完整条链路，最后把测试数据清理掉，
不会在你正常的台账数据里留垃圾。
"""

from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path
from urllib.parse import unquote

import requests

# 保证能 import 到项目里的 app 包（脚本放 tests/ 下）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BASE = "http://127.0.0.1:8020"

PDF_BYTES = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)
PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000100ffff03000006000557bfabd400"
    "00000049454e44ae426082"
)
TXT_BYTES = "这是一份测试用的情况说明。\n医院信息科\n".encode("utf-8")
XML_BYTES = '<?xml version="1.0" encoding="UTF-8"?><root><item>自测</item></root>'.encode("utf-8")

passed, failed = [], []


def check(name: str, cond: bool, extra: str = "") -> None:
    (passed if cond else failed).append(name)
    print(f"  {'[通过]' if cond else '[失败]'} {name}{('  → ' + extra) if extra and not cond else ''}")


def preflight_cleanup() -> None:
    """开跑前清掉上次中断残留的自测数据（库里的 + 磁盘上的）。

    血的教训：某轮测试中途崩掉后，手工清库漏了 doc_files 表，
    下一轮 SQLite 把事件 id 复用给新事件，孤儿档案被"认领"，
    md5 去重把新上传全当成重复件 —— 测试假失败。所以自清必须
    连 doc_files 和磁盘目录一起清，做彻底。
    """
    import shutil
    import sqlite3

    conn = sqlite3.connect(Path(__file__).resolve().parent.parent / "data" / "task.db")
    cur = conn.cursor()
    ids = {r[0] for r in cur.execute("SELECT id FROM incoming_docs WHERE title LIKE '【自测】%'")}
    for i in ids:
        for sql in (
            "DELETE FROM doc_files WHERE doc_id = ?",
            "DELETE FROM task_logs WHERE task_id IN (SELECT id FROM tasks WHERE doc_id = ?)",
            "DELETE FROM task_phases WHERE task_id IN (SELECT id FROM tasks WHERE doc_id = ?)",
            "DELETE FROM tasks WHERE doc_id = ?",
            "DELETE FROM incoming_docs WHERE id = ?",
        ):
            cur.execute(sql, (i,))
    orphans = {
        r[0]
        for r in cur.execute(
            "SELECT f.id FROM doc_files f LEFT JOIN incoming_docs d ON d.id = f.doc_id "
            "WHERE d.id IS NULL"
        )
    }
    for fid in orphans:
        cur.execute("DELETE FROM doc_files WHERE id = ?", (fid,))
    conn.commit()
    conn.close()

    doomed = ids | orphans
    base = Path(__file__).resolve().parent.parent / "data" / "archive" / "docs"
    for d in base.glob("*/doc*"):
        m = re.fullmatch(r"doc(\d+)", d.name)
        if m and int(m.group(1)) in doomed:
            shutil.rmtree(d, ignore_errors=True)
    if ids or orphans:
        print(f"[预清理] 清掉上次残留：事件 {sorted(ids)}，孤儿文件 {sorted(orphans)}")


def main() -> int:
    preflight_cleanup()

    print("=" * 60)
    print("事件文件存档 · 端到端自测")
    print("=" * 60)

    # ---------------------------------------------------------- 0 健康检查
    print("\n[0] 服务健康检查")
    try:
        r = requests.get(f"{BASE}/healthz", timeout=5)
        check("服务在线", r.status_code == 200, r.text)
        check("版本号已更新到 0.6.1", r.json().get("version") == "0.6.1", r.text)
    except Exception as exc:  # noqa: BLE001
        print(f"  [失败] 服务连不上：{exc}")
        return 1

    # ---------------------------------------------------------- 1 新建事件 + 带着文件
    print("\n[1] 新增事件时直接存原件")
    r = requests.post(
        f"{BASE}/docs/new",
        data={
            "title": "【自测】关于开展信息系统安全自查的通知",
            "doc_no": "闽卫信〔2026〕99号",
            "source_org": "自测单位",
            "received_date": "2026-10-13",
            "deadline": "2026-11-13",
            "secrecy": "内部",
            "urgency": "普通",
            "supervisor": "院办督办",
            "summary": "自测用，跑完自动删除。",
            "uploader": "自测脚本",
            "category": "original",
        },
        files=[
            ("files", ("正式通知.pdf", PDF_BYTES, "application/pdf")),
            ("files", ("扫描件.png", PNG_BYTES, "image/png")),
        ],
        timeout=30,
        allow_redirects=True,
    )
    doc_url = r.url
    doc_id = int(doc_url.rstrip("/").split("/")[-1].split("?")[0])
    check("事件创建成功并带文件跳转", r.status_code == 200 and "up_ok=2" in doc_url, doc_url)
    check("页面提示已存档 2 个文件", "已存档 2 个文件" in r.text)
    check("详情页出现文件名", "正式通知.pdf" in r.text and "扫描件.png" in r.text)
    check("详情页出现原件存档区", "事件原件 / 附件存档" in r.text)

    # ---------------------------------------------------------- 2 详情页补传文件
    print("\n[2] 详情页补充上传（佐证 + 附件两类）")
    r = requests.post(
        f"{BASE}/docs/{doc_id}/files",
        data={"category": "evidence", "uploader": "大杨"},
        files=[("files", ("情况说明.txt", TXT_BYTES, "text/plain"))],
        timeout=30,
    )
    check("佐证材料补传成功", "up_ok=1" in r.url, r.url)
    check("分类显示为办理佐证", "办理佐证" in r.text)
    r = requests.post(
        f"{BASE}/docs/{doc_id}/files",
        data={"category": "attachment"},
        files=[("files", ("附件数据.xml", XML_BYTES, "application/xml"))],
        timeout=30,
    )
    check("附件补传成功", "up_ok=1" in r.url, r.url)

    # ---------------------------------------------------------- 3 重复文件识别
    print("\n[3] 内容相同的文件不重复存档")
    r = requests.post(
        f"{BASE}/docs/{doc_id}/files",
        data={"category": "attachment"},
        files=[("files", ("换个名字的通知.pdf", PDF_BYTES, "application/pdf"))],
        timeout=30,
    )
    check("识别出重复并跳过", "up_note=" in r.url and "跳过重复存档" in unquote(r.url), unquote(r.url))

    # ---------------------------------------------------------- 4 文件读取
    print("\n[4] 读取原文件（预览 / 下载）")
    files_html = requests.get(f"{BASE}/docs/{doc_id}", timeout=15).text
    # 从页面里抠出文件 id（下载链接形如 /docs/{doc}/files/{fid}）
    ids = sorted({int(i) for i in re.findall(rf"/docs/{doc_id}/files/(\d+)", files_html)})
    check("页面能列出 4 个文件的读取入口", len(ids) == 4, str(ids))

    pdf_id = inline_id = xml_id = None
    for fid in ids:
        head = requests.get(
            f"{BASE}/docs/{doc_id}/files/{fid}?mode=inline", stream=True, timeout=15
        )
        disp = unquote(head.headers.get("content-disposition", ""))
        head.close()
        if "inline" in disp:
            inline_id = fid
        if "正式通知.pdf" in disp:
            pdf_id = fid
        if "附件数据.xml" in disp:
            xml_id = fid

    check("PDF / 图片 / 文本走 inline 预览", inline_id is not None, str(inline_id))
    check("xml 等不支持预览的格式强制下载",
          xml_id is not None and xml_id != inline_id, f"xml_id={xml_id} inline_id={inline_id}")

    if pdf_id:
        got = requests.get(f"{BASE}/docs/{doc_id}/files/{pdf_id}", timeout=15).content
        check("下载内容与上传完全一致", got == PDF_BYTES, f"{len(got)} vs {len(PDF_BYTES)}")
        head = requests.get(f"{BASE}/docs/{doc_id}/files/{pdf_id}", stream=True, timeout=15)
        disp = unquote(head.headers.get("content-disposition", ""))
        head.close()
        check("下载头带原始中文文件名", "正式通知.pdf" in disp, disp)
    else:
        check("定位到 PDF 文件记录", False, "未找到")

    # 归属校验：用别的事件 id 去取这份文件，应被挡回
    r = requests.get(f"{BASE}/docs/{doc_id + 999}/files/{ids[0]}", timeout=15, allow_redirects=False)
    check("跨事件取文件被挡回", r.status_code == 303, str(r.status_code))

    # 不存在的文件 id 不应 500
    r = requests.get(f"{BASE}/docs/{doc_id}/files/999999", timeout=15, allow_redirects=False)
    check("访问不存在的文件记录不报错", r.status_code in (303, 304), str(r.status_code))

    # ---------------------------------------------------------- 5 打包下载
    print("\n[5] 整份事件打包下载")
    r = requests.get(f"{BASE}/docs/{doc_id}/files.zip", timeout=30)
    check("zip 返回成功", r.status_code == 200 and r.content[:2] == b"PK", str(r.status_code))
    try:
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        names = zf.namelist()
        check("zip 内有档案说明", "_档案说明.txt" in names, str(names))
        check("zip 内含全部 4 个文件", len([n for n in names if not n.startswith("_")]) == 4, str(names))
        check("zip 按分类分目录", any(n.startswith("事件原件/") for n in names), str(names))
        check("zip 内文件内容无损", zf.read("事件原件/正式通知.pdf") == PDF_BYTES)
    except zipfile.BadZipFile as exc:
        check("zip 可正常解析", False, str(exc))

    # ---------------------------------------------------------- 6 档案库
    print("\n[6] 档案库检索")
    r = requests.get(f"{BASE}/archive", timeout=15)
    check("档案库可访问", r.status_code == 200)
    check("档案库含上传的文件", "正式通知.pdf" in r.text)
    r = requests.get(f"{BASE}/archive", params={"kw": "信息系统安全"}, timeout=15)
    check("按关键字能检索到", "正式通知.pdf" in r.text)
    r = requests.get(f"{BASE}/archive", params={"kind": "image"}, timeout=15)
    check("按格式筛选生效", "扫描件.png" in r.text and "正式通知.pdf" not in r.text)
    r = requests.get(f"{BASE}/archive", params={"kw": "肯定查不到的关键字xyz"}, timeout=15)
    check("查不到时给出空态提示", "没有匹配的存档文件" in r.text)

    # ---------------------------------------------------------- 7 不合规文件被拦
    print("\n[7] 非法文件被拦截")
    r = requests.post(
        f"{BASE}/docs/{doc_id}/files",
        data={"category": "original"},
        files=[("files", ("木马.exe", b"MZ\x90\x00", "application/octet-stream"))],
        timeout=30,
    )
    check("非法扩展名被拒绝", "up_err=" in r.url and "不在允许范围内" in unquote(r.url), unquote(r.url))

    r = requests.post(
        f"{BASE}/docs/{doc_id}/files",
        data={"category": "original"},
        files=[("files", ("", b"", "application/octet-stream"))],
        timeout=30,
    )
    check("空文件被拒绝", "up_err=" in r.url, unquote(r.url))

    # ---------------------------------------------------------- 8 删除单个文件
    print("\n[8] 删除存档文件")
    before = requests.get(f"{BASE}/docs/{doc_id}", timeout=15).text
    target = re.findall(rf'action="/docs/{doc_id}/files/(\d+)/delete"', before)
    check("页面有删除入口（4 个）", len(target) == 4, str(target))
    if target:
        fid = int(target[0])
        r = requests.post(f"{BASE}/docs/{doc_id}/files/{fid}/delete", timeout=15)
        check("删除后有提示", "已删除存档文件" in unquote(r.url), unquote(r.url))
        after = requests.get(f"{BASE}/docs/{doc_id}", timeout=15).text
        check("删除后不再出现在页面", f"/docs/{doc_id}/files/{fid}?" not in after)
        check("删除后 zip 链接仍在（还剩 3 个）", "打包下载全部（3 个）" in after)

    # ---------------------------------------------------------- 9 存档目录与索引
    print("\n[9] 磁盘存档结构")
    from app.config import ARCHIVE_DIR

    ddir = ARCHIVE_DIR / "docs" / "2026" / f"doc{doc_id}"
    check("存档目录已按 年/事件 建立", ddir.is_dir(), str(ddir))
    check("目录内有档案目录索引", (ddir / "_事件档案目录.txt").is_file(), str(ddir))
    idx = (ddir / "_事件档案目录.txt").read_text(encoding="utf-8")
    check("索引里写明了事件标题", "信息系统安全自查" in idx)
    check("索引里写明了文号", "闽卫信〔2026〕99号" in idx)
    stored = [p for p in ddir.glob("*") if p.name != "_事件档案目录.txt"]
    check("磁盘上的文件数正确（4-1=3）", len(stored) == 3, str([p.name for p in stored]))
    check("没有残留 .part 临时文件", not list(ddir.glob("*.part")))
    check("磁盘上文件名保留了中文", any("正式通知" in p.name or "情况说明" in p.name for p in stored),
          str([p.name for p in stored]))

    # ---------------------------------------------------------- 10 删除事件清理磁盘
    print("\n[10] 删除事件时连带清理档案")
    r = requests.post(f"{BASE}/docs/{doc_id}/delete", timeout=20)
    check("事件删除成功", r.status_code == 200 and r.url.rstrip("/").endswith("/docs"), r.url)
    check("存档目录已清理", not ddir.exists(), str(ddir))
    r = requests.get(f"{BASE}/docs/{doc_id}", timeout=15, allow_redirects=False)
    check("事件页面已不可访问", r.status_code == 303, str(r.status_code))

    # ---------------------------------------------------------- 11 拆解项修改与删除
    print("\n[11] 拆解任务项的修改与删除")
    r = requests.post(
        f"{BASE}/docs/new",
        data={
            "title": "【自测】拆解项增删改验证用事件",
            "doc_no": "自测〔2026〕1号",
            "source_org": "自测单位",
            "received_date": "2026-10-13",
        },
        timeout=30,
    )
    doc2 = int(r.url.rstrip("/").split("/")[-1].split("?")[0])

    requests.post(
        f"{BASE}/docs/{doc2}/tasks",
        data={
            "title": ["任务甲：核对清单", "任务乙：报送材料"],
            "dept": ["信息科", "医保办"],
            "owner": ["大杨", "王主任"],
            "due": ["2026-10-20", "2026-10-21"],
            "priority": ["high", "mid"],
            "deliverable": ["核对表", "报送件"],
        },
        timeout=30,
    )
    page = requests.get(f"{BASE}/docs/{doc2}", timeout=15).text
    check("两条拆解项都已列出", "任务甲：核对清单" in page and "任务乙：报送材料" in page)

    dlg_tids = re.findall(rf'id="taskEdit-(\d+)"', page)
    del_tids = re.findall(rf'action="/docs/{doc2}/tasks/(\d+)/delete"', page)
    check("每条任务项都有修改弹窗", len(dlg_tids) == 2, str(dlg_tids))
    check("未开始的任务项都有删除入口", len(del_tids) == 2, str(del_tids))

    tid_a = int(dlg_tids[0])
    r = requests.post(
        f"{BASE}/docs/{doc2}/tasks/{tid_a}/update",
        data={
            "title": "任务甲：核对清单（已改）",
            "dept": "医保办",
            "owner": "李工",
            "due": "2026-10-25",
            "priority": "low",
            "deliverable": "核对表v2",
            "operator": "自测脚本",
        },
        timeout=30,
    )
    check("修改后回显成功提示", "已修改" in unquote(r.url) and "任务名称" in unquote(r.url), unquote(r.url))
    page = requests.get(f"{BASE}/docs/{doc2}", timeout=15).text
    check("列表显示新名称", "任务甲：核对清单（已改）" in page)
    check("列表不再有旧名称", "任务甲：核对清单<" not in page.replace("任务甲：核对清单（已改）", ""))

    td = requests.get(f"{BASE}/tasks/{tid_a}", timeout=15).text
    check("修改写入了办理记录", "修改了" in td and "完成时限" in td)
    check("新时限真正落到任务上（防 setattr 写错字段名）", "2026-10-25" in td, td[td.find("完成时限"):td.find("完成时限")+120])
    check("记录了经办人", "自测脚本" in td)

    r = requests.post(
        f"{BASE}/docs/{doc2}/tasks/{tid_a}/update",
        data={
            "title": "任务甲：核对清单（已改）", "dept": "医保办", "owner": "李工",
            "due": "2026-10-25", "priority": "low", "deliverable": "核对表v2",
        },
        timeout=30,
    )
    check("没改动时不产生提示与日志", "msg=" not in r.url, unquote(r.url))

    tid_b = int(dlg_tids[1])
    r = requests.post(f"{BASE}/docs/{doc2}/tasks/{tid_b}/delete", timeout=30)
    check("删除后有提示", "已删除任务项" in unquote(r.url), unquote(r.url))
    page = requests.get(f"{BASE}/docs/{doc2}", timeout=15).text
    check("删除后列表里没有它", "任务乙：报送材料" not in page)

    # 已开始办理的不允许删
    requests.post(
        f"{BASE}/tasks/{tid_a}/status",
        data={"to": "doing", "operator": "自测脚本", "note": "开始办理"},
        timeout=30,
    )
    r = requests.post(f"{BASE}/docs/{doc2}/tasks/{tid_a}/delete", timeout=30)
    check("已开始办理的任务项禁止删除", "已开始办理" in unquote(r.url), unquote(r.url))
    page = requests.get(f"{BASE}/docs/{doc2}", timeout=15).text
    check("被禁删的任务项还在列表里", "任务甲：核对清单（已改）" in page)

    # 清理自测数据（任务已在办理中，只能从库里摘掉）
    import sqlite3

    conn = sqlite3.connect(Path(__file__).resolve().parent.parent / "data" / "task.db")
    conn.execute(
        "DELETE FROM task_logs WHERE task_id IN (SELECT id FROM tasks WHERE doc_id=?)", (doc2,)
    )
    conn.execute("DELETE FROM tasks WHERE doc_id=?", (doc2,))
    conn.execute("DELETE FROM incoming_docs WHERE id=?", (doc2,))
    conn.commit()
    conn.close()
    check("自测数据已清理", True)

    # ---------------------------------------------------------- 12 办理阶段管理
    print("\n[12] 办理阶段的新增 / 编辑 / 排序 / 删除")
    r = requests.post(
        f"{BASE}/docs/new",
        data={
            "title": "【自测】阶段管理验证用事件",
            "doc_no": "自测〔2026〕2号",
            "source_org": "自测单位",
            "received_date": "2026-10-13",
        },
        timeout=30,
    )
    doc3 = int(r.url.rstrip("/").split("/")[-1].split("?")[0])
    requests.post(
        f"{BASE}/docs/{doc3}/tasks",
        data={
            "title": ["多阶段推进任务"], "dept": ["医保办"], "owner": ["李工"],
            "due": ["2026-11-10"], "priority": ["high"], "deliverable": ["问题清单"],
        },
        timeout=30,
    )
    page = requests.get(f"{BASE}/docs/{doc3}", timeout=15).text
    tid_c = int(re.findall(r'href="/tasks/(\d+)"', page)[0])

    td = requests.get(f"{BASE}/tasks/{tid_c}", timeout=15).text
    check("无阶段任务显示空态与新增入口", "还没有阶段" in td and "新增阶段" in td)

    for name, due in [("阶段一：核查", "2026-10-20"), ("阶段二：比对", "2026-10-25"), ("阶段三：报送", "2026-10-30")]:
        requests.post(
            f"{BASE}/tasks/{tid_c}/phases/add",
            data={"name": name, "owner": "李工", "due": due, "operator": "自测脚本"},
            timeout=30,
        )
    td = requests.get(f"{BASE}/tasks/{tid_c}", timeout=15).text
    check("三个阶段都已建立", all(n in td for n in ("阶段一：核查", "阶段二：比对", "阶段三：报送")))
    check("新增阶段写入办理记录", "新增阶段" in td)
    pids = re.findall(r'id="phaseEdit-(\d+)"', td)
    check("每个阶段有编辑弹窗", len(pids) == 3, str(pids))
    # 防回归：阶段连线不得再使用与通用样式冲突的类名（曾因 .empty 的
    # padding 40px 把 2px 连线撑成 80px 灰块，CR：类名撞车）
    check("阶段连线类名不与通用样式冲突", "seg empty" not in td and "seg hidden" not in td)

    r = requests.post(
        f"{BASE}/tasks/{tid_c}/phases/{pids[1]}/update",
        data={"name": "阶段二：比对（改）", "owner": "王主任", "due": "2026-10-28",
              "deliverable": "比对表", "operator": "自测脚本"},
        timeout=30,
    )
    check("编辑阶段有成功提示", "已修改" in unquote(r.url) and "名称" in unquote(r.url), unquote(r.url))
    td = requests.get(f"{BASE}/tasks/{tid_c}", timeout=15).text
    check("编辑后的阶段名已生效", "阶段二：比对（改）" in td)
    check("阶段改动写入办理记录", "修改阶段" in td)

    # 排序：把阶段三上移一位
    requests.post(
        f"{BASE}/tasks/{tid_c}/phases/{pids[2]}/move", data={"dir": "up"}, timeout=30
    )
    td = requests.get(f"{BASE}/tasks/{tid_c}", timeout=15).text
    # 弹窗区从"新增阶段"对话框开始，步骤条区域只看它前面的部分
    dlg_start = td.find('<dialog id="phaseAddDlg"')
    steps_html = td[:dlg_start] if dlg_start > 0 else td
    order = re.findall(r'<div class="name">([^<]*)</div>', steps_html)
    check("上移后顺序生效", order[:3] == ["阶段一：核查", "阶段三：报送", "阶段二：比对（改）"], str(order))
    check("调整顺序写入办理记录", "调整阶段顺序" in td)

    # 标记阶段一完成 → 进度自动回算 1/3
    requests.post(
        f"{BASE}/tasks/{tid_c}/phase/{pids[0]}", data={"status": "done"}, timeout=30
    )
    td = requests.get(f"{BASE}/tasks/{tid_c}", timeout=15).text
    check("阶段完成后进度自动回算 33%", "33%" in td, f"进度区含33%：{'33%' in td}")

    # 删除一个阶段 → 进度按剩余重算 1/2
    r = requests.post(f"{BASE}/tasks/{tid_c}/phases/{pids[1]}/delete", timeout=30)
    check("删除阶段有提示", "已删除阶段" in unquote(r.url), unquote(r.url))
    td = requests.get(f"{BASE}/tasks/{tid_c}", timeout=15).text
    check("删除后阶段列表更新（弹窗也没了）", f'id="phaseEdit-{pids[1]}"' not in td)
    check("删除后进度重算 50%", "50%" in td)

    # 归档后锁定阶段管理
    for to in ("doing", "reviewing", "done", "archived"):
        requests.post(
            f"{BASE}/tasks/{tid_c}/status",
            data={"to": to, "operator": "自测脚本", "note": "自测推进"},
            timeout=30,
        )
    r = requests.post(
        f"{BASE}/tasks/{tid_c}/phases/add", data={"name": "不该加上的阶段"}, timeout=30
    )
    check("归档后禁止新增阶段", "已归档闭环" in unquote(r.url), unquote(r.url))
    td = requests.get(f"{BASE}/tasks/{tid_c}", timeout=15).text
    check("归档后页面隐藏阶段管理入口", 'data-edit="phaseAddDlg"' not in td and "step-ops" not in td)

    # 清理自测数据（任务已归档，只能从库里摘掉）
    import sqlite3

    conn = sqlite3.connect(Path(__file__).resolve().parent.parent / "data" / "task.db")
    cleanups = [
        ("DELETE FROM task_phases WHERE task_id = ?", tid_c),
        ("DELETE FROM task_logs WHERE task_id = ?", tid_c),
        ("DELETE FROM tasks WHERE id = ?", tid_c),
        ("DELETE FROM tasks WHERE doc_id = ?", doc3),
        ("DELETE FROM incoming_docs WHERE id = ?", doc3),
    ]
    for sql, key in cleanups:
        conn.execute(sql, (key,))
    conn.commit()
    conn.close()
    check("自测数据已清理", True)

    # ---------------------------------------------------------- 汇总
    print("\n" + "=" * 60)
    print(f"通过 {len(passed)} 项，失败 {len(failed)} 项")
    if failed:
        for name in failed:
            print(f"  失败：{name}")
    print("=" * 60)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
