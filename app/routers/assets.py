"""资产台账路由 v3（2026-12-04，按「物序」原型重做）。

四个视图：资产总览 / 出入库 / 维修 / 报废。
总览含 KPI、资产清单（前端筛选）、待处理右栏、近 7 日流转图；点行开右侧抽屉。
登记动作走统一弹窗表单，提交后回原页并提示。

权限（2026-12-05 大杨定口径）：全院一个「资产仓库科室」（后台配置）。
· 仓库科室成员：入库、出库、送修、维修完成/验收、报废处置；
· 仓库科室督办：额外负责审核（确认出库、驳回、报废审批）；
· 其它科室（含督办）：只能对本院/本科室资产提「申领 / 报修 / 报废申请」，只读本科室资产；
· 管理员 / 特权始终全放行。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.auth import get_current_user, require_module
from app.config import MAX_FILES_PER_BATCH, MAX_UPLOAD_MB
from app.database import get_db
from app.models import (
    ASSET_STATUS_LABELS,
    ASSET_STATUS_ORDER,
    Asset,
    AssetFile,
    AssetLog,
    AssetMove,
    AssetMoveItem,
    AssetRepair,
    AssetScrap,
)
from app.services import archive, oplog
from app.services import asset_service as svc
from app.templating import templates

router = APIRouter(prefix="/assets", tags=["assets"],
                   dependencies=[Depends(require_module("assets"))])


# ---------------------------------------------------------------- 工具


def _as_date(v: str):
    return svc._as_date(v)


def _back(url: str, **kw) -> RedirectResponse:
    bits = []
    for k, v in kw.items():
        if v not in (None, ""):
            bits.append(f"{k}=" + quote(str(v)))
    return RedirectResponse(url + ("?" + "&".join(bits) if bits else ""), status_code=303)


def _next(request: Request, fallback: str = "/assets") -> str:
    """回跳地址只允许站内资产路径。"""
    nxt = (request.query_params.get("next") or request.headers.get("referer") or "").strip()
    if nxt.startswith(("http://", "https://")):
        idx = nxt.find("/assets")
        nxt = nxt[idx:] if idx >= 0 else fallback
    if not nxt.startswith("/assets"):
        return fallback
    return nxt


def _who(user) -> str:
    return svc.user_name(user)


def _deny(request: Request, db: Session, asset: Asset | None = None) -> RedirectResponse | None:
    """登记类动作的闸门：管理员或仓库科室成员。

    2026-12-05 大杨定口径：出入库、送修、报废处置只归「资产仓库科室」；
    其它科室只能申领/报修/报废申请（另走 _deny_apply 判断）。
    """
    if not svc.can_operate(request.state.user):
        return _back("/assets", err="只有资产仓库科室（或管理员）能做登记操作，其它科室请用「申领 / 报修 / 报废申请」。")
    return None


def _deny_apply(request: Request) -> RedirectResponse | None:
    """申请类动作的闸门：绑定了人员与科室的账号（含其它科室督办）。"""
    if not svc.can_apply(request.state.user):
        return _back("/assets", err="提申请需要账号先关联人员与科室，请联系管理员在「人员与科室」里绑定。")
    return None


def _can_apply_asset(request: Request, asset: Asset) -> bool:
    """其它科室能否对该资产提申请：必须是本科室在用的资产。"""
    if svc.can_operate(request.state.user):
        return True
    dept = svc.user_dept(request.state.user)
    return bool(dept and (asset.dept or "").strip() == dept)


def _get_visible(db: Session, request: Request, aid: int) -> Asset | None:
    row = db.get(Asset, aid)
    if not row or not svc.can_view(row, request.state.user):
        return None
    return row


def _dict_categories(db: Session) -> list[dict]:
    from app.models import DictItem

    rows = (
        db.query(DictItem)
        .filter(DictItem.kind == "asset_category", DictItem.active.is_(True))
        .order_by(DictItem.sort, DictItem.id)
        .all()
    )
    return [{"code": r.code, "label": r.label or r.code} for r in rows]


def _shell(db: Session, request: Request, *, view: str, title: str, lede: str) -> dict:
    """四个视图共用的外壳上下文。"""
    user = request.state.user or {}
    badges = svc.badge_counts(db, user)
    all_assets = svc.visible_query(db, user).order_by(Asset.code).all()
    can_operate = svc.can_operate(user)
    store_dept = svc.store_dept_of(user)
    # 已有待确认申领单的资产不再出现在下拉里（2026-12-05）：避免同一台被两个人同时选中
    pending_ids = {
        r[0] for r in db.query(AssetMoveItem.asset_id)
        .join(AssetMove, AssetMove.id == AssetMoveItem.move_id)
        .filter(AssetMove.status == "pending").all()
    }
    # 出入库弹窗的资产下拉（2026-12-05 大杨定口径）：
    #   仓库科室 → 本院可流转资产全量；
    #   其它科室 → 只能申领「仓库科室名下的闲置资产」，别的科室在用的、待入库的一律不列。
    if can_operate:
        flow_assets = [a for a in all_assets
                       if a.status in ("pending_in", "in_stock", "in_use", "borrowed", "repairing")
                       and a.id not in pending_ids]
    elif store_dept:
        flow_assets = [
            a for a in (
                db.query(Asset)
                .filter(Asset.status == "in_stock", Asset.dept == store_dept)
                .order_by(Asset.code)
                .all()
            )
            if a.id not in pending_ids
        ]
    else:
        flow_assets = []
    return {
        "view": view,
        "page_title": title,
        "page_lede": lede,
        "year": date.today().year,
        "today": date.today(),
        "me": svc.user_name(user),
        "price_value": svc.price_value,
        "can_manage": svc.can_manage(db, user),
        "can_operate": can_operate,
        "can_approve": svc.can_approve(user),
        "can_print_voucher": svc.can_print_voucher(user),
        "can_apply": svc.can_apply(user),
        "can_approve_scrap": svc.can_approve_scrap(user),
        "is_manager": svc.is_manager(user),
        "is_store": svc.is_store(user),
        "store_dept": store_dept,
        "staffs": svc.active_staffs(db),
        "depts": [d.name for d in svc.active_depts(db)],
        "categories": _dict_categories(db),
        "repair_badge": badges["repair"],
        "scrap_badge": badges["scrap"],
        "flow_badge": badges["flow"],
        "in_kinds": svc.IN_KINDS,
        "out_kinds": svc.OUT_KINDS,
        "movable_assets": flow_assets,
        "fixable_assets": [a for a in all_assets if a.status in ("in_stock", "in_use", "borrowed")],
        "scrappable_assets": [a for a in all_assets
                              if a.status in ("in_stock", "in_use", "borrowed", "repairing")],
        "err": request.query_params.get("err", ""),
        "ok": request.query_params.get("ok", ""),
    }


# ---------------------------------------------------------------- 资产总览


@router.get("")
def overview(request: Request, db: Session = Depends(get_db), f: str = "", open: str = ""):
    user = request.state.user or {}
    data = svc.overview(db, user)
    assets = sorted(data["assets"], key=lambda a: a.code, reverse=True)
    ctx = _shell(db, request, view="overview",
                 title="资产总览", lede="")
    pending = svc.pending_items(db, user)
    chart = svc.flow_chart(db, user, 7)
    ctx.update({
        "assets": assets,
        "stats": data,
        "statuses": [(k, ASSET_STATUS_LABELS[k], data["counts"].get(k, 0)) for k in ASSET_STATUS_ORDER],
        "chart": chart,
        "chart_in": sum(p["in"] for p in chart),
        "chart_out": sum(p["out"] for p in chart),
        "pending": pending,
        "stale_ids": {a.id for a in svc.stale_custodians(db) if svc.can_view(a, user)},
        "focus": f,
        "open_id": int(open) if str(open).isdigit() else 0,
        "categories_used": len({a.category for a in assets if a.category}),
    })
    ctx["page_lede"] = (
        f"{data['total']} 项资产在册 · {sum(p['n'] for p in pending)} 项待处理"
        f" · 今日 {data['today_flows']} 笔流转"
    )
    return templates.TemplateResponse(request, "assets/overview.html", ctx)


# ---------------------------------------------------------------- 出入库


@router.get("/flows")
def flows(request: Request, db: Session = Depends(get_db), f: str = ""):
    user = request.state.user or {}
    ctx = _shell(db, request, view="flows",
                 title="出入库流水", lede="记录每一次资产流转，从入库登记到领用出库，全程可追溯。")
    ctx.update({
        "rows": svc.flow_rows(db, user),
        "metrics": svc.flow_metrics(db, user),
        "focus": f,
    })
    return templates.TemplateResponse(request, "assets/flows.html", ctx)


@router.post("/flows/new")
def flow_new(
    request: Request,
    kind: str = Form("purchase"), asset_id: int = Form(0), qty: int = Form(1),
    party: str = Form(""), location: str = Form(""), handler: str = Form(""),
    remark: str = Form(""), move_date: str = Form(""), expected_return: str = Form(""),
    to_dept: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    """仓库登记出入库；其它科室走同一个入口提交「申领」（领用/借用，落待确认）。"""
    me = request.state.user or {}

    # ---- 其它科室：只能申领，且只能领闲置资产；领用人/领用科室强制成本人 ----
    if not svc.can_operate(me):
        denied = _deny_apply(request)
        if denied:
            return denied
        if kind not in ("issue", "borrow"):
            return _back("/assets/flows", err="其它科室只能申领（领用 / 借用），入库由仓库科室登记。")
        asset = db.get(Asset, asset_id)
        if not asset:
            return _back("/assets/flows", err="资产不存在。")
        if asset.status != "in_stock":
            return _back("/assets/flows", err=f"资产 {asset.code} 当前为「{ASSET_STATUS_LABELS.get(asset.status, asset.status)}」，"
                                             "只能申领「闲置」状态的资产。")
        store = svc.store_dept_of(me)
        if not store:
            return _back("/assets/flows", err="管理员还没设置资产仓库科室，暂时无法申领，请联系管理员。")
        if (asset.dept or "").strip() != store:
            return _back("/assets/flows", err=f"资产 {asset.code} 归属「{asset.dept or '未指定科室'}」，"
                                             f"只能申领仓库科室（{store}）名下的闲置资产。")
        dept = svc.user_dept(me)
        who = _who(user)
        try:
            move = svc.create_flow(
                db, kind, asset_id=asset.id, qty=qty, party=who, location="",
                handler=who, remark=remark,
                move_date=_as_date(move_date) or date.today(),
                expected_return=_as_date(expected_return), to_dept=dept,
            )
        except svc.AssetError as exc:
            db.rollback()
            return _back("/assets/flows", err=str(exc))
        db.commit()
        return _back("/assets/flows",
                     ok=f"申领已提交（{move.code}），等{svc.store_dept_of(me) or '仓库科室'}确认后出库。")

    denied = _deny(request, db)
    if denied:
        return denied
    asset = db.get(Asset, asset_id)
    if not asset or not svc.can_view(asset, request.state.user):
        return _back("/assets/flows", err="资产不存在或无权操作。")
    try:
        svc.create_flow(
            db, kind, asset_id=asset.id, qty=qty, party=party, location=location,
            handler=handler or _who(user), remark=remark,
            move_date=_as_date(move_date) or date.today(),
            expected_return=_as_date(expected_return), to_dept=to_dept,
        )
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/flows", err=str(exc))
    db.commit()
    return _back("/assets/flows", ok="已登记，出库需确认后才变更资产状态。")


@router.post("/flows/{mid:int}/confirm")
def flow_confirm(request: Request, mid: int, db: Session = Depends(get_db), user=Depends(get_current_user)):
    move = db.get(AssetMove, mid)
    if not move:
        return _back(_next(request), err="单据不存在。")
    if not svc.can_approve_move(db, request.state.user, move):
        return _back(_next(request), err="您没有确认该单据的权限。")
    try:
        svc.confirm_flow(db, move, _who(user))
    except svc.AssetError as exc:
        db.rollback()
        return _back(_next(request), err=str(exc))
    db.commit()
    return _back(_next(request), ok=f"{move.code} 已确认，资产状态已更新。")


@router.post("/flows/{mid:int}/reject")
def flow_reject(
    request: Request, mid: int, reason: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    move = db.get(AssetMove, mid)
    if not move:
        return _back(_next(request), err="单据不存在。")
    if not svc.can_approve_move(db, request.state.user, move):
        return _back(_next(request), err="您没有驳回该单据的权限。")
    try:
        svc.reject_flow(db, move, _who(user), reason)
    except svc.AssetError as exc:
        db.rollback()
        return _back(_next(request), err=str(exc))
    db.commit()
    return _back(_next(request), ok=f"{move.code} 已驳回。")


@router.post("/flows/{mid:int}/reverse")
def flow_reverse(
    request: Request, mid: int, reason: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    denied = _deny(request, db)
    if denied:
        return denied
    move = db.get(AssetMove, mid)
    if not move:
        return _back(_next(request), err="单据不存在。")
    try:
        rev = svc.reverse_flow(db, move, _who(user), reason)
    except svc.AssetError as exc:
        db.rollback()
        return _back(_next(request), err=str(exc))
    db.commit()
    return _back(_next(request), ok=f"已冲销，生成反向单 {rev.code}。")


# ---------------------------------------------------------------- 维修


@router.get("/repairs")
def repairs(request: Request, db: Session = Depends(get_db), f: str = ""):
    user = request.state.user or {}
    ctx = _shell(db, request, view="repairs",
                 title="维修记录", lede="跟踪送修、维修与验收进度，避免设备长期滞留。")
    ctx.update({
        "rows": svc.repair_rows(db, user),
        "metrics": svc.repair_metrics(db, user),
        "focus": f,
    })
    return templates.TemplateResponse(request, "assets/repairs.html", ctx)


@router.post("/repairs/new")
def repair_new(
    request: Request, asset_id: int = Form(0), fault: str = Form(""), vendor: str = Form(""),
    cost: str = Form("0"), report_date: str = Form(""), note: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    """仓库登记报修；其它科室只能对本科室资产报修（提交后直接进维修中）。"""
    me = request.state.user or {}
    asset = db.get(Asset, asset_id)
    if not asset:
        return _back("/assets/repairs", err="资产不存在。")
    if not svc.can_operate(me):
        if not svc.can_apply(me):
            return _back("/assets/repairs", err="提报修需要账号先关联人员与科室。")
        if not _can_apply_asset(request, asset):
            return _back("/assets/repairs", err="只能对本院（本科室）资产报修。")
    try:
        repair = svc.create_repair(
            db, asset, fault=fault, vendor=vendor, cost=cost,
            report_date=_as_date(report_date) or date.today(),
            note=note, operator=_who(user),
        )
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/repairs", err=str(exc))
    db.commit()
    return _back("/assets/repairs", ok=f"已提交报修（工单 WX-{repair.id:03d}），资产转「维修中」。")


@router.post("/repairs/{rid:int}/finish")
def repair_finish(
    request: Request, rid: int, result: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    denied = _deny(request, db)
    if denied:
        return denied
    row = db.get(AssetRepair, rid)
    if not row:
        return _back("/assets/repairs", err="维修单不存在。")
    try:
        svc.finish_repair(db, row, result, _who(user))
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/repairs", err=str(exc))
    db.commit()
    return _back("/assets/repairs", ok="已登记维修完成，等待验收。")


@router.post("/repairs/{rid:int}/accept")
def repair_accept(
    request: Request, rid: int, location: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    denied = _deny(request, db)
    if denied:
        return denied
    row = db.get(AssetRepair, rid)
    if not row:
        return _back("/assets/repairs", err="维修单不存在。")
    try:
        svc.accept_repair(db, row, _who(user), location)
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/repairs", err=str(exc))
    db.commit()
    return _back("/assets/repairs", ok="验收通过，资产已返回闲置。")


@router.post("/repairs/{rid:int}/cancel")
def repair_cancel(
    request: Request, rid: int, reason: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    denied = _deny(request, db)
    if denied:
        return denied
    row = db.get(AssetRepair, rid)
    if not row:
        return _back("/assets/repairs", err="维修单不存在。")
    try:
        svc.cancel_repair(db, row, _who(user), reason)
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/repairs", err=str(exc))
    db.commit()
    return _back("/assets/repairs", ok="维修单已取消，送修单据已冲销。")


# ---------------------------------------------------------------- 报废


@router.get("/scraps")
def scraps(request: Request, db: Session = Depends(get_db), f: str = ""):
    user = request.state.user or {}
    ctx = _shell(db, request, view="scraps",
                 title="报废申请", lede="从申请、审批到处置，每一步都有据可查。")
    ctx.update({
        "rows": svc.scrap_rows(db, user),
        "metrics": svc.scrap_metrics(db, user),
        "focus": f,
    })
    return templates.TemplateResponse(request, "assets/scraps.html", ctx)


@router.post("/scraps/new")
def scrap_new(
    request: Request, asset_id: int = Form(0), reason: str = Form(""), applicant: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    """提交报废申请：仓库或本科室都能提；审批与处置归仓库。"""
    me = request.state.user or {}
    asset = db.get(Asset, asset_id)
    if not asset:
        return _back("/assets/scraps", err="资产不存在。")
    if not svc.can_operate(me):
        if not svc.can_apply(me):
            return _back("/assets/scraps", err="提报废申请需要账号先关联人员与科室。")
        if not _can_apply_asset(request, asset):
            return _back("/assets/scraps", err="只能对本院（本科室）资产提报废申请。")
    try:
        row = svc.apply_scrap(db, asset, reason, applicant or _who(user))
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/scraps", err=str(exc))
    db.commit()
    return _back("/assets/scraps", ok=f"报废申请已提交（BF-{row.id:03d}），等待审批。")


@router.post("/scraps/{sid:int}/approve")
def scrap_approve(
    request: Request, sid: int, db: Session = Depends(get_db), user=Depends(get_current_user),
):
    if not svc.can_approve_scrap(request.state.user):
        return _back("/assets/scraps", err="只有管理员可以审批报废。")
    row = db.get(AssetScrap, sid)
    if not row:
        return _back("/assets/scraps", err="报废申请不存在。")
    try:
        svc.approve_scrap(db, row, _who(user))
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/scraps", err=str(exc))
    db.commit()
    return _back("/assets/scraps", ok="审批通过，进入待处置。")


@router.post("/scraps/{sid:int}/reject")
def scrap_reject(
    request: Request, sid: int, reason: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    if not svc.can_approve_scrap(request.state.user):
        return _back("/assets/scraps", err="只有管理员可以审批报废。")
    row = db.get(AssetScrap, sid)
    if not row:
        return _back("/assets/scraps", err="报废申请不存在。")
    try:
        svc.reject_scrap(db, row, _who(user), reason)
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/scraps", err=str(exc))
    db.commit()
    return _back("/assets/scraps", ok="已驳回，资产状态已恢复。")


@router.post("/scraps/{sid:int}/dispose")
def scrap_dispose(
    request: Request, sid: int, method: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    denied = _deny(request, db)
    if denied:
        return denied
    row = db.get(AssetScrap, sid)
    if not row:
        return _back("/assets/scraps", err="报废申请不存在。")
    try:
        move = svc.dispose_scrap(db, row, _who(user), method)
    except svc.AssetError as exc:
        db.rollback()
        return _back("/assets/scraps", err=str(exc))
    db.commit()
    return _back("/assets/scraps", ok=f"已完成处置，报废出库单 {move.code}。")


# ---------------------------------------------------------------- 单据查询与打印（手签用）


@router.get("/vouchers")
def vouchers(request: Request, db: Session = Depends(get_db), f: str = ""):
    """单据查询：申领 / 出入库 / 报修 / 报废统一列表，逐张可打印用于手写签字。

    只给资产仓库科室（管理员兜底）；其它科室不开放单据查询。
    """
    user = request.state.user or {}
    if not svc.can_print_voucher(user):
        return Response("单据查询仅限资产仓库科室。", status_code=404)
    rows = svc.voucher_rows(db, user)
    counts = {k: 0 for k in ("issue", "flow", "repair", "scrap")}
    for r in rows:
        counts[r["cat"]] = counts.get(r["cat"], 0) + 1
    ctx = _shell(db, request, view="vouchers",
                 title="单据查询", lede="申领、出入库、报修、报废单据集中查询，可逐张打印用于手写签字与归档。")
    ctx.update({"rows": rows, "focus": f, "cat_counts": counts})
    return templates.TemplateResponse(request, "assets/vouchers.html", ctx)


@router.get("/doc/{kind}/{rid:int}")
def voucher_print(request: Request, kind: str, rid: int, db: Session = Depends(get_db)):
    """单张单据打印页（A4 纵向，带手签栏）：kind = flow / repair / scrap。

    只给资产仓库科室（管理员兜底）打印用于手签归档；其它科室一律 404，
    不能借打印页绕过仓库权限。
    """
    user = request.state.user or {}
    if not svc.can_print_voucher(user):
        return Response("单据仅限资产仓库科室打印。", status_code=404)
    if kind not in ("flow", "repair", "scrap"):
        return Response("单据类型不存在。", status_code=404)
    ctx = svc.voucher_context(db, kind, rid)
    if not ctx:
        return Response("单据不存在。", status_code=404)
    a = ctx.get("asset")
    if a and not svc.can_view(a, user):
        return Response("单据不存在或无权查看。", status_code=404)
    ctx.update({
        "printed_at": datetime.now(),
        "printed_by": svc.user_name(request.state.user or {}),
        "price_value": svc.price_value,
    })
    return templates.TemplateResponse(request, "assets/voucher_print.html", ctx)


# ---------------------------------------------------------------- 抽屉详情


@router.get("/scraps/{sid:int}/drawer")
def scrap_drawer(request: Request, sid: int, db: Session = Depends(get_db)):
    """报废申请详情（抽屉片段）。审批/处置都在这层做，列表只负责点开。"""
    row = db.get(AssetScrap, sid)
    if not row:
        return Response('<div class="drawer-error">报废申请不存在。</div>', status_code=404)
    me = request.state.user or {}
    a = db.get(Asset, row.asset_id)
    if a and not svc.can_view(a, me):
        return Response('<div class="drawer-error">无权查看该报废申请。</div>', status_code=404)
    ctx = svc.scrap_detail(db, row)
    ctx.update({
        "today": date.today(),
        "can_approve_scrap": svc.can_approve_scrap(me),
        "can_operate": svc.can_operate(me),
        "can_print_voucher": svc.can_print_voucher(me),
    })
    return templates.TemplateResponse(request, "assets/scrap_drawer.html", ctx)


@router.get("/repairs/{rid:int}/drawer")
def repair_drawer(request: Request, rid: int, db: Session = Depends(get_db)):
    """维修工单详情（抽屉片段）。登记完成 / 验收 / 取消都在这里。"""
    row = db.get(AssetRepair, rid)
    if not row:
        return Response('<div class="drawer-error">维修单不存在。</div>', status_code=404)
    me = request.state.user or {}
    a = db.get(Asset, row.asset_id)
    if a and not svc.can_view(a, me):
        return Response('<div class="drawer-error">无权查看该维修单。</div>', status_code=404)
    ctx = svc.repair_detail(db, row)
    ctx.update({
        "today": date.today(),
        "can_operate": svc.can_operate(me),
        "can_manage": svc.can_manage(db, me),
        "can_print_voucher": svc.can_print_voucher(me),
    })
    return templates.TemplateResponse(request, "assets/repair_drawer.html", ctx)


@router.get("/{aid:int}/drawer")
def asset_drawer(request: Request, aid: int, db: Session = Depends(get_db)):
    row = _get_visible(db, request, aid)
    if not row:
        return Response('<div class="drawer-error">资产不存在或无权查看。</div>', status_code=404)
    ctx = svc.drawer_context(db, row)
    me = request.state.user or {}
    ctx.update({
        "today": date.today(),
        "can_manage": svc.can_manage(db, me, row),
        "can_operate": svc.can_operate(me),
        "can_approve": svc.can_approve(me),
        "can_apply": svc.can_apply(me) and (svc.can_operate(me) or _can_apply_asset(request, row)),
        "can_approve_scrap": svc.can_approve_scrap(me),
        "can_print_voucher": svc.can_print_voucher(me),
        "store_dept": svc.store_dept_of(me),
        "files": db.query(AssetFile).filter(AssetFile.asset_id == aid).order_by(AssetFile.id.desc()).all(),
        "logs": db.query(AssetLog).filter(AssetLog.asset_id == aid).order_by(AssetLog.id.desc()).limit(8).all(),
    })
    return templates.TemplateResponse(request, "assets/drawer.html", ctx)


@router.get("/{aid:int}/print")
def asset_lifecycle_print(request: Request, aid: int, db: Session = Depends(get_db)):
    """单台资产全流程档案打印（A4 纵向）：基本信息 + 流转 / 维修 / 报废 / 轨迹 / 附件。

    可见性口径与抽屉一致（_get_visible）：看不到的资产直接 404，
    不能借打印页绕过科室范围。
    """
    row = _get_visible(db, request, aid)
    if not row:
        return Response("资产不存在或无权查看。", status_code=404)
    ctx = svc.lifecycle_context(db, row)
    user = request.state.user or {}
    ctx.update({
        "today": date.today(),
        "printed_at": date.today(),
        "printed_by": svc.user_name(user),
    })
    return templates.TemplateResponse(request, "assets/lifecycle_print.html", ctx)


@router.get("/{aid:int}")
def asset_detail(request: Request, aid: int):
    """老链接兼容：跳回总览并打开抽屉。"""
    return _back(f"/assets?open={aid}")


# ---------------------------------------------------------------- 新建与编辑资产


@router.get("/new")
def asset_new(request: Request, db: Session = Depends(get_db)):
    denied = _deny(request, db)
    if denied:
        return denied
    user = request.state.user or {}
    return templates.TemplateResponse(request, "assets/form.html", {
        "row": None,
        "code_preview": svc.next_code(db),
        "categories": _dict_categories(db),
        "depts": [d.name for d in svc.active_depts(db)],
        "default_dept": svc.user_dept(user) if not svc.is_manager(user) else "",
        "err": request.query_params.get("err", ""),
        "ok": request.query_params.get("ok", ""),
    })


@router.post("/new")
def asset_create(
    request: Request,
    name: str = Form(""), code: str = Form(""), category: str = Form(""), brand: str = Form(""),
    model: str = Form(""), sn: str = Form(""), spec: str = Form(""),
    purchase_date: str = Form(""), purchase_price: str = Form(""), supplier: str = Form(""),
    warranty_until: str = Form(""), dept: str = Form(""), location: str = Form(""),
    ip: str = Form(""), mac: str = Form(""), remark: str = Form(""),
    in_stock: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    denied = _deny(request, db)
    if denied:
        return denied
    name = (name or "").strip()
    if not name:
        return _back("/assets/new", err="资产名称不能为空。")
    code = (code or "").strip() or svc.next_code(db)
    if db.query(Asset.id).filter(func.lower(Asset.code) == code.lower()).first():
        return _back("/assets/new", err=f"资产编号 {code} 已存在，请换一个。")

    ud = svc.user_dept(request.state.user)
    final_dept = ud if (not svc.is_manager(request.state.user) and not svc.is_supervisor(request.state.user)) else (dept or "").strip()
    row = Asset(
        code=code, name=name,
        category=(category or "").strip(), brand=(brand or "").strip(),
        model=(model or "").strip(), sn=(sn or "").strip(), spec=(spec or "").strip(),
        purchase_date=_as_date(purchase_date), purchase_price=(purchase_price or "").strip(),
        supplier=(supplier or "").strip(), warranty_until=_as_date(warranty_until),
        dept=final_dept, location=(location or "").strip(),
        ip=(ip or "").strip(), mac=(mac or "").strip(),
        status="pending_in", remark=(remark or "").strip(), created_by=_who(user),
    )
    db.add(row)
    db.flush()
    svc.add_log(db, row.id, "create", operator=_who(user),
                detail=f"建档「{name}」，编号 {code}（待入库）", to_dept=final_dept)

    if in_stock:
        try:
            svc.create_flow(
                db, "purchase", asset_id=row.id, party=row.supplier or "建档入库",
                location=row.location, handler=_who(user), remark=f"采购入库：{row.name}",
                move_date=row.purchase_date or date.today(),
            )
        except svc.AssetError as exc:
            db.rollback()
            return _back("/assets/new", err=f"建档未完成：{exc}")

    oplog.log(db, entity="asset", entity_id=row.id, entity_label=row.name,
              action="create", summary=f"资产建档「{row.name}」({row.code})", operator=_who(user))
    db.commit()
    if in_stock:
        return _back(f"/assets?open={row.id}", ok=f"资产「{name}」已建档并入库，状态「闲置」。")
    return _back(f"/assets?open={row.id}", ok=f"资产「{name}」已建档，状态「待入库」，可到出入库办入库。")


@router.get("/{aid:int}/edit")
def asset_edit_page(request: Request, aid: int, db: Session = Depends(get_db)):
    row = db.get(Asset, aid)
    denied = _deny(request, db, row)
    if denied:
        return denied
    return templates.TemplateResponse(request, "assets/form.html", {
        "row": row, "code_preview": row.code,
        "categories": _dict_categories(db),
        "depts": [d.name for d in svc.active_depts(db)],
        "default_dept": "", "err": request.query_params.get("err", ""),
        "ok": request.query_params.get("ok", ""),
    })


@router.post("/{aid:int}/edit")
def asset_edit(
    request: Request, aid: int,
    name: str = Form(""), code: str = Form(""), category: str = Form(""), brand: str = Form(""),
    model: str = Form(""), sn: str = Form(""), spec: str = Form(""),
    purchase_date: str = Form(""), purchase_price: str = Form(""), supplier: str = Form(""),
    warranty_until: str = Form(""), dept: str = Form(""), location: str = Form(""),
    ip: str = Form(""), mac: str = Form(""), remark: str = Form(""),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    row = db.get(Asset, aid)
    denied = _deny(request, db, row)
    if denied:
        return denied
    name = (name or "").strip()
    if not name:
        return _back(f"/assets/{aid}/edit", err="资产名称不能为空。")
    code = (code or "").strip() or row.code
    if db.query(Asset.id).filter(Asset.code == code, Asset.id != aid).first():
        return _back(f"/assets/{aid}/edit", err=f"资产编号 {code} 已被其它资产使用。")
    old_dept, old_code = row.dept, row.code
    row.name = name
    row.code = code
    row.category = (category or "").strip()
    row.brand = (brand or "").strip()
    row.model = (model or "").strip()
    row.sn = (sn or "").strip()
    row.spec = (spec or "").strip()
    row.purchase_date = _as_date(purchase_date)
    row.purchase_price = (purchase_price or "").strip()
    row.supplier = (supplier or "").strip()
    row.warranty_until = _as_date(warranty_until)
    row.dept = (dept or "").strip()
    row.location = (location or "").strip()
    row.ip = (ip or "").strip()
    row.mac = (mac or "").strip()
    row.remark = (remark or "").strip()
    svc.add_log(db, row.id, "edit", operator=_who(user),
                detail=f"修改资产信息：{old_code} → {code}；{old_dept} → {row.dept}")
    oplog.log(db, entity="asset", entity_id=row.id, entity_label=row.name,
              action="edit", summary=f"修改资产「{row.name}」({row.code})", operator=_who(user))
    db.commit()
    return _back(f"/assets?open={aid}", ok="资产信息已更新。")


@router.post("/{aid:int}/delete")
def asset_delete(
    request: Request, aid: int, db: Session = Depends(get_db), user=Depends(get_current_user),
):
    row = db.get(Asset, aid)
    denied = _deny(request, db, row)
    if denied:
        return denied
    for f in db.query(AssetFile).filter(AssetFile.asset_id == aid).all():
        f.asset_id = -1
    for t in (AssetLog, AssetRepair, AssetScrap):
        for r in db.query(t).filter(t.asset_id == aid).all():
            db.delete(r)
    label, code = row.name, row.code
    db.delete(row)
    oplog.log(db, entity="asset", entity_id=aid, entity_label=label,
              action="delete", summary=f"删除资产「{label}」({code})", operator=_who(user))
    db.commit()
    return _back("/assets", ok=f"资产「{label}」已删除（附件文件仍保留在档案目录）。")


# ---------------------------------------------------------------- 附件


@router.post("/{aid:int}/files")
async def asset_upload_file(
    request: Request, aid: int,
    files: list[UploadFile] = File(default=[]), category: str = Form("other"),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    row = db.get(Asset, aid)
    denied = _deny(request, db, row)
    if denied:
        return denied
    ok, errors, notices = 0, [], []
    pending = [f for f in (files or []) if f and (f.filename or "").strip()]
    for f in pending[:MAX_FILES_PER_BATCH]:
        try:
            rec = await svc.save_upload(db, row, f, uploader=_who(user), category=category)
            db.flush()
            dup = db.query(AssetFile).filter(
                AssetFile.asset_id == aid, AssetFile.checksum == rec.checksum, AssetFile.id != rec.id,
            ).first()
            if dup is not None:
                svc.delete_stored(rec)
                db.delete(rec)
                db.flush()
                notices.append(f"「{rec.name}」内容重复，已跳过")
            else:
                ok += 1
                svc.add_log(db, aid, "file_add", operator=_who(user), detail=f"上传附件 {rec.name}")
        except archive.ArchiveError as exc:
            errors.append(str(exc))
        except Exception as exc:
            errors.append(f"「{f.filename}」存档失败：{exc}")
    db.commit()
    params = {}
    if ok:
        params["up_ok"] = ok
    if errors:
        params["up_err"] = "；".join(errors)
    if notices:
        params["up_note"] = "；".join(notices)
    return _back(f"/assets?open={aid}", **params)


@router.post("/{aid:int}/files/{fid}/delete")
def asset_file_delete(
    request: Request, aid: int, fid: int, db: Session = Depends(get_db), user=Depends(get_current_user),
):
    row = db.get(Asset, aid)
    denied = _deny(request, db, row)
    if denied:
        return denied
    rec = db.get(AssetFile, fid)
    if not rec or rec.asset_id != aid:
        return _back(f"/assets?open={aid}", err="附件不存在。")
    name = rec.name
    svc.delete_stored(rec)
    db.delete(rec)
    svc.add_log(db, aid, "file_delete", operator=_who(user), detail=f"删除附件 {name}")
    db.commit()
    return _back(f"/assets?open={aid}", ok=f"附件「{name}」已删除。")


@router.get("/{aid:int}/files/{fid}/download")
def asset_file_download(
    request: Request, aid: int, fid: int, mode: str = "download", db: Session = Depends(get_db),
):
    row = _get_visible(db, request, aid)
    rec = db.get(AssetFile, fid)
    if not row or not rec or rec.asset_id != aid:
        return _back("/assets", err="附件不存在或无权访问。")
    p = svc.abs_path(rec)
    if not p.exists():
        return _back(f"/assets?open={aid}", err="附件文件已丢失。")
    media = archive.guess_mime(rec.name)
    if mode == "inline" and archive.ext_of(rec.name) in (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".txt"):
        return FileResponse(p, media_type=media)
    return FileResponse(p, media_type=media, filename=rec.name)


# ---------------------------------------------------------------- 导入 / 导出 / 打印 / 模板


def _filtered_assets(
    request: Request, db: Session, *, kw: str = "", category: str = "",
    dept: str = "", status: str = "", warranty: str = "",
):
    """导出与打印共用的筛选口径：可见性 → 关键字 → 分类/科室/状态 → 质保。

    资产的筛选是列表页 JS 在浏览器里做的，导出/打印另走服务端；两处口径必须一致，
    否则会出现「页面 12 条、打出来 18 条」。质保筛选与列表页同义：60 天内到期 + 已过期。
    """
    q = svc.visible_query(db, request.state.user)
    if kw:
        like = f"%{kw.strip()}%"
        q = q.filter(or_(
            Asset.code.like(like), Asset.name.like(like),
            Asset.custodian.like(like), Asset.sn.like(like),
        ))
    if category:
        q = q.filter(Asset.category == category)
    if dept:
        q = q.filter(Asset.dept == dept)
    if status in ASSET_STATUS_LABELS:
        q = q.filter(Asset.status == status)
    if warranty == "1":
        q = q.filter(
            Asset.warranty_until.isnot(None),
            Asset.warranty_until <= date.today() + timedelta(days=60),
        )
    return q.order_by(Asset.code.desc())


@router.get("/import")
def asset_import_page(request: Request, db: Session = Depends(get_db)):
    denied = _deny(request, db)
    if denied:
        return denied
    return templates.TemplateResponse(request, "assets/import.html", {
        "err": request.query_params.get("err", ""),
        "max_upload_mb": MAX_UPLOAD_MB,
    })


@router.post("/import/preview")
async def asset_import_preview(
    request: Request, file: UploadFile = File(...), db: Session = Depends(get_db),
):
    denied = _deny(request, db)
    if denied:
        return denied
    if not file or not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        return _back("/assets/import", err="请上传 .xlsx 格式的 Excel 文件。")
    data = await file.read()
    try:
        parsed = svc.parse_import(data)
    except svc.AssetError as exc:
        return _back("/assets/import", err=str(exc))
    except Exception as exc:
        return _back("/assets/import", err=f"Excel 解析失败：{exc}")
    import json

    return templates.TemplateResponse(request, "assets/import_preview.html", {
        "rows_json": json.dumps(parsed["rows"], ensure_ascii=False),
        "rows": parsed["rows"][:200],
        "errors": parsed["errors"],
        "total": len(parsed["rows"]),
    })


@router.post("/import/confirm")
async def asset_import_confirm(
    request: Request, rows_json: str = Form(""), db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    denied = _deny(request, db)
    if denied:
        return denied
    import json

    try:
        rows = json.loads(rows_json or "[]")
    except Exception:
        rows = []
    if not rows:
        return _back("/assets/import", err="没有可导入的数据。")
    try:
        res = svc.do_import(db, rows, operator=_who(user))
    except Exception as exc:
        return _back("/assets/import", err=f"导入失败：{exc}")
    msg = f"成功导入 {res['created']} 条资产（默认待入库，已自动生成采购入库单）"
    if res["skipped"]:
        msg += f"；跳过 {len(res['skipped'])} 条（编号重复）：" + "、".join(res["skipped"][:5])
        if len(res["skipped"]) > 5:
            msg += "……"
    return _back("/assets", ok=msg)


@router.get("/export.xlsx")
def asset_export(
    request: Request, db: Session = Depends(get_db),
    kw: str = "", category: str = "", dept: str = "", status: str = "", warranty: str = "",
):
    rows = _filtered_assets(
        request, db, kw=kw, category=category, dept=dept, status=status, warranty=warranty,
    ).all()
    data = svc.export_xlsx(rows)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="assets.xlsx"'},
    )


def _money(value) -> Decimal:
    """购置金额在库里是字符串；脏值按 0 计，别让一张表毁掉整份报表。"""
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(0)


@router.get("/print")
def asset_print(
    request: Request, db: Session = Depends(get_db),
    kw: str = "", category: str = "", dept: str = "", status: str = "",
    warranty: str = "", scope: str = "assets", direction: str = "",
):
    """资产报表打印：A4 横向，台账 / 出入库流水两档，筛选口径同导出。

    不新增表、不改状态；数据走 visible_query / flow_rows 的既有可见性口径，
    普通科室仍只看到本科室资产，不会因为在报表页打印就绕过权限。
    """
    user = request.state.user or {}
    if scope == "flows":
        rows = svc.flow_rows(db, user)
        if kw:
            needle = kw.strip().lower()
            rows = [r for r in rows if needle in " ".join(str(r.get(k) or "") for k in (
                "code", "asset_code", "asset_name", "party", "handler", "location"
            )).lower()]
        if direction in ("in", "out"):
            rows = [r for r in rows if r["direction"] == direction]
        assets: list[Asset] = []
        flows = rows
    else:
        scope = "assets"
        assets = _filtered_assets(
            request, db, kw=kw, category=category, dept=dept, status=status, warranty=warranty,
        ).all()
        flows = []

    by_status = [
        (key, ASSET_STATUS_LABELS[key], sum(1 for a in assets if a.status == key))
        for key in ASSET_STATUS_ORDER
    ]
    by_dept: dict[str, dict] = {}
    for a in assets:
        item = by_dept.setdefault(a.dept or "未归属", {"n": 0, "money": Decimal(0)})
        item["n"] += 1
        item["money"] += _money(a.purchase_price)
    total_money = sum((_money(a.purchase_price) for a in assets), Decimal(0))

    from app.models import Department

    depts = [d.name for d in db.query(Department).order_by(Department.name).all() if d.name]
    return templates.TemplateResponse(request, "assets/print.html", {
        "scope": scope,
        "assets": assets,
        "flows": flows,
        "filters": {
            "kw": kw, "category": category, "dept": dept, "status": status,
            "warranty": warranty, "direction": direction,
        },
        "statuses": by_status,
        "status_kinds": sum(1 for _, _, n in by_status if n),
        "by_dept": sorted(by_dept.items(), key=lambda kv: (-kv[1]["n"], kv[0])),
        "total_money": f"{total_money:,.2f}",
        "categories": _dict_categories(db),
        "depts": depts,
        "printed_at": date.today(),
        "printed_by": svc.user_name(user),
    })


@router.get("/template.xlsx")
def asset_template(request: Request, db: Session = Depends(get_db)):
    data = svc.template_xlsx()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="asset_template.xlsx"'},
    )
