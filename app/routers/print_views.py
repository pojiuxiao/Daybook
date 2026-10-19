"""打印输出与导出。"""

from __future__ import annotations

import io
from datetime import date

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Department, Task
from app.qparams import qint
from app.services import task_service as svc
from app.templating import templates

router = APIRouter(tags=["print"])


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
):
    y = qint(year) or date.today().year
    tasks = svc.query_tasks(db, year=y, dept=dept, status=status, keyword=kw, view=view)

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
        },
    )


def _summarize(tasks: list[Task]) -> dict:
    from collections import Counter

    c = Counter(t.status for t in tasks)
    return {
        "total": len(tasks),
        "items": [(label, c.get(key, 0)) for key, label in
                  [("done", "已办结"), ("doing", "进行中"), ("reviewing", "待审核"),
                   ("rectifying", "整改中"), ("not_started", "未开始"), ("archived", "已归档")]],
        "overdue": sum(1 for t in tasks if t.is_overdue),
    }


@router.get("/print/task/{tid}")
def print_task(request: Request, tid: int, db: Session = Depends(get_db)):
    task = db.get(Task, tid)
    if not task:
        return RedirectResponse("/", status_code=303)

    detail = svc.task_detail(db, task)
    return templates.TemplateResponse(
        request,
        "print/detail.html",
        {**detail, "printed_at": date.today()},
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
