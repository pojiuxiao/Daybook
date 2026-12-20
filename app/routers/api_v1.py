"""对外 REST API v1 —— 给外部脚本 / 系统 / AI 程序化调用任务管理系统。

设计铁律（与本地 MCP 一致，但不依赖 mcp/，可随主程序发版）：
- 鉴权：HTTP `Authorization: Bearer <tm_ 令牌>`，复用网页侧栏「AI 助手密钥」那把 PAT
  （app.auth.resolve_ai_token），每请求重验；权限与网页账号完全一致，撤销即时生效。
- 响应：统一信封 `{"ok": true, "data": ...}` / `{"ok": false, "error": {...}}`。
- 可见性：查询走 services 的 viewer_user 口径，私密任务按人、普通任务按科室过滤。
- 写操作两段式：默认 dry-run 只返回 preview，带 `confirm=true`（或请求头
  `X-Confirm: true`）才落库，并统一记 OpLog（operator=API:<真实用户名>）。
- 查询参数整型一律 str + qint，避免空串 422。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import __version__
from app.auth import resolve_ai_token, user_perm_set
from app.database import get_db
from app.models import (
    IncomingDoc, PERM_CODES, STATUS_LABELS, Setting, Task, TaskType, User,
)
from app.qparams import qint
from app.services import admin_service, oplog, perm_service, validators as val
from app.services import task_service as svc

API_VERSION = "1.1.0"

router = APIRouter(prefix="/api/v1", tags=["REST API v1"])


# ---------------------------------------------------------------- 身份 / 错误


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, problems: list | None = None):
        self.status = status
        self.code = code
        self.message = message
        self.problems = problems or []
        super().__init__(message)


async def api_error_handler(request: Request, exc: ApiError):
    """注册到 app 层（APIRouter 不支持 exception_handler）；见 main.py。"""
    error = {"code": exc.code, "message": exc.message}
    if exc.problems:
        error["problems"] = jsonable(exc.problems)
    return JSONResponse(status_code=exc.status, content={"ok": False, "error": error})


def _user_snapshot(u: User, db: Session) -> dict:
    """与 Web 中间件 / MCP 同款的 user 快照（services 的可见性函数认这套键）。"""
    staff_role = u.staff.role if u.staff else ""
    store_row = db.query(Setting).filter(Setting.key == "asset_store_dept").first()
    store_dept = (store_row.value if store_row else "").strip()
    return {
        "id": u.id,
        "username": u.username,
        "display_name": u.display_name,
        "role": u.role,
        "staff_id": u.staff_id,
        "staff_name": u.staff_name,
        "dept": u.dept,
        "staff_role": staff_role,
        "theme": u.theme or "default",
        "store_dept": store_dept,
        "is_store": bool(store_dept) and (u.dept or "").strip() == store_dept,
        "_perms": user_perm_set(u, db),
    }


def api_user(request: Request, db: Session = Depends(get_db)) -> dict:
    """每请求强鉴权：Bearer 令牌 → 用户快照；无效一律 401。"""
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        raise ApiError(401, "unauthorized", "缺少 Authorization: Bearer <令牌> 请求头")
    token = header[7:].strip()
    if not token:
        raise ApiError(401, "unauthorized", "Bearer 令牌为空")
    if not token.startswith("tm_"):
        raise ApiError(401, "unauthorized", "令牌格式不对（AI 密钥以 tm_ 开头）")
    u = resolve_ai_token(db, token, touch=False)  # 查询侧不写库；写侧端点按需 touch
    if not u:
        raise ApiError(401, "unauthorized", "令牌无效、已撤销或账号已停用")
    snap = _user_snapshot(u, db)
    snap["modules"] = perm_service.allowed_modules(db, snap)
    snap["_token_touch"] = token  # 写端点确认后更新 last_used_at
    return snap


def _confirmed(request: Request, body_confirm: bool | None) -> bool:
    if body_confirm is True:
        return True
    return request.headers.get("X-Confirm", "").strip().lower() in ("1", "true", "yes")


def _touch(db: Session, user: dict) -> None:
    tok = user.get("_token_touch")
    if tok:
        resolve_ai_token(db, tok, touch=True)


def jsonable(v: Any) -> Any:
    """ORM / date / datetime → 纯 JSON 值（照抄 MCP core 的成熟做法，独立实现）。"""
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [jsonable(x) for x in v]
    if hasattr(v, "__table__") and hasattr(v, "__mapper__"):
        return {c.name: jsonable(getattr(v, c.name, None)) for c in v.__table__.columns}
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


def ok(data: Any, **extra) -> dict:
    out = {"ok": True, "data": jsonable(data)}
    out.update(jsonable(extra))
    return out


def task_brief(t, today: date | None = None) -> dict:
    """任务摘要（与 MCP core.task_brief 同口径，独立实现以免依赖 mcp/）。"""
    today = today or date.today()
    days_overdue = None
    if t.due_date and t.due_date < today and t.status not in ("done", "archived"):
        days_overdue = (today - t.due_date).days
    # 增量拉取（R5）：updated_at 用对方要求的 "YYYY-MM-DD HH:MM:SS"，
    # 而不是 jsonable 的 ISO T 分隔。对方靠它做增量，格式必须稳定。
    updated = t.updated_at.strftime("%Y-%m-%d %H:%M:%S") if t.updated_at else ""
    return {
        "id": t.id, "code": t.code, "title": t.title,
        "status": t.status, "status_label": t.status_label,
        "dept": t.dept, "handle_dept": t.handle_dept, "owner": t.owner,
        "co_depts": t.co_depts, "priority": t.priority, "priority_label": t.priority_label,
        "issue_date": jsonable(t.issue_date), "due_date": jsonable(t.due_date),
        "days_overdue": days_overdue, "days_left": t.days_left,
        "urge_count": t.urge_count or 0, "is_private": bool(t.is_private),
        "importance": t.importance, "progress": t.progress,
        "type_label": t.type_label, "period_label": t.period_label,
        # v1.1.0 新增：事件关联 + 增量时间戳（WorkMG 对接需求 R5）
        "doc_id": t.doc_id,
        "doc_no": t.doc.doc_no if t.doc else "",
        "updated_at": updated,
    }


def doc_brief(d) -> dict:
    return {
        "id": d.id, "doc_no": d.doc_no, "title": d.title,
        "source_org": d.source_org, "received_date": jsonable(d.received_date),
        "deadline": jsonable(d.deadline), "secrecy": d.secrecy,
        "urgency": d.urgency, "importance": d.importance, "supervisor": d.supervisor,
        "topic": d.topic, "is_private": bool(d.is_private),
        "task_count": d.task_count, "file_count": d.file_count,
    }


def find_task(db: Session, code: str = "", id_: str = ""):
    tid = qint(id_)
    t = None
    if code.strip():
        t = db.query(Task).filter_by(code=code.strip()).first()
    if t is None and tid:
        t = db.get(Task, tid)
    if not t:
        raise ApiError(404, "not_found", f"找不到任务：{code or tid}")
    return t


def _find_doc(db: Session, id_: str = "", doc_no: str = ""):
    did = qint(id_)
    d = db.get(IncomingDoc, did) if did else None
    if d is None and doc_no.strip():
        d = db.query(IncomingDoc).filter_by(doc_no=doc_no.strip()).first()
    if not d:
        raise ApiError(404, "not_found", f"找不到事件：{doc_no or did}")
    return d


def _check_visible(user: dict, task) -> None:
    if not svc.can_view_task(user, task, svc.viewer_dept_for(user)):
        raise ApiError(403, "forbidden", "无权访问该任务")


def _check_doc_visible(user: dict, doc) -> None:
    if not svc.can_view_doc(user, doc):
        raise ApiError(403, "forbidden", "无权访问该事件")


def _audit(db: Session, user: dict, *, entity: str, entity_id: int, label: str,
           action: str, summary: str, detail: str = "") -> None:
    oplog.log(
        db,
        entity=entity,
        entity_id=entity_id or 0,
        entity_label=label[:200],
        action=action,
        summary=summary[:300],
        detail=detail,
        operator=f"API:{user.get('username', '')}",
    )


# ---------------------------------------------------------------- 元信息


@router.get("/meta", summary="API 元信息与能力清单")
def meta():
    return ok({
        "api_version": API_VERSION,
        "app_version": __version__,
        "auth": "Authorization: Bearer <tm_ 令牌>（网页「AI 助手密钥」生成）",
        "write_confirm": "带 confirm=true 或 X-Confirm: true 才落库，否则仅预览",
        "endpoints": [
            "GET  /api/v1/meta", "GET  /api/v1/me", "GET  /api/v1/stats",
            "GET  /api/v1/tasks", "GET  /api/v1/tasks/detail", "GET  /api/v1/docs",
            "GET  /api/v1/docs/detail", "GET  /api/v1/dicts", "GET  /api/v1/depts",
            "GET  /api/v1/staffs", "GET  /api/v1/types",
            "POST /api/v1/tasks", "POST /api/v1/tasks/status",
            "POST /api/v1/tasks/log", "POST /api/v1/tasks/urge",
        ],
        "notes": [
            "dicts?kind=status 返回站点真实状态清单（10 态，非 5 态），做映射请以接口为准",
            "tasks 支持 updated_since=YYYY-MM-DD HH:MM:SS 做增量拉取",
            "POST /tasks 支持 external_ref 幂等键；方案A下 doc_id 允许留空",
        ],
    })


@router.get("/me", summary="当前令牌对应的身份")
def me(user: dict = Depends(api_user)):
    return ok({
        "username": user["username"],
        "display_name": user["display_name"],
        "role": user["role"],
        "dept": user["dept"],
        "staff_name": user["staff_name"],
        "perms": sorted(user["_perms"]),
        "modules": sorted(user.get("modules", set())),
    })


# ---------------------------------------------------------------- 只读


@router.get("/stats", summary="台账统计（与首页同口径）")
def stats(year: str = "", db: Session = Depends(get_db), user: dict = Depends(api_user)):
    y = qint(year)
    vdept = svc.viewer_dept_for(user) if user["role"] == "user" else ""
    return ok(svc.stats(db, year=y, viewer_dept=vdept))


@router.get("/tasks", summary="任务列表（分页 + 筛选 + 可见性）")
def list_tasks(
    year: str = "",
    status: str = "",
    dept: str = "",
    keyword: str = "",
    view: str = "main",
    type_id: str = "",
    doc_id: str = "",
    def_id: str = "",
    include_archived: str = "",
    updated_since: str = "",
    limit: str = "50",
    offset: str = "0",
    db: Session = Depends(get_db),
    user: dict = Depends(api_user),
):
    total_cap = min(max(qint(limit) or 50, 1), 500)
    skip = max(qint(offset) or 0, 0)
    # 增量拉取：updated_since 接受 "YYYY-MM-DD HH:MM:SS" 或 ISO "YYYY-MM-DDTHH:MM:SS"
    since = None
    if updated_since.strip():
        try:
            since = datetime.fromisoformat(updated_since.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ApiError(400, "invalid_arg",
                           "updated_since 格式非法，应为 YYYY-MM-DD HH:MM:SS") from exc
        if since.tzinfo is not None:
            since = since.replace(tzinfo=None)
    vdept = svc.viewer_dept_for(user) if user["role"] == "user" else ""
    tasks = svc.query_tasks(
        db,
        year=qint(year),
        dept=dept,
        status=status,
        keyword=keyword,
        view=view if view in ("main", "all") else "main",
        type_id=qint(type_id),
        doc_id=qint(doc_id),
        def_id=qint(def_id),
        include_archived=include_archived.lower() in ("1", "true", "yes"),
        viewer_dept=vdept,
        viewer_user=user if user["role"] == "user" else None,
    )
    if since is not None:
        tasks = [t for t in tasks if t.updated_at and t.updated_at >= since]
    page = tasks[skip:skip + total_cap]
    return ok(
        [task_brief(t) for t in page],
        total=len(tasks), limit=total_cap, offset=skip,
    )


@router.get("/tasks/detail", summary="单任务详情（code 或 id）")
def task_detail_endpoint(
    code: str = "", id: str = "",
    db: Session = Depends(get_db), user: dict = Depends(api_user),
):
    t = find_task(db, code=code, id_=id)
    _check_visible(user, t)
    detail = svc.task_detail(db, t)
    payload = {
        "task": task_brief(t),
        "content": t.content,
        "deliverable": t.deliverable,
        "standard": t.standard,
        "remark": t.remark,
        "doc": {"id": t.doc.id, "doc_no": t.doc.doc_no, "title": t.doc.title} if t.doc else None,
        "phases": [jsonable(p) for p in detail["phases"]] if isinstance(detail, dict) else [],
        "logs": [jsonable(x) for x in detail["logs"]] if isinstance(detail, dict) else [],
        "attachments": [jsonable(x) for x in detail["attachments"]] if isinstance(detail, dict) else [],
    }
    return ok(payload)


@router.get("/docs", summary="事件列表（分页 + 可见性）")
def list_docs(
    year: str = "", keyword: str = "", topic: str = "",
    limit: str = "50", offset: str = "0",
    db: Session = Depends(get_db), user: dict = Depends(api_user),
):
    cap = min(max(qint(limit) or 50, 1), 500)
    skip = max(qint(offset) or 0, 0)
    from sqlalchemy import or_
    q = db.query(IncomingDoc)
    if keyword.strip():
        like = f"%{keyword.strip()}%"
        q = q.filter(or_(IncomingDoc.title.like(like), IncomingDoc.doc_no.like(like),
                         IncomingDoc.source_org.like(like)))
    y = qint(year)
    if y:
        q = q.filter(
            or_(IncomingDoc.received_date >= date(y, 1, 1), IncomingDoc.received_date.is_(None)),
            or_(IncomingDoc.received_date <= date(y, 12, 31), IncomingDoc.received_date.is_(None)),
        )
    if topic.strip():
        if topic.strip().lower() == "none":
            q = q.filter(or_(IncomingDoc.topic == "", IncomingDoc.topic.is_(None)))
        else:
            q = q.filter(IncomingDoc.topic == topic.strip())
    docs = q.order_by(IncomingDoc.received_date.desc().nullslast(), IncomingDoc.id.desc()).all()
    docs = [d for d in docs if svc.can_view_doc(user, d)]
    page = docs[skip:skip + cap]
    return ok([doc_brief(d) for d in page], total=len(docs), limit=cap, offset=skip)


@router.get("/docs/detail", summary="单事件详情（id 或 doc_no）")
def doc_detail_endpoint(
    id: str = "", doc_no: str = "",
    db: Session = Depends(get_db), user: dict = Depends(api_user),
):
    d = _find_doc(db, id_=id, doc_no=doc_no)
    _check_doc_visible(user, d)
    tasks = db.query(Task).filter(Task.doc_id == d.id).all()
    tasks = [t for t in tasks if svc.can_view_task(user, t, svc.viewer_dept_for(user))]
    return ok({
        "doc": doc_brief(d),
        "summary": d.summary,
        "remark": d.remark,
        "tasks": [task_brief(t) for t in tasks],
    })


@router.get("/dicts", summary="字典项（kind 可选：status/urgency/secrecy/importance/topic…）")
def dicts(kind: str = "", db: Session = Depends(get_db), user: dict = Depends(api_user)):
    # R4：状态值不在 dict_items 表里，是 models.STATUS_LABELS 常量。
    # 对接方要"准确的状态值清单做映射，不靠文档猜"——这里按真实常量返回，
    # 10 态全给（含整改出口），并标注流转组别，避免对方按旧的 5 态示例写死。
    if kind.strip().lower() == "status":
        main = ("not_started", "doing", "reviewing", "done", "archived")
        return ok([
            {"value": v, "label": label,
             "group": "main" if v in main else "workflow"}
            for v, label in STATUS_LABELS.items()
        ])
    items = admin_service.list_dict_items(db, kind=kind or None, only_active=True)
    return ok([{"id": i.id, "kind": i.kind, "code": i.code, "label": i.label,
                "sort": i.sort, "is_default": bool(i.is_default)} for i in items])


@router.get("/depts", summary="科室清单")
def depts(db: Session = Depends(get_db), user: dict = Depends(api_user)):
    rows = admin_service.list_depts(db)
    return ok([{"name": r["dept"].name, "active": bool(r["dept"].active),
                "sort": r["dept"].sort, "refs": r.get("refs", {})} for r in rows])


@router.get("/staffs", summary="人员清单")
def staffs(dept: str = "", db: Session = Depends(get_db), user: dict = Depends(api_user)):
    rows = admin_service.list_staffs(db)
    out = []
    for r in rows:
        s = r["staff"]
        if dept.strip() and (s.dept or "") != dept.strip():
            continue
        out.append({"name": s.name, "dept": s.dept, "role": s.role,
                    "active": bool(s.active), "refs": r.get("refs", {})})
    return ok(out)


@router.get("/types", summary="启用的任务类型（建任务 type_id 下拉）")
def task_types(db: Session = Depends(get_db), user: dict = Depends(api_user)):
    # R3：只返回启用中的类型。站点 TaskType 没有 period 字段（period 属于 TaskDef），
    # 恒给 "none" 以对齐对方示例；types 只用于下拉 + type_id 传值校验。
    return ok([
        {"id": t.id, "name": t.name, "enabled": bool(t.active),
         "period": "none", "sort": t.sort, "step_count": len(t.active_steps)}
        for t in admin_service.list_task_types(db, only_active=True)
    ])


# ---------------------------------------------------------------- 写操作（两段式）


class CreateTaskBody(BaseModel):
    """建任务请求体（WorkMG 对接 R1/R2）。doc_id 与 doc_no 二选一，方案A下都可空。"""
    doc_id: str = ""
    doc_no: str = ""
    title: str = ""
    content: str = ""
    dept: str = ""
    handle_dept: str = ""
    owner: str = ""
    due_date: str = ""
    priority: str = "mid"
    type_id: str = ""
    deliverable: str = ""
    external_ref: str = ""
    confirm: bool = False


_PRIORITY_MAP = {
    "high": "high", "高": "high",
    "mid": "mid", "中": "mid", "normal": "mid",
    "low": "low", "低": "low",
}


def _as_date_safe(value: str, label: str, problems: list) -> date | None:
    """日期解析：非法不抛异常，记进 problems 交给上层整批退回。"""
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        problems.append(f"{label}「{raw}」格式非法，应为 YYYY-MM-DD")
        return None


def _can_create_task_in(user: dict, dept: str) -> tuple[bool, str]:
    """A6/A7：管理员任意；普通账号只能在本人员科室建任务，且须有 tasks 模块。"""
    if user["role"] in ("admin", "privileged"):
        return True, ""
    if "tasks" not in user.get("modules", set()):
        return False, "令牌账号无「任务台账」模块权限，不能建任务"
    if user.get("staff_role") == "admin":
        return True, ""
    own = (user.get("dept") or "").strip()
    if not own:
        return False, "令牌账号未关联科室，不能指定承办科室建任务"
    if dept != own:
        return False, f"普通账号只能在本科室「{own}」建任务，不能建到「{dept}」"
    return True, ""


@router.post("/tasks", summary="创建任务（默认预览，confirm=true 落库；external_ref 幂等）")
def create_task(body: CreateTaskBody, request: Request,
                db: Session = Depends(get_db), user: dict = Depends(api_user)):
    """R1 + R2 + 方案A：建一条任务，可挂事件也可独立存在。

    校验整批进行、逐条返回；失败时整批不落库（不会出现建一半）。
    写库操作全部照抄网页「拆解建任务」的字段口径，仅去掉 session 依赖。
    """
    problems: list[str] = []

    # ---- 1. 基础字段校验（逐条收集，不提前返回）
    title = (body.title or "").strip()
    if not title:
        problems.append("title 不能为空")
    dept = (body.dept or "").strip()
    if not dept:
        problems.append("dept 承办科室不能为空")
    if body.external_ref.strip() and len(body.external_ref.strip()) > 100:
        problems.append("external_ref 不能超过 100 字符")

    handle_dept = (body.handle_dept or "").strip() or dept
    owner = (body.owner or "").strip() or (user.get("staff_name") or "").strip()
    due = _as_date_safe(body.due_date, "due_date", problems)
    priority = _PRIORITY_MAP.get((body.priority or "").strip().lower(), "")

    # 科室 / 责任人存在性（复用 validators，口径与网页表单一致）
    if dept:
        err = val.check_dept(db, dept)
        if err:
            problems.append(err)
    # handle_dept 空则同 dept，此时 dept 已校验过，不再重复报一条
    if handle_dept and handle_dept != dept:
        err = val.check_dept(db, handle_dept)
        if err:
            problems.append(f"handle_dept：{err}")
    if owner:
        err = val.check_owner(db, owner)
        if err:
            problems.append(err)
    if body.priority.strip() and not priority:
        problems.append(f"priority「{body.priority}」非法，应为 high/mid/low 或 高/中/低")

    # 事件归属（方案A：doc_id/doc_no 都空则建独立任务）
    doc = None
    did = qint(body.doc_id)
    if did or body.doc_no.strip():
        try:
            doc = _find_doc(db, id_=body.doc_id, doc_no=body.doc_no)
        except ApiError:
            problems.append(f"事件不存在：{body.doc_no or body.doc_id}")
        else:
            if not svc.can_view_doc(user, doc):
                problems.append("无权在该事件下建任务")

    # 任务类型（只认启用中，id 严格映射）
    ttype = None
    tid = qint(body.type_id)
    if tid:
        ttype = db.get(TaskType, tid)
        if not ttype or not ttype.active:
            problems.append(f"type_id「{body.type_id}」不存在或已停用")

    # 幂等：external_ref 已存在 → 直接返回既有任务（不新建）
    existing = None
    ext_ref = body.external_ref.strip()
    if ext_ref and not problems:
        existing = db.query(Task).filter_by(external_ref=ext_ref).first()

    # 日期先后：手填时限不得早于下达日期（今天），与网页 check_date_range 同口径
    if due and not problems:
        err = val.check_date_range(due, issue=date.today(), issue_label="下达日期")
        if err:
            problems.append(err)

    # ---- 2. 整批退回
    if problems:
        raise ApiError(400, "invalid_arg", "建任务校验未通过", problems=problems)

    # ---- 3. 权限（A6/A7）
    allowed, why = _can_create_task_in(user, dept)
    if not allowed:
        raise ApiError(403, "forbidden", why)

    # ---- 4. 预览（幂等命中也返回既有任务信息）
    if existing:
        payload = {
            "id": existing.id, "code": existing.code, "status": existing.status,
            "status_label": existing.status_label, "idempotent": True,
        }
        if not _confirmed(request, body.confirm):
            return ok({**payload, "title": existing.title, "dept": existing.dept},
                      dry_run=True, idempotent=True,
                      how_to_confirm="该 external_ref 已建过；确认后同参数重发返回既有任务，不会重复创建")
        return ok(payload, dry_run=False, idempotent=True)

    preview = {
        "title": title, "content": (body.content or "").strip(), "dept": dept,
        "handle_dept": handle_dept, "owner": owner,
        "due_date": due.isoformat() if due else "", "priority": priority,
        "doc_no": doc.doc_no if doc else "", "doc_id": doc.id if doc else None,
        "type_label": ttype.name if ttype else "",
        "external_ref": ext_ref or None,
        "checks": [],
    }
    if not _confirmed(request, body.confirm):
        return ok(preview, dry_run=True, idempotent=False,
                  how_to_confirm="确认后同参数重发并加 confirm=true 或 X-Confirm: true")

    # ---- 5. 落库（照抄网页拆解建任务字段口径）
    task = Task(
        code=svc.next_task_code(db),
        external_ref=ext_ref or None,
        title=title,
        content=(body.content or "").strip(),
        deliverable=(body.deliverable or "").strip(),
        doc_id=doc.id if doc else None,
        relation="normal",
        type_id=ttype.id if ttype else None,
        dept=dept,
        handle_dept=handle_dept,
        owner=owner,
        priority=priority,
        issue_date=date.today(),
        due_date=due,
        status="not_started",
        progress=0,
        is_private=bool(doc.is_private) if doc else False,
        allowed_viewers=doc.allowed_viewers if doc else "",
        created_by=(doc.created_by if doc else user["username"]) or user["username"],
    )
    db.add(task)
    db.flush()

    applied: list[str] = []
    if ttype:
        applied = svc.apply_type_phases(db, task, ttype, operator=user["username"])["added"]
    from app.models import TaskLog
    db.add(TaskLog(
        task_id=task.id,
        action="create",
        content=f"由 REST API（{user['username']}）创建"
                + (f"，按任务类型「{ttype.name}」铺开 {len(applied)} 个阶段" if ttype else ""),
        operator=user["username"],
    ))
    _audit(db, user, entity="task", entity_id=task.id, label=task.code,
           action="create_by_api",
           summary=f"API 创建任务「{title}」" + (f"（幂等键 {ext_ref}）" if ext_ref else ""),
           detail=f"科室 {dept}；事件 {doc.doc_no if doc else '无'}；类型 {ttype.name if ttype else '无'}")
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        # 并发下唯一索引撞车：对方重试时视为幂等命中
        dup = db.query(Task).filter_by(external_ref=ext_ref).first() if ext_ref else None
        if dup:
            return ok({"id": dup.id, "code": dup.code, "status": dup.status,
                       "status_label": dup.status_label, "idempotent": True}, dry_run=False)
        raise ApiError(400, "invalid_arg", f"建任务失败：{exc}") from exc
    _touch(db, user)
    return ok({
        "id": task.id, "code": task.code, "status": task.status,
        "status_label": task.status_label, "idempotent": False,
    }, dry_run=False)


class StatusBody(BaseModel):
    code: str = ""
    id: str = ""
    status: str
    note: str = ""
    force: bool = False
    confirm: bool = False


class LogBody(BaseModel):
    code: str = ""
    id: str = ""
    content: str
    action: str = "remark"
    confirm: bool = False


class UrgeBody(BaseModel):
    code: str = ""
    id: str = ""
    note: str = ""
    confirm: bool = False


@router.post("/tasks/status", summary="状态流转（默认预览，confirm=true 落库）")
def set_status(body: StatusBody, request: Request,
               db: Session = Depends(get_db), user: dict = Depends(api_user)):
    t = find_task(db, code=body.code, id_=body.id)
    _check_visible(user, t)
    preview = {
        "task": t.code, "from": t.status, "to": body.status,
        "allowed": body.status in svc.STATUS_FLOW.get(t.status, []),
        "blockers": svc.archive_blockers(db, t) if body.status == "archived" else [],
    }
    if not _confirmed(request, body.confirm):
        return ok(preview, dry_run=True,
                  how_to_confirm="确认后同参数重发并加 confirm=true 或 X-Confirm: true")
    try:
        svc.change_status(db, t, body.status, operator=user["display_name"],
                          note=body.note, force=body.force)
    except ValueError as e:
        raise ApiError(400, "invalid_status", str(e)) from e
    _audit(db, user, entity="task", entity_id=t.id, label=t.code,
           action="status", summary=f"状态 {preview['from']} → {body.status}", detail=body.note)
    _touch(db, user)
    return ok({"task": t.code, "status": t.status, "status_label": t.status_label}, dry_run=False)


@router.post("/tasks/log", summary="追加办理记录（默认预览，confirm=true 落库）")
def add_log(body: LogBody, request: Request,
            db: Session = Depends(get_db), user: dict = Depends(api_user)):
    content = body.content.strip()
    if not content:
        raise ApiError(400, "invalid_arg", "办理记录内容不能为空")
    t = find_task(db, code=body.code, id_=body.id)
    _check_visible(user, t)
    preview = {"task": t.code, "action": body.action, "content": content,
               "operator": user["display_name"]}
    if not _confirmed(request, body.confirm):
        return ok(preview, dry_run=True,
                  how_to_confirm="确认后同参数重发并加 confirm=true 或 X-Confirm: true")
    from app.models import TaskLog
    lg = TaskLog(task_id=t.id, action=body.action or "remark",
                 content=content, operator=user["display_name"])
    db.add(lg)
    db.flush()
    _audit(db, user, entity="task", entity_id=t.id, label=t.code,
           action="remark", summary="新增办理记录", detail=content)
    db.commit()
    _touch(db, user)
    return ok({"task": t.code, "log_id": lg.id}, dry_run=False)


@router.post("/tasks/urge", summary="催办（默认预览，confirm=true 落库）")
def urge(body: UrgeBody, request: Request,
         db: Session = Depends(get_db), user: dict = Depends(api_user)):
    t = find_task(db, code=body.code, id_=body.id)
    _check_visible(user, t)
    eligible = svc.can_urge_task(user, t)
    preview = {"task": t.code, "eligible": eligible, "note": body.note,
               "urge_count_before": t.urge_count or 0}
    if not _confirmed(request, body.confirm):
        return ok(preview, dry_run=True,
                  how_to_confirm="确认后同参数重发并加 confirm=true 或 X-Confirm: true")
    if not eligible:
        raise ApiError(403, "forbidden", "当前账号无权催办该任务")
    result = svc.urge_task(db, t, operator=user["display_name"], note=body.note)
    _audit(db, user, entity="task", entity_id=t.id, label=t.code,
           action="urge", summary="催办任务", detail=body.note)
    _touch(db, user)
    return ok({"task": t.code, "result": result}, dry_run=False)
