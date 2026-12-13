"""打印输出与导出。"""

from __future__ import annotations

import io
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy.orm import Session

from app.auth import require_module
from app.database import get_db
from app.models import Department, IncomingDoc, Task, TaskDef, User
from app.qparams import qint
from app.services import doc_service as docsvc
from app.services import task_service as svc
from app.templating import templates

router = APIRouter(tags=["print"], dependencies=[Depends(require_module("print"))])


@router.get("/print/center")
def print_center(
    request: Request,
    db: Session = Depends(get_db),
    mode: str = "all",
    year: str = "",
    dept: str = "",
    status: str = "",
    kw: str = "",
    view: str = "all",
    doc_id: str = "",
    def_id: str = "",
    topic: str = "",
    depts: str = "",
    owners: str = "",
):
    """打印中心主页：先查、先看、再打印。

    四种查询模式：
    - all：年度台账（沿用年度/科室/状态/关键字/视图筛选）
    - event：按事件（事件单位+文号+标题），列出该事件拆出的全部任务
    - def：按周期任务定义，列出该定义生成的所有期次实例
    - topic：按专题（2026-12-09），一条工作线上的全部事件及其任务，可打成一本专题册
    各种模式都复用 query_tasks，普通用户仍只看到本科室相关任务。
    表格内任务名称可点进详情，行内「详情 / 打印」分别进任务详情与单任务打印稿。
    """
    user = request.state.user
    viewer_dept = svc.viewer_dept_for(user)

    # 下拉数据源：事件按收文日期倒序，最近 200 条 + 当前已选那条（避免下拉爆炸）
    docs = (
        db.query(IncomingDoc)
        .order_by(IncomingDoc.received_date.desc().nullslast(), IncomingDoc.id.desc())
        .limit(200)
        .all()
    )
    defs = db.query(TaskDef).order_by(TaskDef.active.desc(), TaskDef.name).all()

    selected_doc = qint(doc_id)
    selected_def = qint(def_id)

    tasks: list = []
    scope = ""
    if mode == "event":
        # 未选事件时保持 event 模式，让页面渲染事件下拉框（不能被 else 重置成 all）
        if selected_doc:
            doc = db.get(IncomingDoc, selected_doc)
            if doc:
                tasks = svc.query_tasks(db, doc_id=selected_doc, view="all", include_archived=True, viewer_dept=viewer_dept, viewer_user=user)
                scope = "事件：" + ((doc.doc_no + " ") if doc.doc_no else "") + doc.title
    elif mode == "def":
        # 未选周期任务时保持 def 模式，让页面渲染周期下拉框
        if selected_def:
            defn = db.get(TaskDef, selected_def)
            if defn:
                tasks = svc.query_tasks(db, def_id=selected_def, view="all", include_archived=True, viewer_dept=viewer_dept, viewer_user=user)
                scope = "周期任务：" + defn.name
    elif mode == "topic":
        # 按专题（2026-12-09）：一条工作线上的事件及其任务。
        # 未选专题时保持 topic 模式，让页面渲染专题下拉，而不是落回年度台账。
        if topic:
            bundle = docsvc.topic_bundle(db, topic, user)
            # 摊平成一张任务表：事件本身在「打印专题册」里出，中心页只做核对
            tasks = [t for d in bundle["docs"] for t in d.print_tasks]
            scope = (
                f"专题：{bundle['topic']}　·　{bundle['doc_count']} 个事件 / "
                f"{bundle['task_count']} 项任务（在办 {bundle['open_count']}）"
            )
    elif mode == "summary":
        # 按责任科室 / 责任人汇总：沿用年度台账筛选与可见性规则，再在 Python 层分组
        y = qint(year) or date.today().year
        tasks = svc.query_tasks(
            db, year=y, dept=dept, status=status, keyword=kw, view=view,
            viewer_dept=viewer_dept, viewer_user=user,
        )
        scope = f"{y} 年度 · 按责任科室 / 责任人汇总"
    else:
        mode = "all"
        y = qint(year) or date.today().year
        tasks = svc.query_tasks(
            db, year=y, dept=dept, status=status, keyword=kw, view=view, viewer_dept=viewer_dept
        )

    return templates.TemplateResponse(
        request,
        "print/center.html",
        {
            "mode": mode,
            "year": qint(year) or date.today().year,
            "dept": dept,
            "status": status,
            "kw": kw,
            "view": view,
            "doc_id": selected_doc or "",
            "def_id": selected_def or "",
            "topic": topic,
            # 专题下拉：名称 + 事件数（按当前用户可见事件统计，与点进去的条数同口径）
            "topic_list": docsvc.topic_overview(db, user) if mode == "topic" else [],
            "docs": docs,
            "defs": defs,
            "tasks": tasks,
            "scope": scope,
            "summary": _summarize(tasks),
            "by_dept_owner": _group_by_dept_owner(tasks, db) if mode == "summary" else [],
            "depts": [d.name for d in db.query(Department).order_by(Department.sort).all()],
            "sel_depts": depts,
            "sel_owners": owners,
            "years": [date.today().year, date.today().year - 1, date.today().year - 2],
        },
    )


@router.get("/print/list")
def print_list(
    request: Request,
    db: Session = Depends(get_db),
    year: str = "",
    dept: str = "",
    status: str = "",
    kw: str = "",
    view: str = "all",
    title: str = "",
    doc_id: str = "",
    def_id: str = "",
):
    user = request.state.user or {}
    # 可见性口径与台账/中心页一致：普通用户按责任/办理科室过滤（否则打印稿会越权看到全科室任务）
    viewer_dept = svc.viewer_dept_for(user)
    # 私密事件：仅登记人 + 指定用户能打印（管理员全局可见）
    d = qint(doc_id)
    if d:
        doc = db.get(IncomingDoc, d)
        if not doc:
            return RedirectResponse("/docs", status_code=303)
        if not svc.can_view_doc(user, doc):
            return RedirectResponse("/docs?err=" + quote("该事件为私密事件，您没有打印权限。"), status_code=303)
        tasks = svc.query_tasks(db, doc_id=d, view="all", include_archived=True, viewer_dept=viewer_dept, viewer_user=user)
        # 按事件打印统一用「事件登记表」样式（与 /print/doc/{id} 同一模板），
        # 但沿用本路由的可见性过滤结果，普通用户仍只看到责任/办理科室是自己的任务。
        creator = db.query(User).filter_by(username=doc.created_by).first() if doc.created_by else None
        return templates.TemplateResponse(
            request,
            "print/doc.html",
            {
                "doc": doc,
                "tasks": tasks,
                "creator_name": (creator.display_name or creator.username) if creator else doc.created_by,
                "printed_at": date.today(),
            },
        )

    # 按周期定义打印：合并打印该定义生成的所有任务实例（含各期），不受年度限制，按下达日期倒序
    di = qint(def_id)
    if di:
        defn = db.get(TaskDef, di)
        if not defn:
            return RedirectResponse("/defs", status_code=303)
        tasks = svc.query_tasks(db, def_id=di, view="all", include_archived=True, viewer_dept=viewer_dept, viewer_user=user)
        scope = "周期定义：" + defn.name
        return templates.TemplateResponse(
            request,
            "print/list.html",
            {
                "tasks": tasks,
                "year": date.today().year,
                "dept": "",
                "status": "",
                "kw": "",
                "view": "all",
                "title": title or "周期任务办理清单",
                "scope": scope,
                "by_def": True,
                "back_url": "/defs",
                "summary": _summarize(tasks),
                "printed_at": date.today(),
                "depts": [],
            },
        )

    y = qint(year) or date.today().year
    tasks = svc.query_tasks(db, year=y, dept=dept, status=status, keyword=kw, view=view, viewer_dept=viewer_dept, viewer_user=user)

    return templates.TemplateResponse(
        request,
        "print/list.html",
        {
            "tasks": tasks,
            "year": y,
            "dept": dept,
            "status": status,
            "kw": kw,
            "view": view,
            "title": title or f"{y} 年度任务办理台账",
            "summary": _summarize(tasks),
            "printed_at": date.today(),
            "depts": [d.name for d in db.query(Department).order_by(Department.sort).all()],
            "scope": f"{y}-01-01 至 {y}-12-31",
            "by_doc": False,
        },
    )


def _split_sel(raw: str) -> list[str]:
    """解析勾选参数：逗号分隔，去空白。depts 传科室名，owners 传「科室|姓名」。"""
    return [x.strip() for x in (raw or "").split(",") if x.strip()]


def _filter_selected(tasks: list[Task], depts: str, owners: str) -> list[Task]:
    """按勾选的科室 / 责任人过滤任务（并集）。两者都空表示未勾选，返回全部。

    depts：逗号分隔的责任科室名；owners：逗号分隔的「科室|责任人」。
    可见性已在 query_tasks 阶段按 viewer_dept/viewer_user 收紧，这里只做用户主动勾选的二次收敛。
    """
    dset = set(_split_sel(depts))
    oset = set()
    for item in _split_sel(owners):
        if "|" in item:
            dept, owner = item.split("|", 1)
            oset.add((dept, owner))
        else:
            oset.add(("", item))
    if not dset and not oset:
        return tasks
    out = []
    for t in tasks:
        td = t.dept or ""
        to = t.owner or ""
        if td in dset or (td, to) in oset:
            out.append(t)
    return out


def _summarize(tasks: list[Task]) -> dict:
    from collections import Counter

    c = Counter(t.status for t in tasks)
    return {
        "total": len(tasks),
        "items": [(label, c.get(key, 0)) for key, label in
                  [("done", "已办结"), ("doing", "进行中"), ("reviewing", "待审核"),
                   ("rectifying", "整改中"), ("shelved", "暂搁置"),
                   ("rect_denied", "无需整改"), ("not_started", "未开始"),
                   ("archived", "已归档")]],
        "overdue": sum(1 for t in tasks if t.is_overdue),
    }


# 汇总表列定义：状态顺序固定，便于统计表/明细/导出三处口径一致
SUMMARY_STATUS = [
    ("done", "已办结"), ("doing", "进行中"), ("reviewing", "待审核"),
    ("rectifying", "整改中"), ("shelved", "暂搁置"), ("rect_denied", "无需整改"),
    ("not_started", "未开始"), ("rejected", "已退回"),
    ("archived", "已归档"),
]


def _status_counts(tasks: list[Task]) -> dict:
    """一组任务的状态计数 + 逾期数（供科室/个人/总计三处复用）。"""
    from collections import Counter
    c = Counter(t.status for t in tasks)
    counts = {label: c.get(key, 0) for key, label in SUMMARY_STATUS}
    counts["合计"] = len(tasks)
    counts["逾期"] = sum(1 for t in tasks if t.is_overdue)
    return counts


def _group_by_dept_owner(tasks: list[Task], db: Session) -> list[dict]:
    """按责任科室 → 责任人分组，产出统计表所需的层级数据。

    结构：[{dept, counts, owners:[{owner, counts, tasks:[...]}]}, ...]
    - 空科室 / 空责任人归入「未指定」，避免漏统计。
    - 科室顺序按 Department.sort，未在字典中的排最后；责任人按姓名排。
    """
    from collections import defaultdict

    by_dept: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for t in tasks:
        dept = (t.dept or "").strip() or "未指定科室"
        owner = (t.owner or "").strip() or "未指定责任人"
        by_dept[dept][owner].append(t)

    # 科室排序：已知科室按 sort，未知科室排最后（按名称）
    sort_order = {d.name: d.sort for d in db.query(Department).order_by(Department.sort).all()}

    def dept_key(name: str):
        if name == "未指定科室":
            return (1, 0, name)
        return (0, sort_order.get(name, 9999), name)

    result = []
    for dept in sorted(by_dept, key=dept_key):
        owners_map = by_dept[dept]
        owners = []
        for owner in sorted(owners_map, key=lambda o: (o == "未指定责任人", o)):
            otasks = owners_map[owner]
            owners.append({"owner": owner, "counts": _status_counts(otasks), "tasks": otasks})
        dept_tasks = [t for lst in owners_map.values() for t in lst]
        result.append({
            "dept": dept,
            "counts": _status_counts(dept_tasks),
            "owners": owners,
        })
    return result


@router.get("/print/summary")
def print_summary(
    request: Request,
    db: Session = Depends(get_db),
    year: str = "",
    dept: str = "",
    status: str = "",
    kw: str = "",
    view: str = "all",
    depts: str = "",
    owners: str = "",
):
    """汇总打印稿：按责任科室 / 责任人分组的统计表 + 分组明细，A4 横向可打印。

    depts / owners 为打印中心左侧勾选的科室与责任人（并集）；未勾选则打印全部。
    """
    user = request.state.user or {}
    viewer_dept = svc.viewer_dept_for(user)
    y = qint(year) or date.today().year
    tasks = svc.query_tasks(
        db, year=y, dept=dept, status=status, keyword=kw, view=view,
        viewer_dept=viewer_dept, viewer_user=user,
    )
    tasks = _filter_selected(tasks, depts, owners)
    sel_names = _split_sel(depts) + [x.split("|", 1)[-1] for x in _split_sel(owners)]
    return templates.TemplateResponse(
        request,
        "print/summary.html",
        {
            "tasks": tasks,
            "year": y,
            "dept": dept,
            "status": status,
            "kw": kw,
            "view": view,
            "depts": depts,
            "owners": owners,
            "sel_label": "、".join(sel_names) if sel_names else "",
            "title": f"{y} 年度任务汇总表（按责任科室 / 责任人）",
            "summary": _summarize(tasks),
            "by_dept_owner": _group_by_dept_owner(tasks, db),
            "printed_at": date.today(),
            "scope": f"{y}-01-01 至 {y}-12-31",
            "status_cols": SUMMARY_STATUS,
        },
    )


@router.get("/print/task/{tid}")
def print_task(request: Request, tid: int, db: Session = Depends(get_db)):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    # 私密任务：仅创建人 + 指定用户能打印（管理员全局可见）
    user = request.state.user or {}
    vdept = svc.viewer_dept_for(user)
    if not svc.can_view_task(user, task, vdept):
        return RedirectResponse("/", status_code=303)

    detail = svc.task_detail(db, task)
    return templates.TemplateResponse(
        request,
        "print/detail.html",
        {**detail, "printed_at": date.today()},
    )


@router.get("/print/doc/{doc_id}")
def print_doc(request: Request, doc_id: int, db: Session = Depends(get_db)):
    """按事件打印一份登记表（含已拆任务清单），便于纸质归档、报批。"""
    doc = db.get(IncomingDoc, doc_id)
    if not doc:
        return RedirectResponse("/docs", status_code=303)

    # 私密事件：仅登记人 + 指定用户能打印事件表单（管理员全局可见）
    user = request.state.user or {}
    if not svc.can_view_doc(user, doc):
        return RedirectResponse("/docs?err=" + quote("该事件为私密事件，您没有打印权限。"), status_code=303)

    tasks = (
        db.query(Task)
        .filter(Task.doc_id == doc.id)
        .order_by(Task.issue_date.nullslast(), Task.id)
        .all()
    )
    creator = None
    if doc.created_by:
        creator = db.query(User).filter_by(username=doc.created_by).first()

    return templates.TemplateResponse(
        request,
        "print/doc.html",
        {
            "doc": doc,
            "tasks": tasks,
            "creator_name": (creator.display_name or creator.username) if creator else doc.created_by,
            "printed_at": date.today(),
        },
    )


@router.get("/print/topic")
def print_topic(
    request: Request,
    db: Session = Depends(get_db),
    topic: str = "",
):
    """专题册打印页（2026-12-09）。

    一个专题下的事件 + 各自拆出的任务，装订成一份：封面（专题名 + 统计）、
    然后每个事件一节（基本信息 + 任务表），事件之间分页，便于逐份签字归档。
    纵向 A4，与「事件登记表」同一套纸面规范。
    """
    topic = (topic or "").strip()
    if not topic:
        return RedirectResponse("/print/center?mode=topic", status_code=303)

    user = request.state.user or {}
    bundle = docsvc.topic_bundle(db, topic, user)
    printer = (user.get("display_name") or user.get("staff_name") or user.get("username") or "")

    return templates.TemplateResponse(
        request,
        "print/topic.html",
        {
            "bundle": bundle,
            "topic": bundle["topic"],
            "printed_at": date.today(),
            "printer_name": printer,
            "back_url": "/print/center?mode=topic&topic=" + quote(topic),
        },
    )


@router.get("/export/tasks.xlsx")
def export_tasks(
    db: Session = Depends(get_db),
    year: str = "",
    dept: str = "",
    status: str = "",
    kw: str = "",
    view: str = "all",
):
    y = qint(year) or date.today().year
    tasks = svc.query_tasks(db, year=y, dept=dept, status=status, keyword=kw, view=view)

    wb = Workbook()
    ws = wb.active
    ws.title = "任务台账"

    headers = ["序号", "任务编号", "事件单位", "文号", "任务名称", "责任科室", "责任人",
               "下达日期", "完成时限", "办理状态", "办结日期", "材料数", "备注"]
    widths = [6, 16, 16, 16, 34, 12, 10, 12, 12, 10, 12, 8, 20]

    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="F1EFE8")

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    cell = ws.cell(row=1, column=1, value=f"{y} 年度任务办理台账")
    cell.font = Font(size=14, bold=True)
    cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    for i, (h, w) in enumerate(zip(headers, widths), start=1):
        c = ws.cell(row=2, column=i, value=h)
        c.font = Font(size=10, bold=True)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border
        c.fill = head_fill
        ws.column_dimensions[chr(64 + i) if i <= 26 else "A"].width = w
    ws.row_dimensions[2].height = 20

    for idx, t in enumerate(tasks, start=1):
        row = idx + 2
        values = [
            idx,
            t.code,
            t.doc.source_org if t.doc else "",
            t.doc.doc_no if t.doc else "",
            t.title,
            t.dept,
            t.owner,
            t.issue_date.isoformat() if t.issue_date else "",
            t.due_date.isoformat() if t.due_date else "常态化",
            t.status_label,
            t.finish_date.isoformat() if t.finish_date else "",
            len(t.attachments),
            t.remark,
        ]
        for col, v in enumerate(values, start=1):
            c = ws.cell(row=row, column=col, value=v)
            c.font = Font(size=10)
            c.border = border
            c.alignment = Alignment(
                horizontal="left" if col in (3, 4, 5, 13) else "center",
                vertical="center",
                wrap_text=col in (5, 13),
            )
        ws.row_dimensions[row].height = 20

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"task_ledger_{y}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/summary.xlsx")
def export_summary(
    request: Request,
    db: Session = Depends(get_db),
    year: str = "",
    dept: str = "",
    status: str = "",
    kw: str = "",
    view: str = "all",
    depts: str = "",
    owners: str = "",
):
    """导出按责任科室 / 责任人的汇总：Sheet1 统计表，Sheet2 分组明细。可见性规则同打印稿。"""
    user = request.state.user or {}
    viewer_dept = svc.viewer_dept_for(user)
    y = qint(year) or date.today().year
    tasks = svc.query_tasks(
        db, year=y, dept=dept, status=status, keyword=kw, view=view,
        viewer_dept=viewer_dept, viewer_user=user,
    )
    tasks = _filter_selected(tasks, depts, owners)
    groups = _group_by_dept_owner(tasks, db)

    wb = Workbook()
    thin = Side(style="thin", color="999999")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill("solid", fgColor="F1EFE8")

    # ---------- Sheet1：统计表（科室行 + 其下责任人行） ----------
    ws = wb.active
    ws.title = "汇总统计"
    # 列顺序必须与 SUMMARY_STATUS 完全一致（stat_values 按 SUMMARY_STATUS 逐列取值）
    stat_headers = ["责任科室", "责任人", "合计", "已办结", "进行中", "待审核",
                    "整改中", "暂搁置", "无需整改", "未开始", "已退回", "已归档", "逾期"]
    stat_widths = [16, 12, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8, 8]

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(stat_headers))
    c = ws.cell(row=1, column=1, value=f"{y} 年度任务汇总表（按责任科室 / 责任人）")
    c.font = Font(size=14, bold=True)
    c.alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26

    for i, (h, w) in enumerate(zip(stat_headers, stat_widths), start=1):
        cell = ws.cell(row=2, column=i, value=h)
        cell.font = Font(size=10, bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
        cell.fill = head_fill
        from openpyxl.utils import get_column_letter
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[2].height = 20

    def stat_values(label1, label2, counts):
        return [label1, label2, counts["合计"]] + [counts[label] for _, label in SUMMARY_STATUS] + [counts["逾期"]]

    r = 3
    for g in groups:
        # 科室小计行
        for col, v in enumerate(stat_values(g["dept"], "科室小计", g["counts"]), start=1):
            cell = ws.cell(row=r, column=col, value=v)
            cell.border = border
            cell.font = Font(size=10, bold=True)
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.fill = PatternFill("solid", fgColor="FAFAF5")
        r += 1
        for o in g["owners"]:
            for col, v in enumerate(stat_values(g["dept"], o["owner"], o["counts"]), start=1):
                cell = ws.cell(row=r, column=col, value=v)
                cell.border = border
                cell.font = Font(size=10)
                cell.alignment = Alignment(horizontal="center", vertical="center")
            r += 1
    # 总计行
    total_counts = _status_counts(tasks)
    for col, v in enumerate(stat_values("总计", "", total_counts), start=1):
        cell = ws.cell(row=r, column=col, value=v)
        cell.border = border
        cell.font = Font(size=10, bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.fill = head_fill

    # ---------- Sheet2：分组明细 ----------
    ws2 = wb.create_sheet("分组明细")
    detail_headers = ["序号", "责任科室", "责任人", "任务编号", "任务名称",
                      "办理状态", "下达日期", "完成时限", "办结日期", "逾期"]
    detail_widths = [6, 14, 10, 16, 34, 10, 12, 12, 12, 8]
    for i, (h, w) in enumerate(zip(detail_headers, detail_widths), start=1):
        cell = ws2.cell(row=1, column=i, value=h)
        cell.font = Font(size=10, bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border
        cell.fill = head_fill
        from openpyxl.utils import get_column_letter
        ws2.column_dimensions[get_column_letter(i)].width = w
    ws2.row_dimensions[1].height = 20

    idx = 0
    for g in groups:
        for o in g["owners"]:
            for t in o["tasks"]:
                idx += 1
                row = idx + 1
                vals = [
                    idx, g["dept"], o["owner"], t.code, t.title, t.status_label,
                    t.issue_date.isoformat() if t.issue_date else "",
                    t.due_date.isoformat() if t.due_date else "常态化",
                    t.finish_date.isoformat() if t.finish_date else "",
                    "是" if t.is_overdue else "",
                ]
                for col, v in enumerate(vals, start=1):
                    cell = ws2.cell(row=row, column=col, value=v)
                    cell.font = Font(size=10)
                    cell.border = border
                    cell.alignment = Alignment(
                        horizontal="left" if col in (5,) else "center",
                        vertical="center", wrap_text=(col == 5),
                    )
                ws2.row_dimensions[row].height = 20

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"task_summary_{y}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
