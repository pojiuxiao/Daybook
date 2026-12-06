"""后台管理路由：基础数据维护 + 系统运维 + 用户与权限。

约定：
- 所有写操作都是表单 POST + 303 重定向（刷新不会重复提交）。
- 提示统一走查询参数 `?ok=` / `?err=`，页面顶部渲染成 flash 条。
- 危险操作必须在表单里输入确认词，服务端二次校验（前端 required 只是第一道）。
- 权限：router 级 `require_backend`（管理员+特权用户可进后台）；各模块再按
  `require_perm(模块)` 细粒度拦截；用户管理仅 `require_admin`。
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_admin, require_backend, require_perm
from app.database import get_db
from app.qparams import qint
from app.models import (
    DICT_FIXED_NOTE,
    DICT_KINDS,
    MODULE_CODES,
    MODULE_DESC,
    MODULE_LABELS,
    MODULE_LIST,
    PERM_CODES,
    PERM_LABELS,
    ROLE_CHOICES,
    Department,
    DictItem,
    OpLog,
    OP_ACTION_LABELS,
    OP_ENTITY_LABELS,
    Setting,
    Staff,
    TaskTypeStep,
    User,
    UserPerm,
    USER_ROLE_CHOICES,
    USER_ROLE_LABELS,
)
from app.services import admin_service as adm
from app.services import ai_token_service as aits
from app.services import oplog
from app.services import perm_service
from app.services import restore_service as rst
from app.services import upgrade_service as upg
from app.services import version_service as ver
from app.templating import templates

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_backend)],  # 普通用户禁止进入后台
)

# 危险操作确认词
CONFIRM_WIPE = "清空"
CONFIRM_RESET = "重置"
# 数据还原确认词。刻意与「清空」「重置」都不同 —— 手滑打错字不该触发
CONFIRM_RESTORE = "还原"

# 升级包体检结果暂存：{临时文件名: 体检结果}。
# 只放内存，服务重启就清空 —— 这是有意的：重启后磁盘上的代码可能已经换了，
# 拿旧结论去执行等于拿过期情报下命令。失效就让人重新上传，几秒钟的事。
_PKG_CACHE: dict[str, dict] = {}

# 数据备份包预检结果暂存：{暂存文件名: 预检结果}。
# 同样只放内存：还原是危险操作，宁可让人重新上传一次，也不拿几小时前的
# 旧结论去覆盖同事的真实台账。
_RST_CACHE: dict[str, dict] = {}


# ---------------------------------------------------------------- 小工具


def _as_int(value: str, default: int = 0) -> int:
    """把表单里的文本安全转成整数（乱填不报错，退回默认值）。"""
    try:
        return int(str(value).strip() or default)
    except (TypeError, ValueError):
        return default


def _back(url: str, ok: str = "", err: str = "") -> RedirectResponse:
    # 支持 url 里带 #锚点：提示参数要拼在锚点前面，否则 ?ok= 会被当成锚点的一部分丢掉
    frag = ""
    if "#" in url:
        url, frag = url.split("#", 1)
        frag = "#" + frag
    if ok or err:
        bits = []
        if ok:
            bits.append("ok=" + quote(ok))
        if err:
            bits.append("err=" + quote(err))
        url = url + ("&" if "?" in url else "?") + "&".join(bits)
    return RedirectResponse(url + frag, status_code=303)


def _staff_back(dept: str = "", kw: str = "", sel: int = 0,
               ok: str = "", err: str = "") -> RedirectResponse:
    """人员页改完回跳：保留当前的科室筛选 / 搜索 / 选中高亮，不弹回「全部人员」。

    dept 可能是 '__none__'（未指定科室筛选态），必须保留，不能当成空。
    """
    base = "/admin/staffs"
    q = []
    if dept:
        q.append("dept=" + quote(str(dept)))
    if kw:
        q.append("kw=" + quote(str(kw)))
    if sel:
        q.append("sid=" + str(sel))
    if q:
        base += "?" + "&".join(q)
    return _back(base, ok=ok, err=err)


def _op_user(request: Request, db: Session) -> str:
    """审计日志的操作人：登录用户名，取不到就留空（后台全部路由都要求登录）。"""
    u = get_current_user(request, db)
    return u.username if u else ""


def _staff_label(db: Session, staff_id) -> str:
    """把 staff_id 变成人看得懂的名字，用于审计日志的前后值对比。"""
    if not staff_id:
        return "（未关联）"
    s = db.get(Staff, staff_id)
    return s.name if s else f"（已删除 #{staff_id}）"


@router.get("")
def index(request: Request, db: Session = Depends(get_db), ok: str = "", err: str = ""):
    return templates.TemplateResponse(
        request,
        "admin/index.html",
        {
            "nav": "admin",
            "overview": adm.data_overview(db),
            "storage": adm.storage_stats(),
            "backups": adm.list_backups()[:3],
            "ok": ok,
            "err": err,
        },
    )


# ================================================================ 科室
# 2026-10-26 起科室并入「人员与科室」页（第二个标签），导航里不再单列。
# 老地址 /admin/depts 保留为跳转，书签和旧文档链接不失效。

DEPT_TAB_URL = "/admin/staffs?tab=depts"


@router.get("/depts", dependencies=[Depends(require_perm("staffs"))])
def depts(ok: str = "", err: str = ""):
    """科室页已并入人员管理，这里只做跳转（保留旧书签、旧表单回跳）。"""
    return _back(DEPT_TAB_URL, ok=ok, err=err)


@router.post("/depts/create", dependencies=[Depends(require_perm("staffs"))])
def dept_create(name: str = Form(""), db: Session = Depends(get_db)):
    try:
        d = adm.create_dept(db, name)
        return _back(DEPT_TAB_URL, ok=f"已新增科室「{d.name}」。")
    except adm.AdminError as e:
        return _back(DEPT_TAB_URL, err=str(e))


@router.post("/depts/{did}/update", dependencies=[Depends(require_perm("staffs"))])
def dept_update(
    did: int,
    name: str = Form(""),
    sync_history: str = Form(""),
    db: Session = Depends(get_db),
):
    """科室改名 / 同步历史。

    2026-12-05 大杨要求：科室面板的「发文授权」勾选去掉 —— 发文权限统一在
    「模块授权」页按科室 + 人员配，两处入口容易打架，这里不再接收 can_issue，
    也就不存在「保存一次科室把 issued 顺手关掉」的隐患。
    """
    dept = db.get(Department, did)
    if not dept:
        return _back(DEPT_TAB_URL, err="科室不存在。")
    try:
        synced = adm.update_dept(db, dept, name, sync_history=bool(sync_history))
        tip = f"科室已保存为「{dept.name}」。"
        if sync_history:
            tip += f" 同步更新了 {synced} 条历史记录。"
        return _back(DEPT_TAB_URL, ok=tip)
    except adm.AdminError as e:
        db.rollback()
        return _back(DEPT_TAB_URL, err=str(e))


@router.post("/depts/{did}/toggle", dependencies=[Depends(require_perm("staffs"))])
def dept_toggle(did: int, db: Session = Depends(get_db)):
    dept = db.get(Department, did)
    if not dept:
        return _back(DEPT_TAB_URL, err="科室不存在。")
    try:
        adm.toggle_dept(db, dept)
    except adm.AdminError as e:
        return _back(DEPT_TAB_URL, err=str(e))
    return _back(
        DEPT_TAB_URL,
        ok=f"科室「{dept.name}」已{'启用' if dept.active else '停用'}。"
        + ("" if dept.active else "（不再出现在新任务的下拉框里，历史记录不受影响）"),
    )


@router.post("/depts/{did}/move", dependencies=[Depends(require_perm("staffs"))])
def dept_move(did: int, delta: int = Form(0), db: Session = Depends(get_db)):
    dept = db.get(Department, did)
    if dept:
        adm.move_dept(db, dept, -1 if delta < 0 else 1)
    return _back(DEPT_TAB_URL)


@router.post("/depts/{did}/delete", dependencies=[Depends(require_perm("staffs"))])
def dept_delete(did: int, db: Session = Depends(get_db)):
    dept = db.get(Department, did)
    if not dept:
        return _back(DEPT_TAB_URL, err="科室不存在。")
    try:
        name = dept.name
        adm.delete_dept(db, dept)
        return _back(DEPT_TAB_URL, ok=f"已删除科室「{name}」。")
    except adm.AdminError as e:
        return _back(DEPT_TAB_URL, err=str(e))


# ================================================================ 人员

@router.get("/staffs", dependencies=[Depends(require_perm("staffs"))])
def staffs(
    request: Request,
    db: Session = Depends(get_db),
    ok: str = "",
    err: str = "",
    dept: str = "",
    tab: str = "staffs",
    kw: str = "",
    sid: str = "",
):
    """人员与科室（2026-10-26 合并）：一个页面两个标签，权限点也合成一个。

    人员标签 2026-10-26 改成「左科室树 + 右人员表」，跟医院 HIS 的习惯对齐：
    - dept：左树点中的科室；`__none__` 表示「未指定科室」（空串在 query 里等于不筛选）
    - kw：姓名/电话模糊搜；只影响右表和树的计数，不影响左树全貌
    - sid：右表要高亮的那一行（从树里点人名过来的）
    """
    all_rows = adm.list_staffs(db)
    kw = (kw or "").strip()
    rows = all_rows
    if kw:
        low = kw.lower()
        rows = [
            r
            for r in rows
            if low in (r["staff"].name or "").lower()
            or low in (r["staff"].phone or "").lower()
        ]
    if dept == "__none__":
        rows = [r for r in rows if not (r["staff"].dept or "").strip()]
    elif dept:
        rows = [r for r in rows if r["staff"].dept == dept]

    return templates.TemplateResponse(
        request,
        "admin/staffs.html",
        {
            "nav": "staffs",
            "tab": "depts" if tab == "depts" else "staffs",
            "rows": rows,
            "staff_total": len(all_rows),
            "tree": adm.staffs_tree(db, kw=kw, rows=all_rows),
            "staff_accounts": adm.staff_accounts(db),
            "kw": kw,
            "sel": int(sid) if sid.isdigit() else 0,
            # 科室标签的数据源（原 /admin/depts 的 rows）
            # 2026-12-05：科室面板不再展示「发文授权」，权限一律看「模块授权」页
            "dept_rows": adm.list_depts(db),
            "depts": adm.dept_names(db),
            "all_depts": adm.dept_names(db, only_active=False),
            "roles": ROLE_CHOICES,
            "role_labels": dict(ROLE_CHOICES),
            "dept": dept,
            "ok": ok,
            "err": err,
        },
    )


@router.post("/staffs/create", dependencies=[Depends(require_perm("staffs"))])
def staff_create(
    name: str = Form(""),
    dept: str = Form(""),
    role: str = Form("handler"),
    phone: str = Form(""),
    back_dept: str = Form(""),
    back_kw: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        s = adm.create_staff(db, name, dept, role, phone)
        return _staff_back(back_dept, back_kw, ok=f"已新增人员「{s.name}」。")
    except adm.AdminError as e:
        return _staff_back(back_dept, back_kw, err=str(e))


@router.post("/staffs/{sid}/update", dependencies=[Depends(require_perm("staffs"))])
def staff_update(
    sid: int,
    name: str = Form(""),
    dept: str = Form(""),
    role: str = Form("handler"),
    phone: str = Form(""),
    sync_history: str = Form(""),
    back_dept: str = Form(""),
    back_kw: str = Form(""),
    back_sel: str = Form(""),
    db: Session = Depends(get_db),
):
    staff = db.get(Staff, sid)
    if not staff:
        return _staff_back(back_dept, back_kw, err="人员不存在。")
    try:
        synced = adm.update_staff(
            db, staff, name, dept, role, phone, sync_history=bool(sync_history)
        )
        tip = f"人员「{staff.name}」已更新。"
        if sync_history and synced:
            tip += f" 同步更新了 {synced} 条历史记录。"
        sel = int(back_sel) if back_sel.isdigit() else 0
        return _staff_back(back_dept, back_kw, sel=sel, ok=tip)
    except adm.AdminError as e:
        sel = int(back_sel) if back_sel.isdigit() else 0
        return _staff_back(back_dept, back_kw, sel=sel, err=str(e))


@router.post("/staffs/{sid}/toggle", dependencies=[Depends(require_perm("staffs"))])
def staff_toggle(
    sid: int,
    back_dept: str = Form(""),
    back_kw: str = Form(""),
    back_sel: str = Form(""),
    db: Session = Depends(get_db),
):
    staff = db.get(Staff, sid)
    if not staff:
        return _staff_back(back_dept, back_kw, err="人员不存在。")
    adm.toggle_staff(db, staff)
    sel = int(back_sel) if back_sel.isdigit() else 0
    return _staff_back(
        back_dept, back_kw, sel=sel,
        ok=f"「{staff.name}」已{'启用' if staff.active else '停用'}。"
        + ("" if staff.active else "（不再出现在下拉框里，其历史任务与办理记录保留）"),
    )


@router.post("/staffs/{sid}/delete", dependencies=[Depends(require_perm("staffs"))])
def staff_delete(
    sid: int,
    back_dept: str = Form(""),
    back_kw: str = Form(""),
    db: Session = Depends(get_db),
):
    staff = db.get(Staff, sid)
    if not staff:
        return _staff_back(back_dept, back_kw, err="人员不存在。")
    try:
        name = staff.name
        adm.delete_staff(db, staff)
        return _staff_back(back_dept, back_kw, ok=f"已删除人员「{name}」。")
    except adm.AdminError as e:
        return _staff_back(back_dept, back_kw, err=str(e))


# ================================================================ 字典

@router.get("/dicts", dependencies=[Depends(require_perm("dicts"))])
def dicts(
    request: Request,
    db: Session = Depends(get_db),
    ok: str = "",
    err: str = "",
    sel: str = "",
):
    """字典维护。sel=选中的取值 id —— 右栏在该分类下显示它的编辑表单，
    没选中就显示「新增」。左表格只读，不堆按钮。

    参数用 str + qint：空串（?sel=）不能直接声明 int|None，FastAPI 会判 422。
    """
    sel_id = qint(sel)
    grouped = []
    for kind, name, desc in DICT_KINDS:
        items = adm.list_dict_items(db, kind)
        # 键名不能叫 items —— Jinja 里 g.items 会解析成 dict 的 items 方法
        entries = [{"item": it, "refs": adm.dict_item_refs(db, it)} for it in items]
        grouped.append(
            {
                "kind": kind,
                "name": name,
                "desc": desc,
                "entries": entries,
                # 选中项只可能出现在它自己所属的分类里，其它分类照旧显示新增表单
                "selected": next((e for e in entries if e["item"].id == sel_id), None),
            }
        )
    return templates.TemplateResponse(
        request,
        "admin/dicts.html",
        {
            "nav": "dicts",
            "grouped": grouped,
            "fixed_note": DICT_FIXED_NOTE,
            "sel_id": sel_id,
            "ok": ok,
            "err": err,
        },
    )


@router.post("/dicts/create", dependencies=[Depends(require_perm("dicts"))])
def dict_create(
    kind: str = Form(""),
    label: str = Form(""),
    code: str = Form(""),
    is_default: str = Form(""),
    remark: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        adm.create_dict_item(db, kind, label, code, bool(is_default), remark)
        # 新增完回到该分类：不选中任何项，右栏还是新增表单，方便连着加
        return _back(f"/admin/dicts#k-{kind}", ok=f"已新增取值「{label}」。")
    except adm.AdminError as e:
        return _back(f"/admin/dicts#k-{kind}", err=str(e))


@router.post("/dicts/{iid}/update", dependencies=[Depends(require_perm("dicts"))])
def dict_update(
    iid: int,
    label: str = Form(""),
    code: str = Form(""),
    remark: str = Form(""),
    sync_history: str = Form(""),
    db: Session = Depends(get_db),
):
    item = db.get(DictItem, iid)
    if not item:
        return _back("/admin/dicts", err="字典项不存在。")
    try:
        synced = adm.update_dict_item(
            db, item, label, code, remark, sync_history=bool(sync_history)
        )
        tip = f"取值「{item.label}」已更新。"
        if sync_history and synced:
            tip += f" 同步更新了 {synced} 条事件。"
        # 保存后仍停在这一条上，方便接着改
        return _back(f"/admin/dicts?sel={item.id}#k-{item.kind}", ok=tip)
    except adm.AdminError as e:
        return _back(f"/admin/dicts?sel={item.id}#k-{item.kind}", err=str(e))


@router.post("/dicts/{iid}/default", dependencies=[Depends(require_perm("dicts"))])
def dict_default(iid: int, db: Session = Depends(get_db)):
    item = db.get(DictItem, iid)
    if not item:
        return _back("/admin/dicts", err="字典项不存在。")
    adm.set_dict_default(db, item)
    return _back(
        f"/admin/dicts?sel={item.id}#k-{item.kind}",
        ok=f"已把「{item.label}」设为新建表单的默认选中项。",
    )


@router.post("/dicts/{iid}/toggle", dependencies=[Depends(require_perm("dicts"))])
def dict_toggle(iid: int, db: Session = Depends(get_db)):
    item = db.get(DictItem, iid)
    if not item:
        return _back("/admin/dicts", err="字典项不存在。")
    adm.toggle_dict_item(db, item)
    return _back(
        f"/admin/dicts?sel={item.id}#k-{item.kind}",
        ok=f"取值「{item.label}」已{'启用' if item.active else '停用'}。",
    )


@router.post("/dicts/{iid}/move", dependencies=[Depends(require_perm("dicts"))])
def dict_move(
    iid: int,
    delta: int = Form(0),
    sel: str = Form(""),
    db: Session = Depends(get_db),
):
    item = db.get(DictItem, iid)
    if not item:
        return _back("/admin/dicts", err="字典项不存在。")
    adm.move_dict_item(db, item, -1 if delta < 0 else 1)
    # 正在看某一条时调顺序，别把人从选中状态里踢出去
    keep = qint(sel) or item.id
    return _back(f"/admin/dicts?sel={keep}#k-{item.kind}")


@router.post("/dicts/{iid}/delete", dependencies=[Depends(require_perm("dicts"))])
def dict_delete(iid: int, db: Session = Depends(get_db)):
    item = db.get(DictItem, iid)
    if not item:
        return _back("/admin/dicts", err="字典项不存在。")
    try:
        label = item.label
        kind = item.kind
        adm.delete_dict_item(db, item)
        # 删掉了就没有选中项了，回该分类的新增状态
        return _back(f"/admin/dicts#k-{kind}", ok=f"已删除取值「{label}」。")
    except adm.AdminError as e:
        return _back(f"/admin/dicts?sel={iid}#k-{item.kind}", err=str(e))


# ================================================================ 任务类型与固定步骤

@router.get("/phases", dependencies=[Depends(require_perm("types"))])
def phases_moved():
    """旧入口（v0.5.x 的「办理阶段」）→ 已并入任务类型，保留跳转免得书签失效。"""
    return RedirectResponse("/admin/types", status_code=303)


@router.get("/types", dependencies=[Depends(require_perm("types"))])
def types(request: Request, db: Session = Depends(get_db), ok: str = "", err: str = ""):
    idx = adm.task_type_index(db)
    rows = [
        {
            "t": t,
            "refs": idx["tasks"].get(t.id, 0) + idx["defs"].get(t.id, 0),
            "steps": adm.list_task_type_steps(db, t.id),
        }
        for t in adm.list_task_types(db)
    ]
    return templates.TemplateResponse(
        request,
        "admin/types.html",
        {"nav": "types", "rows": rows, "ok": ok, "err": err},
    )


@router.get("/types/{tid}", dependencies=[Depends(require_perm("types"))])
def type_detail(
    tid: int, request: Request, db: Session = Depends(get_db), ok: str = "", err: str = ""
):
    t = adm.get_task_type(db, tid)
    if not t:
        return _back("/admin/types", err="任务类型不存在。")
    return templates.TemplateResponse(
        request,
        "admin/type_detail.html",
        {
            "nav": "types",
            "t": t,
            "steps": adm.list_task_type_steps(db, t.id),
            "step_refs": {s.id: adm.step_refs(db, s) for s in t.steps},
            "depts": adm.dept_names(db, only_active=False),
            "staffs": [
                s.name
                for s in db.query(Staff).filter(Staff.active.is_(True)).order_by(Staff.dept).all()
            ],
            "ok": ok,
            "err": err,
        },
    )


@router.post("/types/create", dependencies=[Depends(require_perm("types"))])
def type_create(name: str = Form(""), remark: str = Form(""), db: Session = Depends(get_db)):
    try:
        t = adm.create_task_type(db, name, remark)
        return _back(f"/admin/types/{t.id}", ok=f"已新增任务类型「{t.name}」，接着把它的固定步骤排出来。")
    except adm.AdminError as e:
        return _back("/admin/types", err=str(e))


@router.post("/types/{tid}/update", dependencies=[Depends(require_perm("types"))])
def type_update(
    tid: int, name: str = Form(""), remark: str = Form(""), db: Session = Depends(get_db)
):
    t = adm.get_task_type(db, tid)
    if not t:
        return _back("/admin/types", err="任务类型不存在。")
    try:
        adm.update_task_type(db, t, name, remark)
        return _back("/admin/types", ok=f"任务类型「{t.name}」已更新（历史任务显示的也是新名）。")
    except adm.AdminError as e:
        return _back("/admin/types", err=str(e))


@router.post("/types/{tid}/toggle", dependencies=[Depends(require_perm("types"))])
def type_toggle(tid: int, db: Session = Depends(get_db)):
    t = adm.get_task_type(db, tid)
    if not t:
        return _back("/admin/types", err="任务类型不存在。")
    adm.toggle_task_type(db, t)
    return _back(
        "/admin/types",
        ok=f"类型「{t.name}」已{'启用' if t.active else '停用'}。"
        + ("" if t.active else "（不再出现在拆解/套用下拉框里，已有任务照常）"),
    )


@router.post("/types/{tid}/move", dependencies=[Depends(require_perm("types"))])
def type_move(tid: int, delta: int = Form(0), db: Session = Depends(get_db)):
    t = adm.get_task_type(db, tid)
    if t:
        adm.move_task_type(db, t, -1 if delta < 0 else 1)
    return _back("/admin/types")


@router.post("/types/{tid}/delete", dependencies=[Depends(require_perm("types"))])
def type_delete(tid: int, db: Session = Depends(get_db)):
    t = adm.get_task_type(db, tid)
    if not t:
        return _back("/admin/types", err="任务类型不存在。")
    try:
        name = t.name
        adm.delete_task_type(db, t)
        return _back("/admin/types", ok=f"已删除任务类型「{name}」及其步骤。")
    except adm.AdminError as e:
        return _back("/admin/types", err=str(e))


@router.post("/types/{tid}/steps/create", dependencies=[Depends(require_perm("types"))])
def step_create(
    tid: int,
    name: str = Form(""),
    deliverable: str = Form(""),
    dept: str = Form(""),
    owner: str = Form(""),
    days: str = Form("0"),
    remark: str = Form(""),
    db: Session = Depends(get_db),
):
    t = adm.get_task_type(db, tid)
    if not t:
        return _back("/admin/types", err="任务类型不存在。")
    try:
        s = adm.create_task_type_step(
            db, t, name, deliverable, dept, owner, _as_int(days), remark
        )
        return _back(f"/admin/types/{t.id}", ok=f"已新增步骤「{s.name}」。")
    except adm.AdminError as e:
        return _back(f"/admin/types/{t.id}", err=str(e))


@router.post("/types/{tid}/steps/{sid}/update", dependencies=[Depends(require_perm("types"))])
def step_update(
    tid: int,
    sid: int,
    name: str = Form(""),
    deliverable: str = Form(""),
    dept: str = Form(""),
    owner: str = Form(""),
    days: str = Form("0"),
    remark: str = Form(""),
    sync_history: str = Form(""),
    db: Session = Depends(get_db),
):
    s = db.get(TaskTypeStep, sid)
    if not s or s.type_id != tid:
        return _back(f"/admin/types/{tid}", err="步骤不存在。")
    try:
        synced = adm.update_task_type_step(
            db, s, name, deliverable, dept, owner, _as_int(days), remark,
            sync_history=bool(sync_history),
        )
        tip = f"步骤「{s.name}」已更新。"
        if sync_history:
            tip += (
                f" 同步更新了 {synced} 条任务的办理阶段。"
                if synced
                else " 没有历史任务用到这个步骤，无需同步。"
            )
        return _back(f"/admin/types/{tid}", ok=tip)
    except adm.AdminError as e:
        return _back(f"/admin/types/{tid}", err=str(e))


@router.post("/types/{tid}/steps/{sid}/toggle", dependencies=[Depends(require_perm("types"))])
def step_toggle(tid: int, sid: int, db: Session = Depends(get_db)):
    s = db.get(TaskTypeStep, sid)
    if not s or s.type_id != tid:
        return _back(f"/admin/types/{tid}", err="步骤不存在。")
    adm.toggle_task_type_step(db, s)
    return _back(
        f"/admin/types/{tid}",
        ok=f"步骤「{s.name}」已{'启用' if s.active else '停用'}。"
        + ("" if s.active else "（铺开阶段时会跳过这一步，已有任务的阶段不受影响）"),
    )


@router.post("/types/{tid}/steps/{sid}/move", dependencies=[Depends(require_perm("types"))])
def step_move(tid: int, sid: int, delta: int = Form(0), db: Session = Depends(get_db)):
    s = db.get(TaskTypeStep, sid)
    if s and s.type_id == tid:
        adm.move_task_type_step(db, s, -1 if delta < 0 else 1)
    return _back(f"/admin/types/{tid}")


@router.post("/types/{tid}/steps/{sid}/delete", dependencies=[Depends(require_perm("types"))])
def step_delete(tid: int, sid: int, db: Session = Depends(get_db)):
    s = db.get(TaskTypeStep, sid)
    if not s or s.type_id != tid:
        return _back(f"/admin/types/{tid}", err="步骤不存在。")
    try:
        name = s.name
        adm.delete_task_type_step(db, s)
        return _back(f"/admin/types/{tid}", ok=f"已删除步骤「{name}」。")
    except adm.AdminError as e:
        return _back(f"/admin/types/{tid}", err=str(e))


# ================================================================ AI 助手密钥


def _new_token_id(raw) -> int | None:
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


@router.get("/ai-tokens", dependencies=[Depends(require_perm("system"))])
def ai_tokens(request: Request, db: Session = Depends(get_db), ok: str = "", err: str = ""):
    """管理员视图：查看/签发/撤销所有人的 AI 密钥。"""
    plain = aits.reveal(_new_token_id(request.query_params.get("new")))
    return templates.TemplateResponse(
        request,
        "admin/ai_tokens.html",
        {
            "nav": "ai_tokens",
            "rows": aits.list_tokens(db),
            "users": db.query(User).order_by(User.username).all(),
            "plaintext": plain,
            "self_service": False,
            "ok": ok,
            "err": err,
        },
    )


@router.post("/ai-tokens/create", dependencies=[Depends(require_perm("system"))])
def ai_token_create(
    request: Request,
    user_id: int = Form(0),
    name: str = Form(""),
    db: Session = Depends(get_db),
):
    try:
        rec = aits.issue(db, user_id, name)
    except ValueError as exc:
        return _back("/admin/ai-tokens", err=str(exc))
    oplog.log(
        db, entity="ai_token", entity_id=rec.id, entity_label=name or "AI 密钥",
        action="create", summary=f"为 {rec.user.username} 签发 AI 密钥",
        detail=f"前缀 {rec.prefix}", operator=_op_user(request, db),
    )
    db.commit()  # oplog.log 不 commit，跟随调用方事务
    return _back(
        f"/admin/ai-tokens?new={rec.id}", ok="密钥已生成，请在下方复制（只显示一次）"
    )


@router.post("/ai-tokens/{tid}/revoke", dependencies=[Depends(require_perm("system"))])
def ai_token_revoke(
    tid: int, request: Request, db: Session = Depends(get_db)
):
    if aits.revoke(db, tid):
        oplog.log(
            db, entity="ai_token", entity_id=tid, entity_label="AI 密钥",
            action="revoke", summary="撤销 AI 密钥", operator=_op_user(request, db),
        )
        db.commit()  # oplog.log 不 commit，跟随调用方事务
        return _back("/admin/ai-tokens", ok="密钥已撤销，下一次 MCP 调用立即失效")
    return _back("/admin/ai-tokens", err="找不到该密钥或它已被撤销")


# ================================================================ 系统运维

@router.get("/system", dependencies=[Depends(require_perm("system"))])
def system(
    request: Request,
    db: Session = Depends(get_db),
    ok: str = "",
    err: str = "",
    check: str = "",
):
    from app.services import db_migrate as dbmig

    return templates.TemplateResponse(
        request,
        "admin/system.html",
        {
            "nav": "system",
            "overview": adm.data_overview(db),
            "storage": adm.storage_stats(),
            "backups": adm.list_backups(),
            "keep": adm.BACKUP_KEEP,
            "health": adm.archive_health(db) if check else None,
            "confirm_wipe": CONFIRM_WIPE,
            "confirm_reset": CONFIRM_RESET,
            "run": upg.running_code_info(),
            "code_backups": upg.list_code_backups(limit=5),
            "verinfo": ver.version_info(),
            "dbmigrate": dbmig.status(),
            "free_space": rst.free_space_human(),
            "approval_mode": adm.get_approval_mode(db),
            "ok": ok,
            "err": err,
        },
    )


@router.post("/system/approval-mode", dependencies=[Depends(require_perm("system"))])
def system_approval_mode(mode: str = Form(""), db: Session = Depends(get_db)):
    """切换审核模式：self=科室自审（别的科室仅记录）；strict=多科室真实审核会签。"""
    if mode not in ("self", "strict"):
        return _back("/admin/system", err="审核模式只能是 self 或 strict")
    adm.set_approval_mode(db, mode)
    label = "科室自审" if mode == "self" else "多科室严审"
    return _back("/admin/system", ok=f"审核模式已切换为「{label}」")


@router.post("/system/db-migrate/run", dependencies=[Depends(require_perm("system"))])
def system_db_migrate_run():
    """手动执行数据库迁移：代码没变、但想补跑迁移，或自动迁移失败时兜底。"""
    import json
    import subprocess
    import sys

    from app.config import BASE_DIR

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "app.db_migrate_cli", "run"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except Exception as e:  # noqa: BLE001
        return _back("/admin/system", err=f"无法启动迁移进程：{e}")
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        err = out or (proc.stderr or "") or "未知错误"
        return _back("/admin/system", err=f"迁移失败：{err[:300]}")
    try:
        data = json.loads(out)
    except Exception:
        return _back("/admin/system", err=f"迁移输出无法解析：{out[:200]}")
    if data.get("error"):
        return _back("/admin/system", err=f"迁移未全部完成：{data['error'][:300]}")
    n = data.get("count", 0)
    if n == 0:
        return _back("/admin/system", ok="没有待执行的数据库迁移，库结构已是最新。")
    return _back(
        "/admin/system",
        ok=f"已执行 {n} 条数据库迁移：{', '.join(data.get('applied', []))}。请重启服务使新结构生效。",
    )


@router.post("/system/backup", dependencies=[Depends(require_perm("backup"))])
def system_backup(note: str = Form(""), db: Session = Depends(get_db)):
    try:
        info = adm.create_backup(note)
        return _back(
            "/admin/system",
            ok=f"备份完成：{info['name']}（{info['size_human']}，"
            f"含事件 {info['docs']} 条、档案文件 {info['archive_files']} 个）",
        )
    except Exception as e:  # 备份失败要把真实原因告诉管理员
        return _back("/admin/system", err=f"备份失败：{e}")


# ---------------------------------------------------------------- 代码升级
# 只换程序文件，data\ 一个字节都不碰（数据库迁移仍手工做，见 DEPLOY_GUIDE）。


def _upgrade_token() -> str:
    """升级确认词：必须手打，防误点。"""
    return "升级"


@router.post("/system/upgrade/check", dependencies=[Depends(require_perm("system"))])
def system_upgrade_check(file: UploadFile = File(...)):
    """收包 → 只读体检 → 把结果放会话里，跳到确认页。**这一步不动任何文件。**"""
    name = (file.filename or "").lower()
    if not name.endswith(".zip"):
        return _back("/admin/system", err="升级包必须是 zip 格式（把新版本代码打成 zip）。")

    upg.UPLOAD_TMP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = upg.UPLOAD_TMP_DIR / f"pkg_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.zip"
    try:
        with open(tmp, "wb") as fout:
            shutil.copyfileobj(file.file, fout, length=1024 * 256)
    except Exception as e:
        tmp.unlink(missing_ok=True)
        return _back("/admin/system", err=f"上传失败：{e}")
    finally:
        try:
            file.file.close()
        except Exception:
            pass

    try:
        info = upg.inspect_package(tmp)
    except upg.UpgradeError as e:
        tmp.unlink(missing_ok=True)
        return _back("/admin/system", err=str(e))
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        return _back("/admin/system", err=f"升级包体检失败：{e}")

    # 包先留在临时区，确认页上点"执行"才真正动手
    _PKG_CACHE[tmp.name] = info
    return _back(f"/admin/system/upgrade/{tmp.name}")


@router.get("/system/upgrade/{token}", dependencies=[Depends(require_perm("system"))])
def system_upgrade_confirm(
    request: Request,
    token: str,
    db: Session = Depends(get_db),
    ok: str = "",
    err: str = "",
    done: str = "",
):
    """确认页：把包里会发生的事一条条摊开给人看，再让人输入确认词。"""
    info = _PKG_CACHE.get(token)
    pkg = upg.UPLOAD_TMP_DIR / token
    if info is None or not pkg.is_file():
        return _back("/admin/system", err="升级包已失效（服务可能重启过），请重新上传。")

    return templates.TemplateResponse(
        request,
        "admin/upgrade.html",
        {
            "nav": "system",
            "info": info,
            "token": token,
            "confirm_word": _upgrade_token(),
            "run": upg.running_code_info(),
            "code_backups": upg.list_code_backups(limit=5),
            "keep": adm.BACKUP_KEEP,
            "ok": ok,
            "err": err,
            "done": done,
        },
    )


@router.post("/system/upgrade/{token}/apply", dependencies=[Depends(require_perm("system"))])
def system_upgrade_apply(
    token: str,
    confirm: str = Form(""),
    note: str = Form(""),
):
    """真正执行：备份 → 替换 → 删除。**不重启服务，重启必须人来做。**"""
    if (confirm or "").strip() != _upgrade_token():
        return _back(f"/admin/system/upgrade/{token}", err=f"确认词不对，请输入「{_upgrade_token()}」两个字。")

    info = _PKG_CACHE.get(token)
    pkg = upg.UPLOAD_TMP_DIR / token
    if info is None or not pkg.is_file():
        return _back("/admin/system", err="升级包已失效（服务可能重启过），请重新上传。")

    # 第二个 AI 会话可能同时改代码 —— 执行前按磁盘现况重新体检一次，
    # 避免拿几分钟前的旧结论去覆盖别人刚改的文件。
    try:
        fresh = upg.inspect_package(pkg)
    except upg.UpgradeError as e:
        return _back(f"/admin/system/upgrade/{token}", err=f"执行前复检失败：{e}")

    try:
        result = upg.apply_package(pkg, fresh, note=note)
    except upg.UpgradeError as e:
        return _back(f"/admin/system/upgrade/{token}", err=str(e))
    except Exception as e:  # noqa: BLE001
        return _back(f"/admin/system/upgrade/{token}", err=f"升级失败：{e}")

    _PKG_CACHE.pop(token, None)
    pkg.unlink(missing_ok=True)

    bits = [
        f"代码升级完成：写入 {result['applied']} 个文件",
    ]
    if result["deleted"]:
        bits.append(f"删除 {result['deleted']} 个退役文件")
    dm = result.get("db_migrate") or {}
    if dm.get("error"):
        bits.append(f"⚠ 数据库迁移未成功：{dm['error'][:200]}")
    elif dm.get("count"):
        bits.append(f"数据库迁移执行 {dm['count']} 条：{', '.join(dm.get('applied', []))}")
    else:
        bits.append("数据库迁移：无需变更")
    bits.append(f"升级前已自动备份到 data\\backups\\code\\{result['backup']['name']}")
    bits.append("⚠ 请立刻重启服务，新代码才会生效")
    return _back("/admin/system", ok="；".join(bits) + "。")


@router.post("/system/upgrade/rollback", dependencies=[Depends(require_perm("system"))])
def system_upgrade_rollback(name: str = Form(""), confirm: str = Form("")):
    """把某份代码备份整套还原（升级后发现新版本有问题时的退路）。"""
    if (confirm or "").strip() != "回滚":
        return _back("/admin/system", err="确认词不对，请输入「回滚」两个字。")
    try:
        r = upg.rollback(name)
        return _back(
            "/admin/system",
            ok=f"已回滚 {r['restored']} 个文件到 {r['source']}；"
            f"回滚前的状态另存为 {r['safety_backup']}。⚠ 请重启服务。",
        )
    except upg.UpgradeError as e:
        return _back("/admin/system", err=str(e))
    except Exception as e:  # noqa: BLE001
        return _back("/admin/system", err=f"回滚失败：{e}")

@router.get("/backup/{name}", dependencies=[Depends(require_perm("backup"))])
def backup_download(name: str):
    try:
        p = adm.backup_path(name)
    except adm.AdminError as e:
        return _back("/admin/system", err=str(e))
    return FileResponse(str(p), filename=p.name, media_type="application/zip")


@router.post("/backup/{name}/delete", dependencies=[Depends(require_perm("backup"))])
def backup_delete(name: str):
    try:
        adm.delete_backup(name)
        return _back("/admin/system", ok=f"已删除备份 {name}。")
    except adm.AdminError as e:
        return _back("/admin/system", err=str(e))


# ---------------------------------------------------------------- 数据还原
# 从备份包把台账和档案还原回某个时间点。只换 data\ 里的数据，程序文件不动。

# 系统里现成的备份包直接拿去还原（省得下载再上传）
@router.get("/restore/from-local/{name}", dependencies=[Depends(require_perm("danger"))])
def system_restore_from_local(
    request: Request,
    name: str,
    db: Session = Depends(get_db),
    ok: str = "",
    err: str = "",
):
    r"""从 data\backups 里已有的备份包开始还原 —— 只读预检，跳到确认页。"""
    try:
        p = adm.backup_path(name)
    except adm.AdminError as e:
        return _back("/admin/system", err=str(e))

    # 拷一份到暂存区再预检：让「本地备份」和「上传备份」走完全相同的一条
    # 还原路径，避免两条路各有一处漏洞。
    # 用 shutil.copyfile 而不是 open(...,'rb') 手工拷贝 —— 后者忘了关句柄
    # 会一直占着原备份文件，别人就删不掉了（Windows 上文件被占用时删除会失败）。
    try:
        with open(str(p), "rb") as fsrc:
            staged = rst.save_upload(fsrc, p.name)
        info = rst.inspect_backup(staged)
    except rst.RestoreError as e:
        return _back("/admin/system", err=str(e))
    except Exception as e:  # noqa: BLE001
        return _back("/admin/system", err=f"预检失败：{e}")

    info["source"] = f"本机备份 {name}"
    _RST_CACHE[staged.name] = info
    return _back(f"/admin/system/restore/{staged.name}")


# 上传一份备份包做还原
@router.post("/system/restore/check", dependencies=[Depends(require_perm("danger"))])
def system_restore_check(file: UploadFile = File(...)):
    """收包 → 只读预检 → 确认页。**这一步不动任何数据。**"""
    name = (file.filename or "").lower()
    if not name.endswith(".zip"):
        return _back("/admin/system", err="请上传 zip 格式的**数据备份**包（在「一键备份」里生成的那种）。")

    try:
        staged = rst.save_upload(file.file, name)
    except rst.RestoreError as e:
        return _back("/admin/system", err=str(e))
    finally:
        try:
            file.file.close()
        except Exception:
            pass

    try:
        info = rst.inspect_backup(staged)
    except rst.RestoreError as e:
        staged.unlink(missing_ok=True)
        return _back("/admin/system", err=str(e))
    except Exception as e:  # noqa: BLE001
        staged.unlink(missing_ok=True)
        return _back("/admin/system", err=f"预检失败：{e}")

    info["source"] = f"上传的文件 {file.filename}"
    _RST_CACHE[staged.name] = info
    return _back(f"/admin/system/restore/{staged.name}")


@router.get("/system/restore/{token}", dependencies=[Depends(require_perm("danger"))])
def system_restore_confirm(
    request: Request,
    token: str,
    db: Session = Depends(get_db),
    ok: str = "",
    err: str = "",
    done: str = "",
):
    """确认页：把"将要发生什么"摊开，包括备份里有多少数据 vs 现在有多少。"""
    try:
        pkg = rst.uploaded_path(token)
    except rst.RestoreError as e:
        return _back("/admin/system", err=str(e))

    info = _RST_CACHE.get(token)
    if info is None:
        # 服务重启过，预检结论作废 —— 还原是危险操作，重新预检一次
        try:
            info = rst.inspect_backup(pkg)
        except rst.RestoreError as e:
            return _back("/admin/system", err=str(e))
        info["source"] = f"备份包 {pkg.name}"
        _RST_CACHE[token] = info

    return templates.TemplateResponse(
        request,
        "admin/restore.html",
        {
            "nav": "system",
            "info": info,
            "token": token,
            "confirm_word": CONFIRM_RESTORE,
            "verinfo": ver.version_info(),
            "ok": ok,
            "err": err,
            "done": done,
        },
    )


@router.post("/system/restore/{token}/apply", dependencies=[Depends(require_perm("danger"))])
def system_restore_apply(
    token: str,
    confirm: str = Form(""),
    note: str = Form(""),
):
    """真正还原：留退路 → 换库 → 换档案。**不重启服务，重启必须人来做。**"""
    if (confirm or "").strip() != CONFIRM_RESTORE:
        return _back(f"/admin/system/restore/{token}", err=f"确认词不对，请输入「{CONFIRM_RESTORE}」两个字。")

    try:
        pkg = rst.uploaded_path(token)
    except rst.RestoreError as e:
        return _back("/admin/system", err=str(e))

    info = _RST_CACHE.get(token)
    # 执行前按现况重新预检一次：几分钟前预检的是"当时"的库，
    # 期间可能又有人录了新数据，摊给管理员看的对比数字得是新鲜的。
    try:
        fresh = rst.inspect_backup(pkg)
        fresh["source"] = info.get("source", "") if info else ""
    except rst.RestoreError as e:
        return _back(f"/admin/system/restore/{token}", err=f"执行前复检失败：{e}")

    try:
        result = rst.apply_restore(pkg, fresh, note=note)
    except rst.RestoreError as e:
        return _back(f"/admin/system/restore/{token}", err=str(e))
    except Exception as e:  # noqa: BLE001
        return _back(f"/admin/system/restore/{token}", err=f"还原失败：{e}")

    _RST_CACHE.pop(token, None)
    pkg.unlink(missing_ok=True)

    r = result["restored"]
    bits = [
        f"数据还原完成：事件 {r['docs'] if r['docs'] is not None else '?'} 条、"
        f"任务 {r['tasks'] if r['tasks'] is not None else '?'} 条、"
        f"档案 {result['archive_files']} 个文件",
    ]
    bits.append(f"还原前的数据已存为 data\\backups\\{result['safety_backup']}")
    if result["safety_warning"]:
        bits.append("⚠ " + result["safety_warning"])
    bits.append("⚠ 请立刻重启服务，还原后的数据才会生效")
    return _back("/admin/system", ok="；".join(bits) + "。")


@router.post("/system/clean-orphans", dependencies=[Depends(require_perm("system"))])
def system_clean_orphans(db: Session = Depends(get_db)):
    try:
        n = adm.clean_orphans(db)
        return _back("/admin/system", ok=f"已清理 {n} 个孤儿档案文件（磁盘有、库里没有记录）。")
    except Exception as e:
        return _back("/admin/system", err=f"清理失败：{e}")


@router.post("/system/wipe", dependencies=[Depends(require_perm("danger"))])
def system_wipe(
    confirm: str = Form(""),
    remove_files: str = Form(""),
    db: Session = Depends(get_db),
):
    if (confirm or "").strip() != CONFIRM_WIPE:
        return _back("/admin/system", err=f"确认词不对，请输入「{CONFIRM_WIPE}」两个字。")
    try:
        c = adm.wipe_business_data(db, remove_files=bool(remove_files))
        return _back(
            "/admin/system",
            ok=f"已清空业务数据：事件 {c['docs']}、任务 {c['tasks']}、办理记录 {c['logs']}、"
            f"佐证材料 {c['attachments']}、档案记录 {c['doc_files'] + c['task_files']}。"
            "科室/人员/字典保留。",
        )
    except Exception as e:
        return _back("/admin/system", err=f"清空失败：{e}")


@router.post("/system/reset-demo", dependencies=[Depends(require_perm("danger"))])
def system_reset_demo(confirm: str = Form(""), db: Session = Depends(get_db)):
    if (confirm or "").strip() != CONFIRM_RESET:
        return _back("/admin/system", err=f"确认词不对，请输入「{CONFIRM_RESET}」两个字。")
    try:
        adm.reset_demo_data(db)
        return _back("/admin/system", ok="已恢复出厂演示数据（含科室、人员、字典）。")
    except Exception as e:
        return _back("/admin/system", err=f"重置失败：{e}")


# ================================================================ 业务模块授权（2026-12-05，管理员专属）
# 口径：科室开通 ∩ 人员被授权；科室督办自动拥有本科室已开通的全部模块；
# 未关联人员的普通账号一个模块都没有。后台 7 个权限点不走这里。

@router.get("/modules", dependencies=[Depends(require_admin)])
def modules(request: Request, db: Session = Depends(get_db), ok: str = "", err: str = ""):
    """左右栏授权页（2026-12-05 改版）：左边科室、右边该科室人员，逐行「授权」弹窗勾选即存。"""
    store_row = db.query(Setting).filter(Setting.key == "asset_store_dept").first()
    return templates.TemplateResponse(
        request,
        "admin/modules.html",
        {
            "nav": "modules",
            "panels": perm_service.panels(db),
            "modules": MODULE_LIST,
            "modules_json": [
                {"code": c, "label": lbl, "desc": MODULE_DESC.get(c, "")} for c, lbl in MODULE_LIST
            ],
            "module_total": len(MODULE_LIST),
            # 资产仓库科室（2026-12-05）：全院一个，出入库/送修/报废处置归它
            "store_dept": (store_row.value if store_row else "").strip(),
            "depts": [d.name for d in db.query(Department).filter(Department.active.is_(True))
                      .order_by(Department.sort, Department.name).all()],
            "ok": ok,
            "err": err,
        },
    )


@router.post("/modules/store", dependencies=[Depends(require_admin)])
def modules_store(request: Request, dept: str = Form(""), db: Session = Depends(get_db)):
    """设置「资产仓库科室」：只接受存在的科室名，空串表示清空（谁都不能登记，只剩管理员）。"""
    dept = (dept or "").strip()
    if dept and not db.query(Department).filter(Department.name == dept).first():
        return _back("/admin/modules", err=f"科室「{dept}」不存在。")
    row = db.query(Setting).filter(Setting.key == "asset_store_dept").first()
    if row is None:
        db.add(Setting(key="asset_store_dept", value=dept, label="资产仓库科室",
                       remark="全院的资产出入库、送修、报废处置归这个科室；其它科室只能申领/报修/报废申请"))
    else:
        row.value = dept
    db.commit()
    oplog.log(db, entity="module", action="perms",
              summary=f"资产仓库科室设为「{dept}」" if dept else "清空资产仓库科室",
              operator=(request.state.user or {}).get("username", ""))
    db.commit()
    return _back("/admin/modules", ok=(f"资产仓库科室已设为「{dept}」。" if dept else "已清空资产仓库科室。"))


@router.post("/modules/toggle", dependencies=[Depends(require_admin)])
async def modules_toggle(request: Request, db: Session = Depends(get_db)):
    """单模块开关，勾上即授权、取消即收回（前端弹窗里 change 时直接调）。

    参数：scope=dept|staff、key=科室名 / 人员 id、module、on=1|0。
    返回 JSON：{ok, granted:[...]}，前端据此刷新徽标；失败时 ok=False + msg，前端回滚复选框。
    """
    form = await request.form()
    scope = (form.get("scope") or "").strip()
    key = (form.get("key") or "").strip()
    module = (form.get("module") or "").strip()
    on = (form.get("on") or "").strip() in ("1", "on", "true")

    if module not in MODULE_CODES:
        return JSONResponse({"ok": False, "msg": "未知模块"}, status_code=400)

    if scope == "dept":
        dept = db.query(Department).filter(Department.name == key).first()
        if not dept:
            return JSONResponse({"ok": False, "msg": "科室不存在"}, status_code=404)
        want = perm_service.dept_granted(db, key)
        want = (want | {module}) if on else (want - {module})
        perm_service.set_dept_modules(db, key, want)
        # departments.can_issue 是旧字段，科室面板还在用，这里同步一份保持两边一致
        dept.can_issue = "issued" in want
        db.commit()
        oplog.log(
            db,
            entity="module",
            action="perms",
            summary=f"科室「{key}」{'开通' if on else '收回'} {MODULE_LABELS[module]}",
            operator=(request.state.user or {}).get("username", ""),
        )
        db.commit()
        return JSONResponse({"ok": True, "scope": "dept", "key": key,
                             "granted": sorted(want), "on": on})

    if scope == "staff":
        try:
            sid = int(key)
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "msg": "人员不存在"}, status_code=404)
        s = db.get(Staff, sid)
        if not s:
            return JSONResponse({"ok": False, "msg": "人员不存在"}, status_code=404)
        if s.role in ("supervisor", "admin"):
            return JSONResponse(
                {"ok": False, "msg": "督办/管理员按科室授权，不能单独设置"}, status_code=400
            )
        want = perm_service.staff_granted(db, sid)
        want = (want | {module}) if on else (want - {module})
        perm_service.set_staff_modules(db, sid, want)
        db.commit()
        oplog.log(
            db,
            entity="module",
            action="perms",
            summary=f"人员「{s.name}」{'开通' if on else '收回'} {MODULE_LABELS[module]}",
            operator=(request.state.user or {}).get("username", ""),
        )
        db.commit()
        return JSONResponse({"ok": True, "scope": "staff", "key": key,
                             "granted": sorted(want), "on": on})

    return JSONResponse({"ok": False, "msg": "未知授权对象"}, status_code=400)


# ================================================================ 用户与权限（管理员专属）

@router.get("/users", dependencies=[Depends(require_admin)])
def users_list(request: Request, db: Session = Depends(get_db), ok: str = "", err: str = ""):
    rows = db.query(User).order_by(User.role, User.id).all()
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "nav": "users",
            "rows": rows,
            "roles": USER_ROLE_CHOICES,
            "perms": PERM_CODES,
            "perm_labels": PERM_LABELS,
            # 新建账号时选「关联人员」：只列启用中的人；已被占用的置灰标注
            "staff_opts": adm.staff_options(db),
            "unlinked": sum(1 for u in rows if not u.staff_id),
            "ok": ok,
            "err": err,
        },
    )


@router.post("/users/create", dependencies=[Depends(require_admin)])
def users_create(
    request: Request,
    username: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    role: str = Form("user"),
    staff_id: str = Form(""),
    db: Session = Depends(get_db),
):
    from app.auth import hash_password

    username = (username or "").strip()
    display_name = (display_name or "").strip()
    if not username or not password:
        return _back("/admin/users", err="用户名和密码都不能为空。")
    if role not in ("admin", "privileged", "user"):
        role = "user"
    if db.query(User).filter_by(username=username).first():
        return _back("/admin/users", err=f"用户名「{username}」已存在。")
    u = User(
        username=username,
        display_name=display_name or username,
        password_hash=hash_password(password),
        role=role,
        active=True,
    )
    db.add(u)
    db.flush()  # 先拿到 id，绑定校验里要排除自己
    link_tip = ""
    if (staff_id or "").strip():
        try:
            link_tip = " " + adm.set_user_staff(db, u, staff_id)
        except adm.AdminError as e:
            db.rollback()
            return _back("/admin/users", err=f"创建已取消：{e}")
    # 没填显示名时，用关联人员的姓名当显示名（比一串拼音用户名友好）
    if not display_name and u.staff:
        u.display_name = u.staff.name
    from app.models import USER_ROLE_LABELS

    oplog.log(
        db,
        entity="user",
        entity_id=u.id,
        entity_label=u.username,
        action="create",
        summary=f"新建账号「{u.username}」（{USER_ROLE_LABELS.get(role, role)}）",
        detail=f"关联人员：{_staff_label(db, u.staff_id)}",
        operator=_op_user(request, db),
    )
    db.commit()

    return _back(
        "/admin/users",
        ok=f"已创建用户「{username}」（{USER_ROLE_LABELS.get(role, role)}）。{link_tip}".strip(),
    )


@router.get("/users/{uid}", dependencies=[Depends(require_admin)])
def users_edit(
    uid: int, request: Request, db: Session = Depends(get_db), ok: str = "", err: str = ""
):
    u = db.get(User, uid)
    if not u:
        return _back("/admin/users", err="用户不存在。")
    owned = {p.perm for p in u.perms}
    return templates.TemplateResponse(
        request,
        "admin/users_edit.html",
        {
            "nav": "users",
            "u": u,
            "roles": USER_ROLE_CHOICES,
            "perms": PERM_CODES,
            "perm_labels": PERM_LABELS,
            "owned": owned,
            # 改号时连停用的人员也列出来（已绑定的停用人员必须仍能显示/保留）
            "staff_opts": adm.staff_options(db, include_inactive=True),
            "ok": ok,
            "err": err,
        },
    )


@router.post("/users/{uid}/update", dependencies=[Depends(require_admin)])
def users_update(
    uid: int,
    request: Request,
    display_name: str = Form(""),
    role: str = Form("user"),
    password: str = Form(""),
    staff_id: str = Form(""),
    db: Session = Depends(get_db),
):
    from app.auth import hash_password
    from app.models import USER_ROLE_LABELS

    u = db.get(User, uid)
    if not u:
        return _back("/admin/users", err="用户不存在。")
    # 改之前先记旧值：审计要的是"显示名：张三 → 李四 / 角色：普通 → 特权"
    before = {
        "display_name": u.display_name,
        "role": u.role,
        "staff": _staff_label(db, u.staff_id),
    }
    if role not in ("admin", "privileged", "user"):
        role = u.role
    cur = get_current_user(request, db)
    # 不允许把唯一的管理员改没（自己改自己角色时至少保留一个管理员）
    if u.role == "admin" and role != "admin" and cur and u.id == cur.id:
        admins = db.query(User).filter_by(role="admin", active=True).count()
        if admins <= 1:
            return _back(f"/admin/users/{uid}", err="至少保留一个管理员，不能把自己改成非管理员。")
    u.display_name = (display_name or "").strip() or u.display_name
    u.role = role
    if password:
        u.password_hash = hash_password(password)
    link_tip = ""
    try:
        link_tip = " " + adm.set_user_staff(db, u, staff_id)
    except adm.AdminError as e:
        db.rollback()
        return _back(f"/admin/users/{uid}", err=f"基本信息已丢弃，未保存：{e}")

    after = {
        "display_name": u.display_name,
        "role": u.role,
        "staff": _staff_label(db, u.staff_id),
    }
    changed_fields = oplog.diff_fields(
        before, after, {"display_name": "显示名", "role": "角色", "staff": "关联人员"}
    )
    bits = [changed_fields] if changed_fields else []
    if password:
        bits.append("重置了登录密码")
    detail = "；".join(bits)
    if detail:
        oplog.log(
            db,
            entity="user",
            entity_id=u.id,
            entity_label=u.username,
            action="reset" if password and not changed_fields else "update",
            summary=f"修改账号「{u.username}」",
            detail=detail,
            operator=_op_user(request, db),
        )
    db.commit()
    return _back(f"/admin/users/{uid}", ok=f"已保存。{link_tip}".strip())


@router.post("/users/{uid}/perms", dependencies=[Depends(require_admin)])
def users_perms(
    uid: int,
    request: Request,
    perms: list[str] = Form([]),
    db: Session = Depends(get_db),
):
    u = db.get(User, uid)
    if not u:
        return _back("/admin/users", err="用户不存在。")
    old_perms = sorted(p.perm for p in u.perms)
    db.query(UserPerm).filter_by(user_id=u.id).delete()
    if u.role == "privileged":
        valid = [p for p in perms if p in PERM_CODES]
        for p in valid:
            db.add(UserPerm(user_id=u.id, perm=p))

        def _labels(codes):
            return "、".join(PERM_LABELS.get(c, c) for c in codes) or "（无）"

        oplog.log(
            db,
            entity="user",
            entity_id=u.id,
            entity_label=u.username,
            action="perms",
            summary=f"更新授权（{len(valid)} 个模块）",
            detail=f"后台模块：{_labels(old_perms)} → {_labels(sorted(valid))}",
            operator=_op_user(request, db),
        )
        db.commit()
        return _back(f"/admin/users/{uid}", ok=f"已更新授权（{len(valid)} 个模块）。")
    db.commit()
    return _back(f"/admin/users/{uid}", ok="该用户不是特权用户，授权已清空。")


@router.post("/users/{uid}/toggle", dependencies=[Depends(require_admin)])
def users_toggle(uid: int, request: Request, db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if not u:
        return _back("/admin/users", err="用户不存在。")
    cur = get_current_user(request, db)
    if cur and u.id == cur.id:
        return _back("/admin/users", err="不能停用/启用自己。")
    u.active = not u.active
    oplog.log(
        db,
        entity="user",
        entity_id=u.id,
        entity_label=u.username,
        action="toggle",
        summary=f"{'启用' if u.active else '停用'}账号「{u.username}」",
        operator=_op_user(request, db),
    )
    db.commit()
    return _back(
        "/admin/users",
        ok=f"用户「{u.username}」已{'启用' if u.active else '停用'}。",
    )


@router.post("/users/{uid}/delete", dependencies=[Depends(require_admin)])
def users_delete(uid: int, request: Request, db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if not u:
        return _back("/admin/users", err="用户不存在。")
    cur = get_current_user(request, db)
    if cur and u.id == cur.id:
        return _back("/admin/users", err="不能删除自己。")
    if u.role == "admin":
        admins = db.query(User).filter_by(role="admin", active=True).count()
        if admins <= 1:
            return _back("/admin/users", err="至少保留一个管理员，不能删除最后的管理员。")
    name = u.username
    oplog.log(
        db,
        entity="user",
        entity_id=u.id,
        entity_label=name,
        action="delete",
        summary=f"删除账号「{name}」（{USER_ROLE_LABELS.get(u.role, u.role)}）",
        detail=f"关联人员：{_staff_label(db, u.staff_id)}",
        operator=_op_user(request, db),
    )
    db.query(UserPerm).filter_by(user_id=u.id).delete()
    db.delete(u)
    db.commit()
    return _back("/admin/users", ok=f"已删除用户「{name}」。")


# ================================================================ 操作日志（审计）


@router.get("/oplogs", dependencies=[Depends(require_perm("system"))])
def oplogs(
    request: Request,
    db: Session = Depends(get_db),
    entity: str = "",
    operator: str = "",
    limit: int = 300,
):
    """最近的操作日志。只读：审计记录的价值就在于改不掉，这里不提供任何修改入口。"""
    limit = max(20, min(int(limit or 300), 1000))
    q = db.query(OpLog)
    if entity:
        q = q.filter(OpLog.entity == entity)
    if (operator or "").strip():
        q = q.filter(OpLog.operator == operator.strip())
    rows = q.order_by(OpLog.id.desc()).limit(limit).all()
    ops = [r[0] for r in db.query(OpLog.operator).distinct().order_by(OpLog.operator) if r[0]]
    return templates.TemplateResponse(
        request,
        "admin/oplogs.html",
        {
            "nav": "oplogs",
            "rows": rows,
            "ops": ops,
            "entity": entity,
            "operator": operator,
            "limit": limit,
            "entity_labels": OP_ENTITY_LABELS,
            "action_labels": OP_ACTION_LABELS,
        },
    )
