"""周期性任务定义（模板）管理。"""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_module
from app.database import get_db
from app.models import CLOSED_STATUS, Department, Staff, Task, TaskDef
from app.services import admin_service as adm
from app.services import task_service as svc
from app.services import validators as val
from app.templating import templates

router = APIRouter(prefix="/defs", tags=["defs"],
                   dependencies=[Depends(require_module("defs"))])


def _as_date(value: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _apply(form_def: TaskDef, **kw) -> None:
    for key, value in kw.items():
        setattr(form_def, key, value)


def _as_type_id(db: Session, raw: str):
    """只认启用中的任务类型；提交上来的 id 一律不当信任。"""
    raw = (raw or "").strip()
    if not raw.isdigit():
        return None
    return next(
        (t.id for t in adm.list_task_types(db, only_active=True) if t.id == int(raw)), None
    )


@router.get("")
def def_list(request: Request, db: Session = Depends(get_db)):
    defs = db.query(TaskDef).order_by(TaskDef.active.desc(), TaskDef.id).all()

    counts: dict[int, dict] = {}
    for d in defs:
        rows = (
            db.query(Task.status, func.count(Task.id))
            .filter(Task.def_id == d.id)
            .group_by(Task.status)
            .all()
        )
        stat = {"total": sum(c for _, c in rows), "open": 0, "done": 0}
        for st, c in rows:
            if st in CLOSED_STATUS:
                stat["done"] += c
            else:
                stat["open"] += c
        counts[d.id] = stat

    return templates.TemplateResponse(
        request,
        "defs.html",
        {
            "defs": defs,
            "counts": counts,
            "depts": [d.name for d in db.query(Department).order_by(Department.sort).all()],
            "staffs": [s.name for s in db.query(Staff).order_by(Staff.dept).all()],
            "types": adm.list_task_types(db, only_active=True),
            "today_str": date.today().isoformat(),
        },
    )


@router.post("/new")
def def_create(
    name: str = Form(...),
    source: str = Form(""),
    dept: str = Form(""),
    owner: str = Form(""),
    type_id: str = Form(""),
    period: str = Form("month"),
    gen_day: int = Form(1),
    duration_days: int = Form(20),
    lead_days: int = Form(5),
    deliverable: str = Form(""),
    content_tpl: str = Form(""),
    phases_tpl: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    skip_periods: str = Form(""),
    need_supervise: str = Form(""),
    remark: str = Form(""),
    db: Session = Depends(get_db),
):
    # 模板里的责任人会被每期实例继承，脏在这里等于脏一片，录入时就拦住
    err = val.check_task_fields(db, owner=owner, dept=dept)
    if err:
        return RedirectResponse("/defs?err=" + quote(err + "未保存。"), status_code=303)

    defn = TaskDef(
        name=name.strip(),
        source=source.strip(),
        dept=dept.strip(),
        owner=owner.strip(),
        type_id=_as_type_id(db, type_id),
        period=period,
        gen_day=gen_day,
        duration_days=duration_days,
        lead_days=lead_days,
        deliverable=deliverable.strip(),
        phases_tpl=phases_tpl.strip(),
        content_tpl=content_tpl.strip(),
        start_date=_as_date(start_date) or date.today(),
        end_date=_as_date(end_date),
        skip_periods=skip_periods.strip(),
        need_supervise=bool(need_supervise),
        remark=remark.strip(),
        active=True,
    )
    db.add(defn)
    db.commit()

    svc.materialize_due_tasks(db)
    return RedirectResponse("/defs", status_code=303)


@router.post("/{did}/update")
def def_update(
    did: int,
    name: str = Form(...),
    source: str = Form(""),
    dept: str = Form(""),
    owner: str = Form(""),
    type_id: str = Form(""),
    period: str = Form("month"),
    gen_day: int = Form(1),
    duration_days: int = Form(20),
    lead_days: int = Form(5),
    deliverable: str = Form(""),
    content_tpl: str = Form(""),
    phases_tpl: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    skip_periods: str = Form(""),
    need_supervise: str = Form(""),
    remark: str = Form(""),
    db: Session = Depends(get_db),
):
    defn = db.get(TaskDef, did)
    if not defn:
        return RedirectResponse("/defs", status_code=303)

    err = val.check_task_fields(db, owner=owner, dept=dept)
    if err:
        return RedirectResponse("/defs?err=" + quote(err + "未保存。"), status_code=303)

    _apply(
        defn,
        name=name.strip(),
        source=source.strip(),
        dept=dept.strip(),
        owner=owner.strip(),
        type_id=_as_type_id(db, type_id),
        period=period,
        gen_day=gen_day,
        duration_days=duration_days,
        lead_days=lead_days,
        deliverable=deliverable.strip(),
        content_tpl=content_tpl.strip(),
        phases_tpl=phases_tpl.strip(),
        start_date=_as_date(start_date) or defn.start_date,
        end_date=_as_date(end_date),
        skip_periods=skip_periods.strip(),
        need_supervise=bool(need_supervise),
        remark=remark.strip(),
    )
    db.commit()
    return RedirectResponse("/defs", status_code=303)


@router.post("/{did}/toggle")
def def_toggle(
    did: int,
    request: Request,
    db: Session = Depends(get_db),
    del_incomplete: str = Form(""),
):
    # 只有管理员可以停用 / 启用周期任务定义
    u = get_current_user(request, db)
    if not u or u.role != "admin":
        return RedirectResponse(
            "/defs?err=" + quote("只有管理员可以停用 / 启用周期任务定义。"),
            status_code=303,
        )
    defn = db.get(TaskDef, did)
    if not defn:
        return RedirectResponse("/defs", status_code=303)
    was_active = defn.active
    defn.active = not defn.active
    msg = f"定义「{defn.name}」已{'停用' if not defn.active else '启用'}。"
    # 停用且勾选了"删除未完成任务" → 连带清理已生成未完成的实例
    if was_active and not defn.active and del_incomplete:
        n = svc.delete_incomplete_tasks_by_def(db, defn, operator="系统")
        msg += f" 同时删除未完成任务 {n} 条。"
    db.commit()
    return RedirectResponse("/defs?msg=" + quote(msg), status_code=303)


@router.post("/materialize")
def def_materialize(db: Session = Depends(get_db)):
    """手动补生成到期实例（平时打开台账会自动生成，这里用于立即生效）。"""
    created = svc.materialize_due_tasks(db)
    return RedirectResponse(f"/defs?created={len(created)}", status_code=303)
