"""资产台账服务层 v3（2026-12-04，按「物序」原型重做）。

业务口径：
1. 状态：待入库 → 闲置 ⇄ 在用 / 借用 / 维修中 / 待报废 → 已报废。
2. 出入库：入库单登记即生效；出库（领用 / 借用）落「待确认」，确认后才改状态。
3. 维修：报修 → 维修中；维修完成 → 待验收；验收（维修返回入库）→ 已完成。
4. 报废：提交申请 → 待审批；通过 → 待处置；处置（报废出库）→ 已处置、资产已报废。
5. 状态是快照：只由生效单据写 Asset.status，页面绝不直接改。

权限：管理员/特权全量；科室督办与普通用户**只看本科室资产与本科室单据**（2026-12-05 收紧，不再按「本人领用」跨科室放行）。
所有判定在服务端，不依赖页面隐藏入口。
"""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import UploadFile
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import ARCHIVE_DIR, ASSET_ARCHIVE_SUBDIR
from app.models import (
    ASSET_MOVE_KINDS,
    ASSET_STATUS_LABELS,
    ASSET_STATUS_ORDER,
    Asset,
    AssetFile,
    AssetLog,
    AssetMove,
    AssetMoveItem,
    AssetRepair,
    AssetScrap,
    Department,
    Staff,
)
from app.services import archive


class AssetError(Exception):
    """资产模块可预期错误，路由层捕获后回显。"""


# ---------------------------------------------------------------- 用户与权限


def _field(user, key: str, default=""):
    if user is None:
        return default
    if isinstance(user, dict):
        return user.get(key, default)
    return getattr(user, key, default)


def is_manager(user) -> bool:
    """管理员 / 特权用户：全量可见可操作（含报废审批）。"""
    return str(_field(user, "role", "") or "") in ("admin", "privileged")


def user_dept(user) -> str:
    return str(_field(user, "dept", "") or "").strip()


def user_staff(user) -> str:
    return str(_field(user, "staff_name", "") or "").strip()


def user_name(user) -> str:
    """操作人显示名：优先登录账号的 staff_name / display_name，再 username。"""
    for key in ("staff_name", "display_name", "username"):
        v = str(_field(user, key, "") or "").strip()
        if v:
            return v
    return ""


def is_supervisor(user) -> bool:
    """科室督办人（关联人员的 role=supervisor）。"""
    return str(_field(user, "staff_role", "") or "") == "supervisor"


# ---------------------------------------------------------------- 仓库 / 申请 权限（2026-12-05）
# 大杨定口径：全院一个「资产仓库科室」（后台配置，settings.asset_store_dept）。
#   · 仓库科室成员：做出入库、送修、维修完成/验收、报废处置（登记类）
#   · 仓库科室督办：额外负责审核 —— 确认出库、驳回、报废审批
#   · 其它科室（含督办）：只能对本院/本科室资产提「申领 / 报修 / 报废申请」，不能直接出库
# 管理员 / 特权始终全放行，作为兜底。
# 是否属于仓库科室在中间件算好写进 user 快照（is_store），这里只读快照，
# 所以这些函数不需要 db 参数，也不会被测试里的会话替换坑到。


def is_store(user) -> bool:
    """本人是否属于配置的资产仓库科室（管理员不算，另有 is_manager 兜底）。"""
    return bool(_field(user, "is_store", False))


def store_dept_of(user) -> str:
    return str(_field(user, "store_dept", "") or "").strip()


def can_operate(user) -> bool:
    """登记类动作：入库 / 出库 / 送修 / 维修完成与验收 / 报废处置 / 冲销。

    管理员或仓库科室成员（督办、办理人都行）。
    """
    return is_manager(user) or is_store(user)


def can_approve(user) -> bool:
    """审核类动作：确认出库、驳回出库、报废审批与驳回。管理员或仓库科室督办。"""
    return is_manager(user) or (is_store(user) and is_supervisor(user))


def can_print_voucher(user) -> bool:
    """单据打印（手签用）：只给资产仓库科室；管理员兜底。

    2026-12-24 大杨定口径：申领/出入库/报修/报废单据由仓库打印供手签归档，
    其它科室不显示「单据」导航与各处打印入口，直接访问打印页/单据列表也拒绝。
    """
    return is_manager(user) or is_store(user)


def can_apply(user) -> bool:
    """申请类动作：申领、报修、报废申请。

    只要账号绑定了人员和科室就能提；没绑人员的账号（纯后台账号）不能提。
    """
    return bool(user_dept(user)) and bool(user_staff(user))


def can_manage(db: Session, user, asset: Asset | None = None) -> bool:
    """维护资产台账（建档 / 编辑 / 删除 / 导入）：管理员或仓库科室成员。

    2026-12-05 起不再按「本科室督办」放行 —— 资产台账是仓库的账，
    其它科室只能申领/报修/报废，不能改台账。
    """
    return can_operate(user)


def can_approve_scrap(user) -> bool:
    """报废审批：管理员或仓库科室督办（原「仅管理员」）。"""
    return can_approve(user)


def can_approve_move(db: Session, user, move: AssetMove) -> bool:
    """待确认出库（申领单）：管理员或仓库科室督办。"""
    if not can_approve(user):
        return False
    return bool(move.needs_approval and move.status == "pending")


def visible_query(db: Session, user):
    """按可见性返回 Asset 查询对象（未执行）。

    管理员与**仓库科室成员**看全量（仓库要管全院资产）；
    其它用户只看本科室资产。
    2026-12-05 大杨要求收紧：不再按「本人领用」跨科室放行——领用了别科室的资产也看不到。
    """
    q = db.query(Asset)
    if is_manager(user) or is_store(user):
        return q
    dept = user_dept(user)
    if not dept:
        return q.filter(Asset.id < 0)
    return q.filter(Asset.dept == dept)


def can_view(asset: Asset, user) -> bool:
    if is_manager(user) or is_store(user):
        return True
    dept = user_dept(user)
    return bool(dept and (asset.dept or "").strip() == dept)


def dept_scope(user) -> str | None:
    """统计口径的科室范围：管理员/仓库 → None（不限）；无科室的普通用户 → ""（什么都看不到）。"""
    if is_manager(user) or is_store(user):
        return None
    return user_dept(user)


def visible_move_ids(user):
    """可见单据 id 的 select 子查询（供计数/图表用）；管理员/仓库 → None（不限）。

    除了「资产现在归本科室」，还要算上「单据目标科室是本科室」——
    否则本科室提交的申领单在确认前（资产还挂在仓库名下）自己看不到。
    """
    dept = dept_scope(user)
    if dept is None:
        return None
    if not dept:
        return select(AssetMoveItem.move_id).where(AssetMoveItem.id < 0)
    return (
        select(AssetMoveItem.move_id)
        .outerjoin(Asset, Asset.id == AssetMoveItem.asset_id)
        .where(or_(Asset.dept == dept, AssetMoveItem.to_dept == dept))
    )


def scope_asset_count(q, user, asset_col=Asset.dept):
    """把「按 Asset.dept 聚合」的计数查询按可见范围收口。q 需已 join 到 Asset。"""
    dept = dept_scope(user)
    if dept is None:
        return q
    if not dept:
        return q.filter(asset_col == "\x00")  # 无科室 → 恒不匹配
    return q.filter(asset_col == dept)


def pending_move_count(db: Session, user) -> int:
    """待确认出库单数（按可见范围）。"""
    mids = visible_move_ids(user)
    q = db.query(func.count(func.distinct(AssetMove.id))).filter(AssetMove.status == "pending")
    if mids is not None:
        q = q.join(AssetMoveItem, AssetMoveItem.move_id == AssetMove.id).filter(AssetMove.id.in_(mids))
    return int(q.scalar() or 0)


def badge_counts(db: Session, user) -> dict:
    """四个视图切换上的数字徽标，口径与列表一致（普通用户只看本科室）。"""
    repair = scope_asset_count(
        db.query(func.count(AssetRepair.id))
        .join(Asset, Asset.id == AssetRepair.asset_id)
        .filter(AssetRepair.status == "accepting"),
        user,
    ).scalar() or 0
    scrap = scope_asset_count(
        db.query(func.count(AssetScrap.id))
        .join(Asset, Asset.id == AssetScrap.asset_id)
        .filter(AssetScrap.status == "pending"),
        user,
    ).scalar() or 0
    return {"repair": int(repair), "scrap": int(scrap), "flow": pending_move_count(db, user)}


def visible_move(db: Session, move: AssetMove, user) -> bool:
    """单据可见：任一明细资产归本科室，或单据目标科室是本科室。

    后者是为申领单准备的 —— 本科室提交的申领在确认前，资产还挂在仓库名下，
    只看资产归属的话申请人反而看不到自己刚提交的单。
    """
    if is_manager(user) or is_store(user):
        return True
    dept = user_dept(user)
    if not dept:
        return False
    for it in move.items:
        asset = db.get(Asset, it.asset_id)
        if asset and (asset.dept or "").strip() == dept:
            return True
        if (it.to_dept or "").strip() == dept:
            return True
    return False


# ---------------------------------------------------------------- 编号


def next_code(db: Session, when: date | None = None) -> str:
    """资产编号 ZC-<年>-0001；同年按已有最大号 +1，跳过占用号。"""
    year = (when or date.today()).year
    prefix = f"ZC-{year}-"
    row = db.query(func.max(Asset.code)).filter(Asset.code.like(prefix + "%")).scalar()
    seq = 1
    if row:
        tail = str(row)[len(prefix):]
        if tail.isdigit():
            seq = int(tail) + 1
    while db.query(Asset.id).filter(Asset.code == f"{prefix}{seq:04d}").first():
        seq += 1
    return f"{prefix}{seq:04d}"


def next_move_code(db: Session, direction: str, when: date | None = None) -> str:
    """单据号：入库 RK-<年>-0001 / 出库 CK-<年>-0001。"""
    year = (when or date.today()).year
    tag = "RK" if direction == "in" else "CK"
    prefix = f"{tag}-{year}-"
    row = db.query(func.max(AssetMove.code)).filter(AssetMove.code.like(prefix + "%")).scalar()
    seq = 1
    if row:
        tail = str(row)[len(prefix):]
        if tail.isdigit():
            seq = int(tail) + 1
    while db.query(AssetMove.id).filter(AssetMove.code == f"{prefix}{seq:04d}").first():
        seq += 1
    return f"{prefix}{seq:04d}"


def find_by_code(db: Session, code: str) -> Asset | None:
    """按资产编号调取档案：忽略首尾空格与大小写，兼容全角空格。"""
    key = (code or "").replace("\u3000", " ").strip()
    if not key:
        return None
    return db.query(Asset).filter(func.lower(Asset.code) == key.lower()).first()


# ---------------------------------------------------------------- 流转日志


def add_log(
    db: Session,
    asset_id: int,
    action: str,
    operator: str = "",
    detail: str = "",
    from_dept: str = "",
    to_dept: str = "",
    from_user: str = "",
    to_user: str = "",
) -> AssetLog:
    """记一条资产轨迹（不 commit，由调用方统一提交）。"""
    row = AssetLog(
        asset_id=asset_id,
        action=action,
        operator=operator or "",
        detail=(detail or "")[:500],
        from_dept=from_dept or "",
        to_dept=to_dept or "",
        from_user=from_user or "",
        to_user=to_user or "",
    )
    db.add(row)
    return row


# ---------------------------------------------------------------- 单据状态推导

# 每种单据允许的前置状态；空列表表示不校验
ALLOWED_BEFORE: dict[str, tuple[str, ...]] = {
    "purchase": ("pending_in",),
    "other_in": ("pending_in",),
    "return": ("borrowed", "in_use"),
    "repair_back": ("repairing",),
    "issue": ("in_stock",),
    "borrow": ("in_stock",),
    "repair_send": ("in_stock", "in_use", "borrowed"),
    "scrap": ("pending_scrap",),
}

# 出库可选项（kind -> 说明），供出入库弹窗下拉
OUT_KINDS: tuple[tuple[str, str], ...] = (
    ("issue", "领用出库：长期配发给个人或科室，无需归还"),
    ("borrow", "借用出库：临时借用，需登记预计归还日期"),
)
IN_KINDS: tuple[tuple[str, str], ...] = (
    ("purchase", "采购入库：新设备到货，转为闲置"),
    ("other_in", "其他入库：盘盈、受赠、科室调入"),
    ("return", "归还入库：借出设备归还"),
    ("repair_back", "维修返回：设备修好回院"),
)


def _need_label(status: str) -> str:
    return ASSET_STATUS_LABELS.get(status, status)


def _apply_item(db: Session, move: AssetMove, it: AssetMoveItem, operator: str, reverse: bool = False) -> None:
    """把一条明细的效果写到资产快照。reverse=True 时回滚到 before 快照。"""
    asset = db.get(Asset, it.asset_id)
    if not asset:
        return
    if reverse:
        # 冲销单的 after_status / to_dept / to_user 就是原单生效前的快照
        asset.status = it.after_status or it.before_status
        asset.dept = it.to_dept or asset.dept
        asset.custodian = it.to_user or ""
        asset.expected_return = it.before_expected
        asset.location = it.before_location or asset.location
        asset.last_move_id = move.id
        return

    kind = move.kind
    if kind in ("purchase", "other_in", "return", "repair_back"):
        asset.status = "in_stock"
        asset.custodian = ""
        asset.expected_return = None
        if it.to_dept:
            asset.dept = it.to_dept
        if it.to_location:
            asset.location = it.to_location
    elif kind == "issue":
        asset.status = "in_use"
        asset.custodian = it.to_user or ""
        asset.expected_return = None
        if it.to_dept:
            asset.dept = it.to_dept
        if it.to_location:
            asset.location = it.to_location
    elif kind == "borrow":
        asset.status = "borrowed"
        asset.custodian = it.to_user or ""
        if it.to_dept:
            asset.dept = it.to_dept
        if it.to_location:
            asset.location = it.to_location
        asset.expected_return = move.expected_return
    elif kind == "repair_send":
        asset.status = "repairing"
        asset.expected_return = None
    elif kind == "scrap":
        asset.status = "scrapped"
        asset.custodian = ""
        asset.expected_return = None
    asset.last_move_id = move.id


def _log_move(db: Session, move: AssetMove, operator: str, prefix: str = "",
              items: list[AssetMoveItem] | None = None) -> None:
    """每张单据的每台资产写一条轨迹日志。"""
    for it in (items if items is not None else move.items):
        asset = db.get(Asset, it.asset_id)
        if not asset:
            continue
        detail = f"{prefix}{move.code} {move.kind_label}：{move.reason}"
        if it.note:
            detail += f"（{it.note}）"
        add_log(
            db, it.asset_id, "move", operator=operator, detail=detail,
            from_dept=it.before_dept, to_dept=it.to_dept or (asset.dept or ""),
            from_user=it.before_custodian, to_user=it.to_user or asset.custodian,
        )


def create_flow(
    db: Session,
    kind: str,
    *,
    asset_id: int,
    qty: int = 1,
    party: str = "",
    location: str = "",
    handler: str = "",
    remark: str = "",
    move_date: date | None = None,
    expected_return: date | None = None,
    to_dept: str = "",
) -> AssetMove:
    """登记一笔出入库。入库即生效；领用/借用落待确认。

    to_dept：领用/借用时的**领用科室**。仓库代其它科室登记时手填；
    其它科室自己提申领时由路由强制成本人科室 —— 确认后资产转到该科室名下。
    """
    meta = ASSET_MOVE_KINDS.get(kind)
    if not meta:
        raise AssetError(f"未知的单据类型：{kind}")
    kind_label, direction, needs_approval = meta
    asset = db.get(Asset, int(asset_id or 0))
    if not asset:
        raise AssetError("请选择资产。")

    allowed = ALLOWED_BEFORE.get(kind, ())
    if allowed and asset.status not in allowed:
        raise AssetError(
            f"资产 {asset.code} 当前为「{_need_label(asset.status)}」，不能做{kind_label}"
            f"（需要：{'/'.join(_need_label(s) for s in allowed)}）。"
        )
    if kind == "borrow" and not expected_return:
        raise AssetError("借用出库必须填写预计归还日期。")
    # 同一台资产同时只能有一张待确认的申领单（2026-12-05）：
    # 否则两个人各提一笔，仓库先后确认会把资产判给最后一个人，先确认的那位白等。
    if kind in ("issue", "borrow"):
        dup = (
            db.query(AssetMove)
            .join(AssetMoveItem, AssetMoveItem.move_id == AssetMove.id)
            .filter(AssetMoveItem.asset_id == asset.id, AssetMove.status == "pending")
            .first()
        )
        if dup:
            raise AssetError(
                f"资产 {asset.code} 已有待确认的申领单（{dup.code}），请等仓库确认或驳回后再申领。"
            )
    party = (party or "").strip()
    if not party:
        raise AssetError("请填写供应商或领用人。")

    move = AssetMove(
        code=next_move_code(db, direction, move_date),
        kind=kind,
        direction=direction,
        status="pending" if needs_approval else "approved",
        move_date=move_date or date.today(),
        expected_return=expected_return if kind == "borrow" else None,
        reason=(remark or "").strip()[:500] or f"{kind_label}",
        operator=handler or "",
        approve_date=None if needs_approval else (move_date or date.today()),
        approver="" if needs_approval else (handler or ""),
    )
    db.add(move)
    db.flush()

    it = AssetMoveItem(
        move_id=move.id,
        asset_id=asset.id,
        before_status=asset.status,
        after_status={
            "purchase": "in_stock", "other_in": "in_stock", "return": "in_stock",
            "repair_back": "in_stock", "issue": "in_use", "borrow": "borrowed",
            "repair_send": "repairing", "scrap": "scrapped",
        }[kind],
        before_dept=asset.dept or "",
        before_custodian=asset.custodian or "",
        before_expected=asset.expected_return,
        before_location=asset.location or "",
        to_dept=(to_dept or "").strip() if kind in ("issue", "borrow") else (asset.dept or ""),
        to_user=(party if kind in ("issue", "borrow") else ""),
        to_location=(location or "").strip()[:100],
        qty=max(1, int(qty or 1)),
        party=party[:100],
        note=(remark or "").strip()[:300],
    )
    db.add(it)
    db.flush()

    if not needs_approval:
        _apply_item(db, move, it, handler)
        _log_move(db, move, handler, f"登记{kind_label}并生效", items=[it])
    else:
        add_log(db, asset.id, "move", operator=handler,
                detail=f"提交{move.code} {kind_label}：{party}（待确认）")
    return move


def confirm_flow(db: Session, move: AssetMove, approver: str) -> None:
    """确认出库：写入生效状态与快照。"""
    if move.status != "pending":
        raise AssetError("只有待确认的单据可以确认。")
    move.status = "approved"
    move.approver = approver or ""
    move.approve_date = date.today()
    for it in move.items:
        _apply_item(db, move, it, approver)
    _log_move(db, move, approver, f"确认{move.code} ")


def reject_flow(db: Session, move: AssetMove, approver: str, reason: str) -> None:
    """驳回：不改动资产快照。理由必填。"""
    if move.status != "pending":
        raise AssetError("只有待确认的单据可以驳回。")
    reason = (reason or "").strip()
    if not reason:
        raise AssetError("驳回必须填写理由。")
    move.status = "rejected"
    move.approver = approver or ""
    move.approve_date = date.today()
    move.reject_reason = reason[:300]
    _log_move(db, move, approver, f"驳回{move.code}：{reason} ")


def reverse_flow(db: Session, move: AssetMove, operator: str, reason: str) -> AssetMove:
    """冲销一张已生效单据：生成反向单，把资产回滚到 before 快照。"""
    if move.status != "approved":
        raise AssetError("只有已完成的单据可以冲销。")
    if move.reverse_of:
        raise AssetError("冲销单本身不能再被冲销。")
    reason = (reason or "").strip() or "冲销原单"
    existing = db.query(AssetMove).filter(AssetMove.reverse_of == move.id).first()
    if existing:
        raise AssetError(f"该单据已有冲销单 {existing.code}，不能重复冲销。")

    rev = AssetMove(
        code=next_move_code(db, move.direction),
        kind=move.kind,
        direction=move.direction,
        status="approved",
        move_date=date.today(),
        expected_return=None,
        reason=f"冲销 {move.code}：{reason}"[:500],
        operator=operator or "",
        approver=operator or "",
        approve_date=date.today(),
        reverse_of=move.id,
    )
    db.add(rev)
    db.flush()
    rev_items = []
    for src in move.items:
        it = AssetMoveItem(
            move_id=rev.id,
            asset_id=src.asset_id,
            before_status=src.after_status,
            after_status=src.before_status,
            before_dept=src.to_dept or src.before_dept,
            before_custodian=src.to_user or src.before_custodian,
            before_expected=src.before_expected,
            before_location=src.to_location or src.before_location,
            to_dept=src.before_dept,
            to_user=src.before_custodian,
            to_location=src.before_location,
            qty=src.qty or 1,
            party=src.party,
            note=f"冲销原单 {move.code}",
        )
        db.add(it)
        rev_items.append(it)
    db.flush()
    for it in rev_items:
        _apply_item(db, rev, it, operator, reverse=True)
    move.status = "reversed"
    _log_move(db, rev, operator, f"冲销{move.code} ", items=rev_items)
    return rev


# ---------------------------------------------------------------- 维修


def create_repair(
    db: Session,
    asset: Asset,
    *,
    fault: str,
    vendor: str,
    cost: str = "0",
    report_date: date | None = None,
    note: str = "",
    operator: str = "",
) -> AssetRepair:
    """报修：建维修单 + 送修出库（资产转维修中）。"""
    fault = (fault or "").strip()
    vendor = (vendor or "").strip()
    if not fault:
        raise AssetError("请填写故障描述。")
    if not vendor:
        # 其它科室报修时往往不知道送哪修，先记「待定」，由仓库后续安排
        vendor = "待定"
    if asset.status not in ("in_stock", "in_use", "borrowed"):
        raise AssetError(f"资产当前为「{_need_label(asset.status)}」，不能报修。")

    row = AssetRepair(
        asset_id=asset.id,
        fault=fault[:500],
        reported_by=operator or "",
        report_date=report_date or date.today(),
        vendor=vendor[:100],
        cost=(cost or "0")[:30],
        status="repairing",
        result=(note or "").strip()[:500],
    )
    db.add(row)
    db.flush()
    move = create_flow(
        db, "repair_send",
        asset_id=asset.id, party=vendor, location=asset.location,
        handler=operator, remark=f"报修：{fault}",
        move_date=report_date or date.today(),
    )
    row.send_move_id = move.id
    add_log(db, asset.id, "repair", operator=operator, detail=f"{vendor} 报修：{fault}")
    return row


def finish_repair(db: Session, repair: AssetRepair, result: str = "", operator: str = "") -> None:
    """维修完成，等验收（资产仍在维修中）。"""
    if repair.status != "repairing":
        raise AssetError("只有维修中的工单可以登记完成。")
    repair.status = "accepting"
    if (result or "").strip():
        repair.result = result.strip()[:500]
    asset = db.get(Asset, repair.asset_id)
    if asset:
        add_log(db, asset.id, "repair", operator=operator, detail="维修完成，等待验收")


def accept_repair(db: Session, repair: AssetRepair, operator: str = "", location: str = "") -> None:
    """验收通过：维修返回入库，资产回到闲置，工单完成。"""
    if repair.status not in ("accepting", "repairing"):
        raise AssetError("只有维修中或待验收的工单可以验收。")
    asset = db.get(Asset, repair.asset_id)
    if not asset:
        raise AssetError("资产不存在。")
    move = create_flow(
        db, "repair_back",
        asset_id=asset.id, party=repair.vendor or "维修返回",
        location=location or asset.location, handler=operator,
        remark=f"维修验收：{repair.fault}"[:300],
    )
    repair.status = "done"
    repair.finished_date = date.today()
    repair.back_move_id = move.id
    add_log(db, asset.id, "repair", operator=operator, detail="维修验收通过，返回闲置")


def cancel_repair(db: Session, repair: AssetRepair, operator: str = "", reason: str = "") -> None:
    """取消维修：冲销送修单，资产回原状态。"""
    if repair.status == "done":
        raise AssetError("已完成的维修单不能取消。")
    asset = db.get(Asset, repair.asset_id)
    if repair.send_move_id:
        move = db.get(AssetMove, repair.send_move_id)
        if move and move.status == "approved":
            reverse_flow(db, move, operator, reason or "取消维修")
    repair.status = "cancelled"
    if asset:
        add_log(db, asset.id, "repair", operator=operator, detail=f"取消维修：{reason or '—'}")


# ---------------------------------------------------------------- 报废


def apply_scrap(db: Session, asset: Asset, reason: str, applicant: str = "",
                when: date | None = None) -> AssetScrap:
    """提交报废申请：资产转待报废，等审批。"""
    reason = (reason or "").strip()
    if not reason:
        raise AssetError("请填写报废原因。")
    if asset.status in ("scrapped", "pending_scrap"):
        raise AssetError(f"资产当前为「{_need_label(asset.status)}」，不能重复申请报废。")
    if asset.status == "pending_in":
        raise AssetError("待入库资产尚未验收，不能报废。")
    pending = (
        db.query(AssetScrap)
        .filter(AssetScrap.asset_id == asset.id, AssetScrap.status.in_(("pending", "approved")))
        .first()
    )
    if pending:
        raise AssetError(f"该资产已有报废申请 {pending.id} 正在流程中。")

    row = AssetScrap(
        asset_id=asset.id,
        reason=reason[:500],
        applied_by=applicant or "",
        apply_date=when or date.today(),
        status="pending",
        before_status=asset.status,
    )
    db.add(row)
    asset.status = "pending_scrap"
    add_log(db, asset.id, "scrap", operator=applicant, detail=f"提交报废申请：{reason}")
    return row


def approve_scrap(db: Session, row: AssetScrap, approver: str) -> None:
    """审批通过 → 待处置。"""
    if row.status != "pending":
        raise AssetError("只有待审批的申请可以通过。")
    row.status = "approved"
    row.approver = approver or ""
    row.approve_date = date.today()
    asset = db.get(Asset, row.asset_id)
    if asset:
        add_log(db, asset.id, "scrap", operator=approver, detail="报废申请通过，待处置")


def reject_scrap(db: Session, row: AssetScrap, approver: str, reason: str) -> None:
    """驳回 → 资产恢复申请前状态。理由必填。"""
    if row.status != "pending":
        raise AssetError("只有待审批的申请可以驳回。")
    reason = (reason or "").strip()
    if not reason:
        raise AssetError("驳回必须填写理由。")
    row.status = "rejected"
    row.approver = approver or ""
    row.approve_date = date.today()
    row.reject_reason = reason[:300]
    asset = db.get(Asset, row.asset_id)
    if asset:
        asset.status = row.before_status or "in_stock"
        add_log(db, asset.id, "scrap", operator=approver, detail=f"报废申请驳回：{reason}")


def dispose_scrap(db: Session, row: AssetScrap, operator: str, method: str = "") -> AssetMove:
    """处置：开报废出库单，资产转已报废。"""
    if row.status != "approved":
        raise AssetError("只有待处置的申请可以处置。")
    asset = db.get(Asset, row.asset_id)
    if not asset:
        raise AssetError("资产不存在。")
    move = create_flow(
        db, "scrap",
        asset_id=asset.id, party=(method or "报废处置"),
        location=asset.location, handler=operator,
        remark=f"报废处置：{row.reason}"[:300],
    )
    row.status = "disposed"
    row.disposal_method = (method or "").strip()[:100]
    row.disposal_date = date.today()
    row.move_id = move.id
    add_log(db, asset.id, "scrap", operator=operator, detail=f"完成处置：{method or '—'}")
    return move


# ---------------------------------------------------------------- 查询与统计


def status_counts(db: Session, user) -> dict:
    q = visible_query(db, user)
    rows = q.with_entities(Asset.status, func.count(Asset.id)).group_by(Asset.status).all()
    return {k: n for k, n in rows}


def overview(db: Session, user) -> dict:
    """总览指标与分布。"""
    q = visible_query(db, user)
    assets = q.all()
    counts = {k: 0 for k in ASSET_STATUS_LABELS}
    price = 0.0
    scrap_value = 0.0
    categories: set[str] = set()
    for a in assets:
        counts[a.status] = counts.get(a.status, 0) + 1
        p = price_value(a.purchase_price)
        price += p
        if a.status == "pending_scrap":
            scrap_value += p
        if a.category:
            categories.add(a.category)
    repair_accepting = scope_asset_count(
        db.query(func.count(AssetRepair.id))
        .join(Asset, Asset.id == AssetRepair.asset_id)
        .filter(AssetRepair.status == "accepting"),
        user,
    ).scalar() or 0
    mids = visible_move_ids(user)
    tq = (
        db.query(func.count(func.distinct(AssetMove.id)))
        .join(AssetMoveItem, AssetMoveItem.move_id == AssetMove.id)
        .filter(AssetMove.move_date == date.today(), AssetMove.status == "approved")
    )
    if mids is not None:
        tq = tq.filter(AssetMove.id.in_(mids))
    today_flows = tq.scalar() or 0
    return {
        "total": len(assets),
        "counts": counts,
        "price": price,
        "scrap_value": scrap_value,
        "categories": len(categories),
        "repair_accepting": int(repair_accepting),
        "today_flows": int(today_flows),
        "assets": assets,
    }


def pending_items(db: Session, user) -> list[dict]:
    """右栏「待处理」：按紧急程度排序的待办（普通用户只统计本科室）。"""
    items: list[dict] = []
    today = date.today()
    mids = visible_move_ids(user)

    overdue = [
        a for a in visible_query(db, user).all()
        if a.status == "borrowed" and a.expected_return and a.expected_return < today
    ]
    if overdue:
        items.append({
            "tone": "rust", "icon": "alert", "title": f"{len(overdue)} 台借用已逾期",
            "sub": "、".join(a.name for a in overdue[:2]) + ("…" if len(overdue) > 2 else ""),
            "href": "/assets?tab=borrowed", "n": len(overdue),
        })

    scrap_pending = scope_asset_count(
        db.query(func.count(AssetScrap.id))
        .join(Asset, Asset.id == AssetScrap.asset_id)
        .filter(AssetScrap.status == "pending"),
        user,
    ).scalar() or 0
    if scrap_pending:
        items.append({
            "tone": "rust", "icon": "trash", "title": f"{scrap_pending} 单报废待审批",
            "sub": "审批通过后进入待处置", "href": "/assets/scraps?f=pending", "n": int(scrap_pending),
        })

    accepting = scope_asset_count(
        db.query(AssetRepair)
        .join(Asset, Asset.id == AssetRepair.asset_id)
        .filter(AssetRepair.status == "accepting"),
        user,
    ).order_by(AssetRepair.id.desc()).limit(3).all()
    if accepting:
        names = []
        for r in accepting:
            a = db.get(Asset, r.asset_id)
            if a:
                names.append(a.name)
        items.append({
            "tone": "amber", "icon": "wrench", "title": f"{len(accepting)} 单维修待验收",
            "sub": "、".join(names) or "维修已完成，等待验收",
            "href": "/assets/repairs?f=accepting", "n": len(accepting),
        })

    fq = db.query(func.count(func.distinct(AssetMove.id))).filter(AssetMove.status == "pending")
    if mids is not None:
        fq = fq.join(AssetMoveItem, AssetMoveItem.move_id == AssetMove.id).filter(AssetMove.id.in_(mids))
    flow_pending = fq.scalar() or 0
    if flow_pending:
        items.append({
            "tone": "blue", "icon": "clock", "title": f"{flow_pending} 笔出库待确认",
            "sub": "确认后才变更资产状态", "href": "/assets/flows?f=pending", "n": int(flow_pending),
        })

    soon = today + timedelta(days=60)
    warranty = [
        a for a in visible_query(db, user).all()
        if a.warranty_until and today <= a.warranty_until <= soon and a.status != "scrapped"
    ]
    if warranty:
        items.append({
            "tone": "amber", "icon": "shield", "title": f"{len(warranty)} 台质保将到期",
            "sub": "60 天内到期，建议提前续保", "href": "/assets?f=warranty", "n": len(warranty),
        })

    stale_all = stale_custodians(db)
    stale = [a for a in stale_all if can_view(a, user)]
    if stale:
        items.append({
            "tone": "amber", "icon": "user", "title": f"{len(stale)} 台领用人已停用",
            "sub": "调岗或离职未归还，需核实", "href": "/assets?f=stale", "n": len(stale),
        })
    return items


def flow_chart(db: Session, user, days: int = 7) -> list[dict]:
    """近 N 日入库 / 出库笔数（普通用户只统计本科室资产）。"""
    start = date.today() - timedelta(days=days - 1)
    q = (
        db.query(AssetMove.move_date, AssetMove.direction, func.count(func.distinct(AssetMove.id)))
        .filter(AssetMove.move_date >= start, AssetMove.status == "approved")
    )
    mids = visible_move_ids(user)
    if mids is not None:
        q = q.join(AssetMoveItem, AssetMoveItem.move_id == AssetMove.id).filter(AssetMove.id.in_(mids))
    rows = q.group_by(AssetMove.move_date, AssetMove.direction).all()
    got = {(d, dr): n for d, dr, n in rows}
    out = []
    for i in range(days):
        d = start + timedelta(days=i)
        out.append({
            "date": d,
            "label": d.strftime("%m/%d"),
            "in": int(got.get((d, "in"), 0)),
            "out": int(got.get((d, "out"), 0)),
            "today": d == date.today(),
        })
    return out


def _asset_brief(db: Session, asset_id: int) -> dict:
    a = db.get(Asset, asset_id)
    if not a:
        return {"code": "—", "name": "（资产已删除）", "status": "", "status_label": "—",
                "supplier": "", "custodian": "", "location": ""}
    return {"code": a.code, "name": a.name, "status": a.status, "status_label": a.status_label,
            "supplier": a.supplier or "", "custodian": a.custodian or "", "location": a.location or ""}


def flow_rows(db: Session, user, limit: int = 300) -> list[dict]:
    """出入库流水（按日期倒序）。只列 in/out，历史「转移调拨」不进新流水页。"""
    q = (
        db.query(AssetMove)
        .filter(
            AssetMove.status.in_(("pending", "approved", "rejected", "reversed")),
            AssetMove.direction.in_(("in", "out")),
        )
        .order_by(AssetMove.move_date.desc(), AssetMove.id.desc())
        .limit(limit)
    )
    rows = []
    for m in q.all():
        if not visible_move(db, m, user):
            continue
        it = m.items[0] if m.items else None
        brief = _asset_brief(db, it.asset_id) if it else {"code": "—", "name": "—",
                                                          "supplier": "", "custodian": ""}
        party = (it.party if it else "") or ""
        if not party:
            party = brief.get("supplier") if m.direction == "in" else brief.get("custodian")
        rows.append({
            "id": m.id,
            "code": m.code,
            "direction": m.direction,
            "kind_label": m.kind_label,
            "asset_code": brief["code"],
            "asset_name": brief["name"],
            "qty": (it.qty if it else 1) or 1,
            "party": party or "—",
            "location": (it.to_location if it and it.to_location else "") or brief.get("location") or "—",
            "handler": m.operator or "—",
            "date": m.move_date,
            "created": m.created_at,
            "status": m.status,
            "status_label": m.status_label,
            "can_confirm": m.status == "pending" and can_approve_move(db, user, m),
            "reason": m.reason,
        })
    return rows


def repair_code(row: AssetRepair) -> str:
    """维修单号 WX-年-序号（列表与详情必须同口径）。"""
    year = row.report_date.year if row.report_date else date.today().year
    return f"WX-{year}-{row.id:03d}"


def scrap_code(row: AssetScrap) -> str:
    """报废单号 BF-年-序号。"""
    year = row.apply_date.year if row.apply_date else date.today().year
    return f"BF-{year}-{row.id:03d}"


def repair_rows(db: Session, user) -> list[dict]:
    """维修工单。"""
    rows = []
    for r in db.query(AssetRepair).order_by(AssetRepair.report_date.desc(), AssetRepair.id.desc()).limit(300).all():
        a = db.get(Asset, r.asset_id)
        if a and not can_view(a, user):
            continue
        rows.append({
            "id": r.id,
            "code": repair_code(r),
            "asset_code": a.code if a else "—",
            "asset_name": a.name if a else "（资产已删除）",
            "fault": r.fault,
            "vendor": r.vendor or "—",
            "sent": r.report_date,
            "status": r.status,
            "status_label": r.status_label,
            "cost": price_value(r.cost),
            "result": r.result,
        })
    return rows


def scrap_rows(db: Session, user) -> list[dict]:
    """报废申请。"""
    rows = []
    for r in db.query(AssetScrap).order_by(AssetScrap.apply_date.desc(), AssetScrap.id.desc()).limit(300).all():
        a = db.get(Asset, r.asset_id)
        if a and not can_view(a, user):
            continue
        rows.append({
            "id": r.id,
            "code": scrap_code(r),
            "asset_code": a.code if a else "—",
            "asset_name": a.name if a else "（资产已删除）",
            "reason": r.reason,
            "applicant": r.applied_by or "—",
            "date": r.apply_date,
            "value": price_value(a.purchase_price) if a else 0.0,
            "status": r.status,
            "status_label": r.status_label,
            "reject_reason": r.reject_reason,
            "disposal_method": r.disposal_method,
        })
    return rows


def repair_detail(db: Session, row: AssetRepair) -> dict:
    """维修单详情抽屉上下文（2026-12-06：处理动作从列表搬进详情）。"""
    a = db.get(Asset, row.asset_id)
    return {
        "row": row,
        "asset": a,
        "code": repair_code(row),
        "cost": price_value(row.cost),
        "value": price_value(a.purchase_price) if a else 0.0,
        "send_move": db.get(AssetMove, row.send_move_id) if row.send_move_id else None,
        "back_move": db.get(AssetMove, row.back_move_id) if row.back_move_id else None,
        "logs": (db.query(AssetLog).filter(AssetLog.asset_id == row.asset_id)
                 .order_by(AssetLog.id.desc()).limit(6).all()),
    }


def scrap_detail(db: Session, row: AssetScrap) -> dict:
    """报废申请详情抽屉上下文。"""
    a = db.get(Asset, row.asset_id)
    return {
        "row": row,
        "asset": a,
        "code": scrap_code(row),
        "value": price_value(a.purchase_price) if a else 0.0,
        "move": db.get(AssetMove, row.move_id) if row.move_id else None,
        "logs": (db.query(AssetLog).filter(AssetLog.asset_id == row.asset_id)
                 .order_by(AssetLog.id.desc()).limit(6).all()),
    }


# ---------------------------------------------------------------- 单据（可查可打印，用于手签）

# 单据标题：按出入库业务类型细分（申领 / 借用 / 入库 / 送修 / 报废处置……）
FLOW_VOUCHER_TITLES = {
    "issue": "资产申领（领用）单",
    "borrow": "资产申领（借用）单",
    "purchase": "资产采购入库单",
    "other_in": "资产其他入库单",
    "return": "资产归还入库单",
    "repair_back": "资产维修返回入库单",
    "repair_send": "资产送修出库单",
    "scrap": "资产报废处置单",
}
VOUCHER_CAT_LABELS = {"issue": "申领单", "flow": "出入库单", "repair": "报修单", "scrap": "报废单"}


def voucher_context(db: Session, kind: str, rid: int) -> dict | None:
    """单张单据打印上下文：kind = flow（申领/出入库）/ repair（报修）/ scrap（报废）。

    找不到返回 None，可见性由路由层按所属资产判定（口径同抽屉）。
    """
    if kind == "flow":
        m = db.get(AssetMove, rid)
        if not m:
            return None
        it = m.items[0] if m.items else None
        a = db.get(Asset, it.asset_id) if it else None
        return {
            "kind": "flow", "row": m, "item": it, "asset": a, "code": m.code,
            "title": FLOW_VOUCHER_TITLES.get(m.kind, f"{m.kind_label}单"),
            "cat": "issue" if m.kind in ("issue", "borrow") else "flow",
            "date": m.move_date,
            "before_status_label": ASSET_STATUS_LABELS.get(it.before_status, it.before_status) if it else "",
            "after_status_label": ASSET_STATUS_LABELS.get(it.after_status, it.after_status) if it else "",
        }
    if kind == "repair":
        row = db.get(AssetRepair, rid)
        if not row:
            return None
        a = db.get(Asset, row.asset_id)
        return {
            "kind": "repair", "row": row, "asset": a, "code": repair_code(row),
            "title": "资产维修报修单", "cat": "repair", "date": row.report_date,
            "send_move": db.get(AssetMove, row.send_move_id) if row.send_move_id else None,
            "back_move": db.get(AssetMove, row.back_move_id) if row.back_move_id else None,
        }
    if kind == "scrap":
        row = db.get(AssetScrap, rid)
        if not row:
            return None
        a = db.get(Asset, row.asset_id)
        return {
            "kind": "scrap", "row": row, "asset": a, "code": scrap_code(row),
            "title": "资产报废申请单", "cat": "scrap", "date": row.apply_date,
            "move": db.get(AssetMove, row.move_id) if row.move_id else None,
        }
    return None


def voucher_rows(db: Session, user) -> list[dict]:
    """单据总表（申领 / 出入库 / 报修 / 报废），按日期倒序；可见性口径同各自列表。"""
    rows: list[dict] = []
    q = (
        db.query(AssetMove)
        .filter(AssetMove.direction.in_(("in", "out")))
        .order_by(AssetMove.move_date.desc(), AssetMove.id.desc())
        .limit(300)
    )
    for m in q.all():
        if not visible_move(db, m, user):
            continue
        it = m.items[0] if m.items else None
        brief = _asset_brief(db, it.asset_id) if it else {"code": "—", "name": "—"}
        cat = "issue" if m.kind in ("issue", "borrow") else "flow"
        summary_bits = [m.kind_label]
        if it and it.party:
            summary_bits.append(it.party)
        if it and it.to_dept:
            summary_bits.append(f"→ {it.to_dept}")
        rows.append({
            "vtype": "flow", "id": m.id, "code": m.code, "cat": cat,
            "cat_label": VOUCHER_CAT_LABELS[cat],
            "title": FLOW_VOUCHER_TITLES.get(m.kind, f"{m.kind_label}单"),
            "asset_code": brief["code"], "asset_name": brief["name"],
            "summary": " · ".join(summary_bits),
            "who": m.operator or "", "date": m.move_date,
            "status": m.status, "status_label": m.status_label,
        })
    for r in db.query(AssetRepair).order_by(AssetRepair.report_date.desc(), AssetRepair.id.desc()).limit(300).all():
        a = db.get(Asset, r.asset_id)
        if a and not can_view(a, user):
            continue
        rows.append({
            "vtype": "repair", "id": r.id, "code": repair_code(r), "cat": "repair",
            "cat_label": VOUCHER_CAT_LABELS["repair"], "title": "资产维修报修单",
            "asset_code": a.code if a else "—", "asset_name": a.name if a else "（资产已删除）",
            "summary": " · ".join(x for x in (r.fault, r.vendor) if x),
            "who": r.reported_by or "", "date": r.report_date,
            "status": r.status, "status_label": r.status_label,
        })
    for s in db.query(AssetScrap).order_by(AssetScrap.apply_date.desc(), AssetScrap.id.desc()).limit(300).all():
        a = db.get(Asset, s.asset_id)
        if a and not can_view(a, user):
            continue
        rows.append({
            "vtype": "scrap", "id": s.id, "code": scrap_code(s), "cat": "scrap",
            "cat_label": VOUCHER_CAT_LABELS["scrap"], "title": "资产报废申请单",
            "asset_code": a.code if a else "—", "asset_name": a.name if a else "（资产已删除）",
            "summary": s.reason, "who": s.applied_by or "", "date": s.apply_date,
            "status": s.status, "status_label": s.status_label,
        })
    rows.sort(key=lambda x: (x["date"] or date.min, x["id"]), reverse=True)
    return rows


def repair_metrics(db: Session, user) -> dict:
    rows = repair_rows(db, user)
    repairing = sum(1 for r in rows if r["status"] == "repairing")
    accepting = sum(1 for r in rows if r["status"] == "accepting")
    since = date.today() - timedelta(days=30)
    done = [r for r in rows if r["status"] == "done"]
    cost = sum(r["cost"] for r in rows if r["status"] != "cancelled")
    return {"repairing": repairing, "accepting": accepting, "done": len(done),
            "cost": cost, "since": since}


def scrap_metrics(db: Session, user) -> dict:
    rows = scrap_rows(db, user)
    return {
        "pending": sum(1 for r in rows if r["status"] == "pending"),
        "todo": sum(1 for r in rows if r["status"] == "approved"),
        "todo_value": sum(r["value"] for r in rows if r["status"] == "approved"),
        "done": sum(1 for r in rows if r["status"] == "disposed"),
    }


def flow_metrics(db: Session, user) -> dict:
    rows = flow_rows(db, user)
    since = date.today() - timedelta(days=30)
    recent = [r for r in rows if r["date"] and r["date"] >= since and r["status"] == "approved"]
    return {
        "in30": sum(1 for r in recent if r["direction"] == "in"),
        "out30": sum(1 for r in recent if r["direction"] == "out"),
        "pending": sum(1 for r in rows if r["status"] == "pending"),
        "assets": len({r["asset_code"] for r in recent}),
    }


def drawer_context(db: Session, asset: Asset) -> dict:
    """抽屉详情：基本信息 + 最近流转 / 维修 / 报废。"""
    flows = (
        db.query(AssetMove)
        .join(AssetMoveItem, AssetMoveItem.move_id == AssetMove.id)
        .filter(AssetMoveItem.asset_id == asset.id,
                AssetMove.direction.in_(("in", "out")))
        .order_by(AssetMove.move_date.desc(), AssetMove.id.desc())
        .limit(4)
        .all()
    )
    repairs = (
        db.query(AssetRepair)
        .filter(AssetRepair.asset_id == asset.id)
        .order_by(AssetRepair.id.desc())
        .limit(3)
        .all()
    )
    scraps = (
        db.query(AssetScrap)
        .filter(AssetScrap.asset_id == asset.id)
        .order_by(AssetScrap.id.desc())
        .limit(3)
        .all()
    )
    return {"asset": asset, "flows": flows, "repairs": repairs, "scraps": scraps,
            "price": price_value(asset.purchase_price)}


def lifecycle_context(db: Session, asset: Asset) -> dict:
    """单台资产全流程档案（打印用）：全部流转 / 维修 / 报废 / 轨迹 / 附件。

    与抽屉不同：不截断条数，并按时间正序排，打印出来能从头按
    「建档 → 入库 → 领用/维修/报废」一条线读下来。
    """
    flows = []
    rows = (
        db.query(AssetMoveItem, AssetMove)
        .join(AssetMove, AssetMove.id == AssetMoveItem.move_id)
        .filter(AssetMoveItem.asset_id == asset.id)
        .order_by(AssetMove.move_date.asc(), AssetMove.id.asc())
        .all()
    )
    for it, m in rows:
        flows.append({
            "move": m,
            "item": it,
            "code": m.code,
            "direction": m.direction,
            "kind_label": m.kind_label,
            "date": m.move_date,
            "party": it.party or "",
            "to_dept": it.to_dept or "",
            "to_user": it.to_user or "",
            "to_location": it.to_location or "",
            "before_status": ASSET_STATUS_LABELS.get(it.before_status, it.before_status),
            "after_status": ASSET_STATUS_LABELS.get(it.after_status, it.after_status),
            "note": it.note or "",
            "reason": m.reason or "",
            "operator": m.operator or "",
            "approver": m.approver or "",
            "status": m.status,
            "status_label": m.status_label,
            "effective": m.status == "approved",
            "expected_return": m.expected_return,
        })
    repairs = (
        db.query(AssetRepair)
        .filter(AssetRepair.asset_id == asset.id)
        .order_by(AssetRepair.report_date.asc(), AssetRepair.id.asc())
        .all()
    )
    scraps = (
        db.query(AssetScrap)
        .filter(AssetScrap.asset_id == asset.id)
        .order_by(AssetScrap.apply_date.asc(), AssetScrap.id.asc())
        .all()
    )
    logs = (
        db.query(AssetLog)
        .filter(AssetLog.asset_id == asset.id)
        .order_by(AssetLog.created_at.asc(), AssetLog.id.asc())
        .all()
    )
    files = (
        db.query(AssetFile)
        .filter(AssetFile.asset_id == asset.id)
        .order_by(AssetFile.id.asc())
        .all()
    )
    return {
        "asset": asset,
        "flows": flows,
        "repairs": repairs,
        "scraps": scraps,
        "logs": logs,
        "files": files,
        "price": price_value(asset.purchase_price),
        "repair_cost": sum((price_value(r.cost) for r in repairs), 0.0),
        "repair_codes": {r.id: repair_code(r) for r in repairs},
        "scrap_codes": {s.id: scrap_code(s) for s in scraps},
    }


# ---------------------------------------------------------------- 提醒


def due_returns(db: Session, days: int = 7) -> list[Asset]:
    """借用到期提醒：预计归还日 <= 今天+days 的借用资产，逾期优先。"""
    cutoff = date.today() + timedelta(days=days)
    return (
        db.query(Asset)
        .filter(
            Asset.status == "borrowed",
            Asset.expected_return.isnot(None),
            Asset.expected_return <= cutoff,
        )
        .order_by(Asset.expected_return, Asset.code)
        .all()
    )


def stale_custodians(db: Session) -> list[Asset]:
    """检查：领用人已停用 / 查无此人的在用资产（调岗离职后的归还黑洞）。"""
    active_names = {s[0] for s in db.query(Staff.name).filter(Staff.active.is_(True)).all()}
    rows = db.query(Asset).filter(
        Asset.status.in_(("in_use", "borrowed", "repairing")),
        Asset.custodian != "",
    ).all()
    return [a for a in rows if a.custodian not in active_names]


# ---------------------------------------------------------------- 路径与附件


def asset_dir(asset: Asset) -> Path:
    return ARCHIVE_DIR / ASSET_ARCHIVE_SUBDIR / f"asset{asset.id}"


def abs_path(rec: AssetFile) -> Path:
    return ARCHIVE_DIR / rec.stored_path


async def save_upload(
    db: Session, asset: Asset, upload: UploadFile, uploader: str = "", category: str = "other"
) -> AssetFile:
    """把上传文件存进资产附件目录，写一条 AssetFile 记录。"""
    name = archive.safe_name(upload.filename or "未命名文件")
    final, size, checksum = await archive._write_upload(upload, asset_dir(asset), name)
    rec = AssetFile(
        asset_id=asset.id,
        name=name,
        stored_path=final.relative_to(ARCHIVE_DIR).as_posix(),
        ext=archive.ext_of(name),
        size=size,
        content_type=archive.guess_mime(name),
        checksum=checksum,
        category=category if category in ("invoice", "acceptance", "photo", "repair", "other") else "other",
        uploader=uploader or "",
    )
    db.add(rec)
    return rec


def delete_stored(rec: AssetFile) -> None:
    p = abs_path(rec)
    if p.exists():
        p.unlink(missing_ok=True)


# ---------------------------------------------------------------- Excel 导入


IMPORT_HEADERS = {
    "资产编号": "code", "编号": "code",
    "资产名称": "name", "名称": "name",
    "分类": "category", "资产分类": "category",
    "品牌": "brand", "型号": "model",
    "序列号": "sn", "SN": "sn", "sn": "sn",
    "规格": "spec", "规格配置": "spec",
    "购置日期": "purchase_date", "购买日期": "purchase_date",
    "购置金额": "purchase_price", "金额": "purchase_price",
    "供应商": "supplier",
    "质保到期": "warranty_until", "保修到期": "warranty_until",
    "归属科室": "dept", "科室": "dept",
    "存放位置": "location", "位置": "location",
    "IP": "ip", "IP地址": "ip", "MAC": "mac", "MAC地址": "mac",
    "状态": "status", "领用人": "custodian",
    "领用日期": "custodian_since", "备注": "remark",
}
STATUS_REVERSE = {v: k for k, v in ASSET_STATUS_LABELS.items()}


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _as_date(v) -> date | None:
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    v = (v or "").strip()
    if not v:
        return None
    try:
        return date.fromisoformat(v.replace("/", "-"))
    except ValueError:
        return None


def parse_import(data: bytes) -> dict:
    """解析 Excel 为待确认行，不写库。"""
    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    ws = wb.active
    it = ws.iter_rows(values_only=True)
    raw_head = next(it, None)
    if not raw_head:
        raise AssetError("Excel 是空的，没有表头行。")
    heads = [_cell(h) for h in raw_head]
    mapping = {}
    for i, h in enumerate(heads):
        key = IMPORT_HEADERS.get(h)
        if key:
            mapping[i] = key
    if "name" not in mapping.values():
        raise AssetError("没找到「资产名称」列。表头需包含：资产名称、资产编号、分类、归属科室等。")

    rows, errors = [], []
    for idx, raw in enumerate(it, start=2):
        if not raw or not any(_cell(v) for v in raw):
            continue
        rec = {}
        for i, key in mapping.items():
            rec[key] = _cell(raw[i]) if i < len(raw) else ""
        name = (rec.get("name") or "").strip()
        if not name:
            errors.append(f"第 {idx} 行没填资产名称，已跳过。")
            continue
        for dk in ("purchase_date", "warranty_until", "custodian_since"):
            if dk in rec:
                d = _as_date(rec[dk])
                rec[dk] = d.isoformat() if d else ""
        if rec.get("status") in STATUS_REVERSE:
            rec["status"] = STATUS_REVERSE[rec["status"]]
        elif rec.get("status") and rec["status"] not in ASSET_STATUS_LABELS:
            errors.append(f"第 {idx} 行状态「{rec['status']}」无法识别，按待入库处理。")
            rec["status"] = "pending_in"
        rec["_row"] = idx
        rows.append(rec)
    wb.close()
    return {"headers": heads, "rows": rows, "errors": errors}


def do_import(db: Session, rows: list[dict], operator: str = "") -> dict:
    """写库。重复编号跳过；无编号自动补号；导入资产先落「待入库」并开采购入库单。"""
    created, skipped, codes = 0, [], []
    known = {r[0] for r in db.query(Asset.code).all()}
    for rec in rows:
        code = (rec.get("code") or "").strip()
        if code and code in known:
            skipped.append(f"{code}（{rec.get('name', '')}）：编号已存在")
            continue
        if not code:
            code = next_code(db)
        known.add(code)
        asset = Asset(
            code=code,
            name=(rec.get("name") or "")[:120],
            category=(rec.get("category") or "")[:60],
            brand=(rec.get("brand") or "")[:60],
            model=(rec.get("model") or "")[:80],
            sn=(rec.get("sn") or "")[:80],
            spec=(rec.get("spec") or "")[:300],
            purchase_date=_as_date(rec.get("purchase_date")),
            purchase_price=(rec.get("purchase_price") or "")[:30],
            supplier=(rec.get("supplier") or "")[:100],
            warranty_until=_as_date(rec.get("warranty_until")),
            dept=(rec.get("dept") or "")[:60],
            location=(rec.get("location") or "")[:100],
            ip=(rec.get("ip") or "")[:40],
            mac=(rec.get("mac") or "")[:40],
            status="pending_in",
            remark=(rec.get("remark") or "")[:500],
            created_by=operator or "",
        )
        db.add(asset)
        db.flush()
        add_log(db, asset.id, "import", operator=operator, detail=f"批量导入（原表第 {rec.get('_row', '?')} 行）")
        create_flow(
            db, "purchase",
            asset_id=asset.id, party=asset.supplier or "批量导入",
            location=asset.location, handler=operator,
            remark=f"批量导入入库（原表第 {rec.get('_row', '?')} 行）",
            move_date=_as_date(rec.get("purchase_date")) or date.today(),
        )
        codes.append(code)
        created += 1
    db.commit()
    return {"created": created, "skipped": skipped, "codes": codes}


def export_xlsx(assets: list[Asset]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "资产台账"
    heads = [
        "资产编号", "资产名称", "分类", "品牌", "型号", "序列号", "规格配置",
        "购置日期", "购置金额", "供应商", "质保到期", "归属科室", "存放位置",
        "IP", "MAC", "状态", "领用人", "领用日期", "预计归还日", "备注",
    ]
    ws.append(heads)
    for a in assets:
        ws.append([
            a.code, a.name, a.category, a.brand, a.model, a.sn, a.spec,
            a.purchase_date.isoformat() if a.purchase_date else "",
            a.purchase_price, a.supplier,
            a.warranty_until.isoformat() if a.warranty_until else "",
            a.dept, a.location, a.ip, a.mac, ASSET_STATUS_LABELS.get(a.status, a.status),
            a.custodian, a.custodian_since.isoformat() if a.custodian_since else "",
            a.expected_return.isoformat() if a.expected_return else "",
            a.remark,
        ])
    from openpyxl.utils import get_column_letter

    widths = [16, 24, 14, 14, 16, 18, 30, 13, 12, 18, 13, 14, 16, 15, 18, 10, 12, 13, 13, 30]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def template_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "资产导入"
    heads = [
        "资产编号", "资产名称", "分类", "品牌", "型号", "序列号", "规格配置",
        "购置日期", "购置金额", "供应商", "质保到期", "归属科室", "存放位置",
        "IP", "MAC", "状态", "领用人", "领用日期", "预计归还日", "备注",
    ]
    ws.append(heads)
    ws.append([
        "", "示例-联想台式机", "台式计算机", "联想", "启天M420", "", "i5/8G/256G",
        "2025-03-12", "4500", "某某科技", "2028-03-12", "信息科", "机房",
        "", "", "待入库", "", "", "", "编号留空会自动生成；导入后自动开采购入库单",
    ])
    from openpyxl.utils import get_column_letter

    for i in range(1, len(heads) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 16
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ---------------------------------------------------------------- 基础数据


def active_depts(db: Session) -> list[Department]:
    return db.query(Department).filter(Department.active.is_(True)).order_by(Department.sort, Department.id).all()


def active_staffs(db: Session) -> list[Staff]:
    return db.query(Staff).filter(Staff.active.is_(True)).order_by(Staff.dept, Staff.name).all()


def price_value(v) -> float:
    """购置金额字符串转数值；脏数据按 0 处理，不影响统计页面。"""
    try:
        return float(str(v or "").replace(",", "").replace("￥", "").replace("¥", "").strip())
    except (TypeError, ValueError):
        return 0.0
