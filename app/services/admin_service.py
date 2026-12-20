"""后台管理服务层：基础数据维护 + 系统运维。

三条设计原则（都是被真实场景逼出来的）：

1. **可停用，慎删除。** 台账里科室/人员存的是**字符串**，删掉一个科室不会让
   老任务报错，但会让下拉框和历史记录对不上。所以默认引导"停用"，
   真要删除必须先过引用校验——被引用过的一律拒绝，并报出引用条数。

2. **改名要能同步历史。** 科室撤并、人员改名后，老任务里还是旧名字，
   台账就会出现"两个科室"。所以改名支持顺手把历史记录一起改掉（可选）。

3. **备份不许拷半截库。** 直接复制 task.db 可能拷到写了一半的文件。
   这里用 sqlite3 官方的一致性快照接口，并把 zip **落磁盘**而不是攒在内存里
   ——档案几百 MB 也不会把进程撑爆。
"""

from __future__ import annotations

import re
import shutil
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import ARCHIVE_DIR, DATA_DIR, DOC_ARCHIVE_SUBDIR, TASK_ARCHIVE_SUBDIR
from app.database import DB_PATH
from app.models import (
    DICT_KINDS,
    DictItem,
    DocFile,
    Department,
    IncomingDoc,
    ROLE_LABELS,
    Setting,
    Staff,
    Task,
    TaskAttachment,
    TaskDef,
    TaskFile,
    TaskLog,
    TaskPhase,
    TaskType,
    TaskTypeStep,
    User,
)
from app.services.archive import human_size
from app.services.version_service import current_version, is_valid_version

# ---------------------------------------------------------------- 常量

BACKUP_DIR = DATA_DIR / "backups"
# 自动保留最近多少份备份（多了自动删最旧的）
BACKUP_KEEP = 10
# 备份文件名白名单：严格校验，防止 ../../ 之类穿越出去
# 允许四种写法（2026-12-06 起文件名带备份时的版本号）：
#   backup_20261014_093000.zip                       ← 老格式，历史备份仍可下载/删除
#   backup_20261014_093000_v0_15_0.zip               ← 新格式（版本号的点换下划线）
#   backup_20261014_093000_v0.13.0.zip               ← 历史带点格式，仍可下载/还原
#   backup_20261014_093000_v0_15_0_2.zip             ← 同一秒重名加序号
# 版本段只放行字母/数字/点/下划线/横线，不含斜杠，穿越不出去。
# 注意：这里放行「点」只为了兼容历史备份；新生成的名字不再带点，
# 因为还原上传的校验（restore_service._UPLOAD_NAME_RE）历史上不收点。
BACKUP_NAME_RE = re.compile(r"^backup_\d{8}_\d{6}(_v[0-9A-Za-z._\-]+)?(_\d{1,3})?\.zip$")

# 字典出厂默认值（仅当该分类一条都没有时写入，绝不覆盖管理员改过的）
DICT_DEFAULTS: dict[str, list[tuple[str, bool]]] = {
    "secrecy": [("公开", False), ("内部", True), ("秘密", False), ("机密", False)],
    "urgency": [("普通", True), ("加急", False), ("特急", False)],
    # 资产分类（2026-12-04）：信息科常见设备类型，后台可自行增删
    "asset_category": [
        ("台式计算机", True), ("笔记本电脑", False), ("打印机", False),
        ("服务器", False), ("网络设备", False), ("办公家具", False),
        ("影像设备", False), ("其他设备", False),
    ],
}

# 任务类型出厂默认值（仅当类型表一条都没有时写入，绝不覆盖管理员改过的）
# 步骤写法：(名称, 默认交付物, 默认承办科室, 默认责任人, 预计办理天数)
TYPE_STEP = tuple[str, str, str, str, int]

TASK_TYPE_DEFAULTS: list[dict] = [
    {
        "name": "费用标准增加",
        "remark": "收费/物价类：测算 → 会签 → 审批 → 发文",
        "steps": [
            ("受理登记", "登记台账、明确责任人与时限", "", "", 1),
            ("成本测算", "测算表与成本依据材料", "", "", 5),
            ("科室会签", "相关科室签注意见", "", "", 3),
            ("院领导审批", "分管领导签批", "", "", 2),
            ("发文归档", "发文/公示，材料归档", "", "", 2),
        ],
    },
    {
        "name": "通用办理流程",
        "remark": "说不清类型时的通用走法（沿用旧版办理阶段出厂值）",
        "steps": [
            ("受理登记", "登记台账、明确责任人与时限", "", "", 1),
            ("承办办理", "按事件要求完成实质办理", "", "", 5),
            ("审核核稿", "科室负责人审核把关", "", "", 2),
            ("领导审批", "分管领导签批", "", "", 2),
            ("归档闭环", "材料归档、台账闭环", "", "", 1),
        ],
    },
    {
        "name": "制度修订",
        "remark": "制度、办法、流程类文件修订",
        "steps": [
            ("起草", "形成修订稿", "", "", 5),
            ("征求意见", "意见汇总与反馈表", "", "", 5),
            ("会议审定", "院务会/办公会审定记录", "", "", 3),
            ("发布执行", "发文并组织宣贯", "", "", 2),
        ],
    },
    {
        "name": "按月自查",
        "remark": "周期性自查类，配合周期任务定义使用",
        "steps": [
            ("科室自查", "自查表", "", "", 5),
            ("汇总上报", "汇总表与问题清单", "", "", 3),
            ("留档备查", "归档材料", "", "", 1),
        ],
    },
]


class AdminError(Exception):
    """后台管理操作被拒绝（校验不过），路由层据此给用户中文提示。"""


# ================================================================ 字典


# ================================================================ 审核模式

def get_approval_mode(db: Session) -> str:
    """读取审核模式（self / strict），缺省 self。"""
    from app.services.approval import SELF, VALID_MODES

    row = db.query(Setting).filter_by(key="approval_mode").first()
    v = row.value if row else SELF
    return v if v in VALID_MODES else SELF


def set_approval_mode(db: Session, mode: str) -> None:
    """写入审核模式（self / strict），幂等。"""
    row = db.query(Setting).filter_by(key="approval_mode").first()
    if row is None:
        row = Setting(key="approval_mode", value=mode, value_type="str", label="审核模式")
        db.add(row)
    else:
        row.value = mode
    db.commit()


# ================================================================ 字典默认值

def ensure_dict_defaults() -> None:
    """首次运行时写入字典出厂值。已有数据的分类一律不动。"""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        changed = False
        for kind, items in DICT_DEFAULTS.items():
            if db.query(DictItem).filter(DictItem.kind == kind).count() > 0:
                continue
            for i, (label, is_default) in enumerate(items):
                db.add(
                    DictItem(kind=kind, code=label, label=label, sort=i, is_default=is_default)
                )
            changed = True
        if changed:
            db.commit()
    finally:
        db.close()


def list_dict_items(db: Session, kind: str | None = None, only_active: bool = False) -> list[DictItem]:
    q = db.query(DictItem)
    if kind:
        q = q.filter(DictItem.kind == kind)
    if only_active:
        q = q.filter(DictItem.active.is_(True))
    return q.order_by(DictItem.kind, DictItem.sort, DictItem.id).all()


# 字典分类 → 事件表上实际存该值的列。改名同步、引用计数都靠这张表。
# 用映射而不是 if/else：2026-12-09 加专题时踩到过——原来的写法是
# "secrecy 之外一律当 urgency"，改专题名会把全院事件的紧急程度一起改掉。
_DICT_REF_COL = {
    "secrecy": IncomingDoc.secrecy,
    "urgency": IncomingDoc.urgency,
    "topic": IncomingDoc.topic,
}


def dict_item_refs(db: Session, item: DictItem) -> int:
    """这个字典值被多少条事件用着（专题就是多少个事件归在这个专题下）。"""
    col = _DICT_REF_COL.get(item.kind)
    if col is None:
        return 0
    return db.query(IncomingDoc).filter(col == item.code).count()


def create_dict_item(
    db: Session,
    kind: str,
    label: str,
    code: str = "",
    is_default: bool = False,
    remark: str = "",
) -> DictItem:
    kind = (kind or "").strip()
    if kind not in {k for k, _, _ in DICT_KINDS}:
        raise AdminError(f"未知的字典分类：{kind}")
    label = (label or "").strip()
    if not label:
        raise AdminError("取值不能为空。")
    code = (code or "").strip() or label

    dup = (
        db.query(DictItem)
        .filter(DictItem.kind == kind, DictItem.code == code)
        .first()
    )
    if dup:
        raise AdminError(f"该分类下已存在取值「{code}」。")

    nxt = (
        db.query(func.max(DictItem.sort)).filter(DictItem.kind == kind).scalar()
    ) or 0
    item = DictItem(
        kind=kind, code=code, label=label, sort=nxt + 1, remark=(remark or "").strip()
    )
    db.add(item)
    db.flush()
    if is_default:
        set_dict_default(db, item)
    db.commit()
    return item


def update_dict_item(
    db: Session,
    item: DictItem,
    label: str,
    code: str = "",
    remark: str = "",
    sync_history: bool = False,
) -> int:
    """改字典项。code 变了可选同步历史事件，返回同步条数。"""
    label = (label or "").strip()
    if not label:
        raise AdminError("取值不能为空。")
    new_code = (code or "").strip() or label

    synced = 0
    if new_code != item.code:
        dup = (
            db.query(DictItem)
            .filter(
                DictItem.kind == item.kind,
                DictItem.code == new_code,
                DictItem.id != item.id,
            )
            .first()
        )
        if dup:
            raise AdminError(f"该分类下已存在取值「{new_code}」。")
        if sync_history:
            col = _DICT_REF_COL.get(item.kind)
            if col is not None:
                synced = (
                    db.query(IncomingDoc)
                    .filter(col == item.code)
                    .update({col: new_code}, synchronize_session=False)
                )
        item.code = new_code

    item.label = label
    item.remark = (remark or "").strip()
    db.commit()
    return synced


def set_dict_default(db: Session, item: DictItem) -> None:
    """把某一项设为该分类的默认选中值（同类其它项取消默认）。

    注意用逐行赋值而不是批量 update —— 批量 update 走 synchronize_session=False 时
    会话里的对象还是旧值，同一请求内再读就会看到"两个默认"。
    """
    for other in (
        db.query(DictItem)
        .filter(DictItem.kind == item.kind, DictItem.id != item.id)
        .all()
    ):
        other.is_default = False
    item.is_default = True
    db.commit()


def toggle_dict_item(db: Session, item: DictItem) -> None:
    item.active = not item.active
    if not item.active:
        item.is_default = False
    db.commit()


def move_dict_item(db: Session, item: DictItem, delta: int) -> None:
    _swap_sort(
        db,
        siblings=db.query(DictItem)
        .filter(DictItem.kind == item.kind)
        .order_by(DictItem.sort, DictItem.id)
        .all(),
        item=item,
        delta=delta,
    )


def delete_dict_item(db: Session, item: DictItem) -> None:
    refs = dict_item_refs(db, item)
    if refs:
        raise AdminError(
            f"取值「{item.code}」已被 {refs} 条事件引用，不能删除。请改为「停用」。"
        )
    if (
        db.query(DictItem)
        .filter(DictItem.kind == item.kind, DictItem.active.is_(True), DictItem.id != item.id)
        .count()
        == 0
    ):
        raise AdminError("这是该分类最后一个启用的取值，删除后登记表单会没有可选项。")
    db.delete(item)
    db.commit()


# ================================================================ 任务类型与固定步骤


def ensure_task_type_defaults() -> None:
    """首次运行时写入任务类型出厂值。类型表里已有数据（哪怕只剩一条）一律不动。"""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        if db.query(TaskType).count() > 0:
            return
        for i, spec in enumerate(TASK_TYPE_DEFAULTS):
            t = TaskType(name=spec["name"], remark=spec.get("remark", ""), sort=i, active=True)
            db.add(t)
            db.flush()
            for j, (name, deliverable, dept, owner, days) in enumerate(spec["steps"], start=1):
                db.add(
                    TaskTypeStep(
                        type_id=t.id,
                        seq=j,
                        name=name,
                        deliverable=deliverable,
                        dept=dept,
                        owner=owner,
                        days=days,
                        active=True,
                    )
                )
        db.commit()
    finally:
        db.close()


# ---------------------------------------------------------------- 类型


def list_task_types(db: Session, only_active: bool = False) -> list[TaskType]:
    q = db.query(TaskType)
    if only_active:
        q = q.filter(TaskType.active.is_(True))
    return q.order_by(TaskType.sort, TaskType.id).all()


def task_type_index(db: Session) -> dict:
    """一次算出每个类型的引用数，避免逐行查库。"""
    by_type = dict(
        db.query(Task.type_id, func.count(Task.id))
        .filter(Task.type_id.isnot(None))
        .group_by(Task.type_id)
        .all()
    )
    by_def = dict(
        db.query(TaskDef.type_id, func.count(TaskDef.id))
        .filter(TaskDef.type_id.isnot(None))
        .group_by(TaskDef.type_id)
        .all()
    )
    return {"tasks": by_type, "defs": by_def}


def task_type_refs(db: Session, t: TaskType) -> int:
    """这个类型被多少条任务 / 周期定义用着。"""
    n = db.query(Task).filter(Task.type_id == t.id).count()
    n += db.query(TaskDef).filter(TaskDef.type_id == t.id).count()
    return n


def get_task_type(db: Session, tid: int) -> TaskType | None:
    return db.get(TaskType, tid)


def create_task_type(db: Session, name: str, remark: str = "") -> TaskType:
    name = (name or "").strip()
    if not name:
        raise AdminError("任务类型名称不能为空。")
    if db.query(TaskType).filter(TaskType.name == name).first():
        raise AdminError(f"任务类型「{name}」已存在。")
    nxt = (db.query(func.max(TaskType.sort)).scalar() or 0) + 1
    t = TaskType(name=name, remark=(remark or "").strip(), sort=nxt, active=True)
    db.add(t)
    db.commit()
    return t


def update_task_type(db: Session, t: TaskType, name: str, remark: str = "") -> None:
    """改类型。任务存的是外键，所以改名后历史任务显示的自动就是新名。"""
    new = (name or "").strip()
    if not new:
        raise AdminError("任务类型名称不能为空。")
    if (
        db.query(TaskType)
        .filter(TaskType.name == new, TaskType.id != t.id)
        .first()
    ):
        raise AdminError(f"任务类型「{new}」已存在。")
    t.name = new
    t.remark = (remark or "").strip()
    db.commit()


def toggle_task_type(db: Session, t: TaskType) -> None:
    t.active = not t.active
    db.commit()


def move_task_type(db: Session, t: TaskType, delta: int) -> None:
    _swap_sort(
        db,
        siblings=db.query(TaskType).order_by(TaskType.sort, TaskType.id).all(),
        item=t,
        delta=delta,
    )


def delete_task_type(db: Session, t: TaskType) -> None:
    refs = task_type_refs(db, t)
    if refs:
        raise AdminError(
            f"类型「{t.name}」已被 {refs} 条任务 / 周期定义使用，不能删除。请改为「停用」。"
        )
    db.delete(t)  # 步骤随 cascade 一并删除
    db.commit()


# ---------------------------------------------------------------- 类型下的固定步骤


def list_task_type_steps(
    db: Session, type_id: int, only_active: bool = False
) -> list[TaskTypeStep]:
    q = db.query(TaskTypeStep).filter(TaskTypeStep.type_id == type_id)
    if only_active:
        q = q.filter(TaskTypeStep.active.is_(True))
    return q.order_by(TaskTypeStep.seq, TaskTypeStep.id).all()


def step_refs(db: Session, step: TaskTypeStep) -> int:
    """这个步骤被多少条任务的办理阶段用着。

    任务的阶段里存的是**名称字符串**（不是外键），所以只统计"这个类型下的任务"
    里同名的阶段 —— 不同类型各自有叫「归档」的步骤时不会互相算错。
    """
    return (
        db.query(TaskPhase)
        .join(Task, TaskPhase.task_id == Task.id)
        .filter(Task.type_id == step.type_id, TaskPhase.name == step.name)
        .count()
    )


def _next_step_seq(db: Session, type_id: int) -> int:
    return (db.query(func.max(TaskTypeStep.seq)).filter(TaskTypeStep.type_id == type_id).scalar() or 0) + 1


def create_task_type_step(
    db: Session,
    t: TaskType,
    name: str,
    deliverable: str = "",
    dept: str = "",
    owner: str = "",
    days: int = 0,
    remark: str = "",
) -> TaskTypeStep:
    name = (name or "").strip()
    if not name:
        raise AdminError("步骤名称不能为空。")
    if (
        db.query(TaskTypeStep)
        .filter(TaskTypeStep.type_id == t.id, TaskTypeStep.name == name)
        .first()
    ):
        raise AdminError(f"类型「{t.name}」下已有名为「{name}」的步骤。")
    step = TaskTypeStep(
        type_id=t.id,
        seq=_next_step_seq(db, t.id),
        name=name,
        deliverable=(deliverable or "").strip(),
        dept=(dept or "").strip(),
        owner=(owner or "").strip(),
        days=max(0, int(days or 0)),
        remark=(remark or "").strip(),
        active=True,
    )
    db.add(step)
    db.commit()
    return step


def update_task_type_step(
    db: Session,
    step: TaskTypeStep,
    name: str,
    deliverable: str = "",
    dept: str = "",
    owner: str = "",
    days: int = 0,
    remark: str = "",
    sync_history: bool = False,
) -> int:
    """改步骤。名称变了可选同步已有任务的阶段名，返回同步条数。"""
    new = (name or "").strip()
    if not new:
        raise AdminError("步骤名称不能为空。")

    synced = 0
    if new != step.name:
        dup = (
            db.query(TaskTypeStep)
            .filter(
                TaskTypeStep.type_id == step.type_id,
                TaskTypeStep.name == new,
                TaskTypeStep.id != step.id,
            )
            .first()
        )
        if dup:
            raise AdminError(f"类型下已有名为「{new}」的步骤。")
        if sync_history:
            # 只改"本类型任务"的阶段。SQLAlchemy 2.x 不允许带 join 的 Query.update()，
            # 所以用子查询过滤（与 step_refs 的口径一致）。
            task_ids = db.query(Task.id).filter(Task.type_id == step.type_id).subquery()
            synced = (
                db.query(TaskPhase)
                .filter(TaskPhase.task_id.in_(db.query(task_ids.c.id)), TaskPhase.name == step.name)
                .update({TaskPhase.name: new}, synchronize_session=False)
            )
        step.name = new

    step.deliverable = (deliverable or "").strip()
    step.dept = (dept or "").strip()
    step.owner = (owner or "").strip()
    step.days = max(0, int(days or 0))
    step.remark = (remark or "").strip()
    db.commit()
    return synced


def toggle_task_type_step(db: Session, step: TaskTypeStep) -> None:
    step.active = not step.active
    db.commit()


def move_task_type_step(db: Session, step: TaskTypeStep, delta: int) -> None:
    _swap_sort(
        db,
        siblings=db.query(TaskTypeStep)
        .filter(TaskTypeStep.type_id == step.type_id)
        .order_by(TaskTypeStep.seq, TaskTypeStep.id)
        .all(),
        item=step,
        delta=delta,
        attr="seq",
    )


def delete_task_type_step(db: Session, step: TaskTypeStep) -> None:
    refs = step_refs(db, step)
    if refs:
        raise AdminError(
            f"步骤「{step.name}」已被 {refs} 条任务的办理阶段使用，不能删除。请改为「停用」。"
        )
    if (
        db.query(TaskTypeStep)
        .filter(TaskTypeStep.type_id == step.type_id, TaskTypeStep.active.is_(True), TaskTypeStep.id != step.id)
        .count()
        == 0
    ):
        raise AdminError("这是该类型最后一个启用的步骤，删除后套用类型时就铺不出阶段了。")
    db.delete(step)
    db.commit()


# ================================================================ 科室


def dept_index(db: Session) -> dict[str, dict]:
    """一次性算出每个科室被引用的条数，避免逐行查库。"""
    by_dept = dict(
        db.query(Task.dept, func.count(Task.id)).group_by(Task.dept).all()
    )
    # 阶段承办科室也单独存名字：任务的科室改了、阶段的没改时，这里能查出来
    by_phase = dict(
        db.query(TaskPhase.dept, func.count(TaskPhase.id)).group_by(TaskPhase.dept).all()
    )
    by_def = dict(
        db.query(TaskDef.dept, func.count(TaskDef.id)).group_by(TaskDef.dept).all()
    )
    by_staff = dict(
        db.query(Staff.dept, func.count(Staff.id)).group_by(Staff.dept).all()
    )

    # 配合科室是逗号分隔的字符串，单独扫一遍
    co: dict[str, int] = {}
    for (raw,) in db.query(Task.co_depts).filter(Task.co_depts != "").all():
        for piece in (raw or "").split(","):
            piece = piece.strip()
            if piece:
                co[piece] = co.get(piece, 0) + 1

    idx: dict[str, dict] = {}
    for name in set(by_dept) | set(by_phase) | set(by_def) | set(by_staff) | set(co):
        if not name:
            continue
        t = by_dept.get(name, 0)
        p = by_phase.get(name, 0)
        d = by_def.get(name, 0)
        s = by_staff.get(name, 0)
        c = co.get(name, 0)
        idx[name] = {
            "tasks": t,
            "phases": p,
            "defs": d,
            "staffs": s,
            "co_depts": c,
            "total": t + p + d + s + c,
        }
    return idx


def list_depts(db: Session) -> list[dict]:
    idx = dept_index(db)
    rows = []
    for d in db.query(Department).order_by(Department.sort, Department.id).all():
        refs = idx.get(
            d.name, {"tasks": 0, "phases": 0, "defs": 0, "staffs": 0, "co_depts": 0, "total": 0}
        )
        rows.append({"dept": d, "refs": refs})
    return rows


def dept_names(db: Session, only_active: bool = True) -> list[str]:
    q = db.query(Department)
    if only_active:
        q = q.filter(Department.active.is_(True))
    return [d.name for d in q.order_by(Department.sort, Department.id).all()]


def create_dept(db: Session, name: str) -> Department:
    name = (name or "").strip()
    if not name:
        raise AdminError("科室名称不能为空。")
    if db.query(Department).filter(Department.name == name).first():
        raise AdminError(f"科室「{name}」已存在。")
    nxt = (db.query(func.max(Department.sort)).scalar() or 0) + 1
    d = Department(name=name, sort=nxt, active=True)
    db.add(d)
    db.commit()
    return d


def update_dept(db: Session, dept: Department, name: str, sync_history: bool = False) -> int:
    """改科室名。sync_history 时把历史任务/阶段/定义/人员里的旧名一起改掉。"""
    new = (name or "").strip()
    if not new:
        raise AdminError("科室名称不能为空。")
    if new == dept.name:
        return 0
    if db.query(Department).filter(Department.name == new, Department.id != dept.id).first():
        raise AdminError(f"科室「{new}」已存在。")

    synced = 0
    if sync_history:
        old = dept.name
        synced += db.query(Task).filter(Task.dept == old).update(
            {Task.dept: new}, synchronize_session=False
        )
        # 阶段承办科室：老版本漏了这一处，改名后阶段的科室成了下拉里查不到的孤儿
        synced += db.query(TaskPhase).filter(TaskPhase.dept == old).update(
            {TaskPhase.dept: new}, synchronize_session=False
        )
        synced += db.query(TaskDef).filter(TaskDef.dept == old).update(
            {TaskDef.dept: new}, synchronize_session=False
        )
        synced += db.query(Staff).filter(Staff.dept == old).update(
            {Staff.dept: new}, synchronize_session=False
        )
        db.flush()

        # 协办科室是逗号分隔串，只能逐段比对替换 —— 不能用 SQL replace，
        # 否则「信息科」会误伤「信息科中心」这种同前缀科室。
        for t in db.query(Task).filter(Task.co_depts.like(f"%{old}%")).all():
            pieces = [p.strip() for p in (t.co_depts or "").split(",")]
            if old not in pieces:
                continue
            merged: list[str] = []
            for p in pieces:
                if not p:
                    continue
                q = new if p == old else p
                if q not in merged:  # 改名后若与原有科室撞名，去重
                    merged.append(q)
            t.co_depts = ",".join(merged)
            synced += 1
    dept.name = new
    db.commit()
    return synced


def toggle_dept(db: Session, dept: Department) -> None:
    """启用/停用。停用一个还有在职人员的科室要拦 —— 科室撤并时人得先转走，
    否则人员的科室指向一个"已停用"的名字，台账里看着就像数据坏了。"""
    if dept.active:
        people = (
            db.query(Staff)
            .filter(Staff.dept == dept.name, Staff.active.is_(True))
            .order_by(Staff.name)
            .all()
        )
        if people:
            names = "、".join(s.name for s in people[:6])
            more = f" 等 {len(people)} 人" if len(people) > 6 else ""
            raise AdminError(
                f"科室「{dept.name}」下还有 {len(people)} 位在职人员（{names}{more}），不能停用。"
                f"请先把他们转到别的科室，或先停用这些人员。"
            )
    dept.active = not dept.active
    db.commit()


def move_dept(db: Session, dept: Department, delta: int) -> None:
    _swap_sort(
        db,
        siblings=db.query(Department).order_by(Department.sort, Department.id).all(),
        item=dept,
        delta=delta,
    )


def delete_dept(db: Session, dept: Department) -> None:
    idx = dept_index(db)
    refs = idx.get(dept.name, {"total": 0})
    if refs["total"]:
        raise AdminError(
            f"科室「{dept.name}」已被引用（任务 {refs['tasks']}、配合 {refs['co_depts']}、"
            f"周期定义 {refs['defs']}、人员 {refs['staffs']}），不能删除。请改为「停用」。"
        )
    db.delete(dept)
    db.commit()


# ================================================================ 人员


def staff_index(db: Session) -> dict[str, dict]:
    by_owner = dict(db.query(Task.owner, func.count(Task.id)).group_by(Task.owner).all())
    by_phase = dict(
        db.query(TaskPhase.owner, func.count(TaskPhase.id)).group_by(TaskPhase.owner).all()
    )
    by_def = dict(
        db.query(TaskDef.owner, func.count(TaskDef.id)).group_by(TaskDef.owner).all()
    )
    by_log = dict(
        db.query(TaskLog.operator, func.count(TaskLog.id)).group_by(TaskLog.operator).all()
    )

    idx: dict[str, dict] = {}
    for name in set(by_owner) | set(by_phase) | set(by_def) | set(by_log):
        if not name:
            continue
        t, p, d, g = (
            by_owner.get(name, 0),
            by_phase.get(name, 0),
            by_def.get(name, 0),
            by_log.get(name, 0),
        )
        idx[name] = {"tasks": t, "phases": p, "defs": d, "logs": g, "total": t + p + d + g}
    return idx


def list_staffs(db: Session) -> list[dict]:
    idx = staff_index(db)
    rows = []
    for s in db.query(Staff).order_by(Staff.dept, Staff.id).all():
        refs = idx.get(s.name, {"tasks": 0, "phases": 0, "defs": 0, "logs": 0, "total": 0})
        rows.append({"staff": s, "refs": refs})
    return rows


def staff_accounts(db: Session) -> dict[int, str]:
    """staff_id → 关联的登录账号名。

    一个人员理论上只绑一个账号（users.staff_id 有唯一索引），
    这里仍按 id 顺序取第一个，防止历史上手工造出多条时页面炸掉。
    """
    out: dict[int, str] = {}
    for u in db.query(User).filter(User.staff_id.isnot(None)).order_by(User.id).all():
        out.setdefault(u.staff_id, u.username)
    return out


def staffs_tree(db: Session, kw: str = "", rows: list[dict] | None = None) -> list[dict]:
    """人员页左侧科室树的数据（2026-10-26）。

    分组顺序跟「科室」标签里维护的顺序一致（Department.sort），
    科室表里没有、但人员身上写着的科室（历史遗留）排在后面，
    「未指定科室」恒在最后。停用科室也显示——不然里面的人就找不到了。

    返回 [{"name", "active", "count", "on_count", "staffs": [Staff, ...]}, ...]
    """
    kw = (kw or "").strip().lower()
    rows = list(rows) if rows is not None else list_staffs(db)
    if kw:
        rows = [
            r
            for r in rows
            if kw in (r["staff"].name or "").lower()
            or kw in (r["staff"].phone or "").lower()
        ]

    groups: dict[str, dict] = {}
    for r in rows:
        s = r["staff"]
        key = (s.dept or "").strip()
        g = groups.setdefault(
            key, {"name": key, "active": True, "count": 0, "on_count": 0, "staffs": []}
        )
        g["staffs"].append(s)
        g["count"] += 1
        if s.active:
            g["on_count"] += 1

    depts = db.query(Department).order_by(Department.sort, Department.id).all()
    order = [d.name for d in depts]
    actives = {d.name: d.active for d in depts}
    for name, active in actives.items():
        if name in groups:
            groups[name]["active"] = active

    # 没有人的科室也要出现在树里（点进去显示"还没有人员"，新增时科室下拉会带上它）。
    # 搜索时不补：一排 0 人的科室只会把匹配结果冲淡。
    if not kw:
        for name, active in actives.items():
            groups.setdefault(
                name,
                {"name": name, "active": active, "count": 0, "on_count": 0, "staffs": []},
            )

    ordered: list[dict] = []
    for name in order:
        if name in groups:
            ordered.append(groups.pop(name))
    # 科室表里没有的历史科室名（比如改名前留下的），按名字排，别丢
    for name in sorted(groups):
        if name:
            ordered.append(groups[name])
    if "" in groups:
        ordered.append(groups[""])

    # 组内：在职在前，同名再按 id，保证刷新后顺序稳定
    for g in ordered:
        g["staffs"].sort(key=lambda s: (not s.active, s.id))
    return ordered


def staff_names(db: Session, only_active: bool = True) -> list[str]:
    q = db.query(Staff)
    if only_active:
        q = q.filter(Staff.active.is_(True))
    return [s.name for s in q.order_by(Staff.dept, Staff.id).all()]


def create_staff(
    db: Session, name: str, dept: str = "", role: str = "handler", phone: str = ""
) -> Staff:
    name = (name or "").strip()
    if not name:
        raise AdminError("姓名不能为空。")
    if db.query(Staff).filter(Staff.name == name, Staff.dept == (dept or "").strip()).first():
        raise AdminError(f"「{dept}」下已有名为「{name}」的人员。")
    s = Staff(
        name=name,
        dept=(dept or "").strip(),
        role=(role or "handler").strip(),
        phone=(phone or "").strip(),
        active=True,
    )
    db.add(s)
    db.commit()
    return s


def update_staff(
    db: Session,
    staff: Staff,
    name: str,
    dept: str = "",
    role: str = "handler",
    phone: str = "",
    sync_history: bool = False,
) -> int:
    new = (name or "").strip()
    if not new:
        raise AdminError("姓名不能为空。")

    synced = 0
    if new != staff.name:
        dup = (
            db.query(Staff)
            .filter(Staff.name == new, Staff.dept == (dept or "").strip(), Staff.id != staff.id)
            .first()
        )
        if dup:
            raise AdminError(f"「{dept}」下已有名为「{new}」的人员。")
        if sync_history:
            old = staff.name
            synced += db.query(Task).filter(Task.owner == old).update(
                {Task.owner: new}, synchronize_session=False
            )
            synced += db.query(TaskPhase).filter(TaskPhase.owner == old).update(
                {TaskPhase.owner: new}, synchronize_session=False
            )
            synced += db.query(TaskDef).filter(TaskDef.owner == old).update(
                {TaskDef.owner: new}, synchronize_session=False
            )
        staff.name = new

    staff.dept = (dept or "").strip()
    staff.role = (role or "handler").strip()
    staff.phone = (phone or "").strip()
    db.commit()
    return synced


def toggle_staff(db: Session, staff: Staff) -> None:
    staff.active = not staff.active
    db.commit()


def delete_staff(db: Session, staff: Staff) -> None:
    # 已绑定登录账号的人员不许删：删了账号上的关联会指向不存在的行（SQLite 加不了外键，
    # 这里就是最后一道闸）。要停就停用 —— 停用不影响已绑定的账号照常登录。
    linked = db.query(User).filter(User.staff_id == staff.id).first()
    if linked:
        raise AdminError(
            f"「{staff.name}」已关联登录账号「{linked.username}」，不能删除。"
            f"请先在用户管理里解除关联，或改为「停用」。"
        )
    idx = staff_index(db)
    refs = idx.get(staff.name, {"total": 0})
    if refs["total"]:
        raise AdminError(
            f"「{staff.name}」已有办理痕迹（承办任务 {refs['tasks']}、阶段 {refs['phases']}、"
            f"周期定义 {refs['defs']}、办理记录 {refs['logs']}），不能删除。请改为「停用」。"
        )
    db.delete(staff)
    db.commit()


# ---------------------------------------------------------------- 账号 ↔ 人员


def staff_options(db: Session, include_inactive: bool = False) -> list[dict]:
    """建号/改号用的「人员」下拉数据（按科室分组，停用的可标注后照样列出）。

    返回 [{id, label, dept, active, user_id, username}]；`user_id` 非空表示已被
    某个账号占用 —— 模板据此置灰/标注，避免管理员选到别人的绑定。
    """
    q = db.query(Staff)
    if not include_inactive:
        q = q.filter(Staff.active.is_(True))
    taken = {
        u.staff_id: u
        for u in db.query(User).filter(User.staff_id.isnot(None)).all()
    }
    rows = []
    for s in q.order_by(Staff.dept, Staff.id).all():
        owner = taken.get(s.id)
        rows.append(
            {
                "id": s.id,
                "name": s.name,
                "dept": s.dept or "",
                "role": ROLE_LABELS.get(s.role, s.role or ""),
                "active": bool(s.active),
                "user_id": owner.id if owner else None,
                "username": owner.username if owner else "",
                "label": (f"{s.name}（{s.dept}）" if s.dept else s.name),
            }
        )
    return rows


def set_user_staff(db: Session, user: User, staff_id_raw: str) -> str:
    """把账号关联到某位人员；返回给管理员看的提示文案。

    - 空值 = 解除关联（纯管理账号不需要对应人员）
    - 人员必须存在；同一人员不能绑两个账号（一人一号，审核时才能唯一定位到人）
    - 允许绑定已停用的人员（调离的人账号可能还在用，历史审批记录要能对上）
    """
    text = (staff_id_raw or "").strip()
    if not text:
        user.staff_id = None
        return "已解除人员关联。"

    try:
        staff_id = int(text)
    except (TypeError, ValueError):
        raise AdminError("人员选择无效，请重新选择。")

    staff = db.get(Staff, staff_id)
    if not staff:
        raise AdminError("选择的人员不存在（可能已被删除），请刷新后重选。")

    other = (
        db.query(User)
        .filter(User.staff_id == staff_id, User.id != user.id)
        .first()
    )
    if other:
        raise AdminError(
            f"「{staff.name}」已关联账号「{other.username}」，一个人只能绑一个账号。"
            f"如确需换绑，请先在那边解除关联。"
        )

    user.staff_id = staff_id
    tip = f"已关联人员「{staff.name}」" + (f"（{staff.dept}）" if staff.dept else "")
    if not staff.active:
        tip += " —— 注意该人员已停用"
    return tip + "。"


# ================================================================ 排序小工具


def _swap_sort(db: Session, siblings: list, item, delta: int, attr: str = "sort") -> None:
    """在列表里把 item 与相邻项交换排序字段 —— 上移 / 下移。

    attr 可指定排序字段名（类型步骤用的是 seq，其余用 sort）。
    """
    try:
        i = siblings.index(item)
    except ValueError:
        return
    j = i + delta
    if j < 0 or j >= len(siblings):
        return
    other = siblings[j]
    a, b = getattr(item, attr), getattr(other, attr)
    setattr(item, attr, b)
    setattr(other, attr, a)
    # 两边值相同（历史数据里序号重复）时交换无效，兜底整体重排一次
    if getattr(item, attr) == getattr(other, attr):
        for k, obj in enumerate(siblings):
            setattr(obj, attr, k)
    db.commit()


# ================================================================ 概况与存储


def data_overview(db: Session) -> dict:
    return {
        "docs": db.query(IncomingDoc).count(),
        "doc_files": db.query(DocFile).count(),
        "tasks": db.query(Task).count(),
        "open_tasks": db.query(Task)
        .filter(Task.status.in_(["not_started", "doing", "reviewing", "rectifying"]))
        .count(),
        "archived_tasks": db.query(Task).filter(Task.status == "archived").count(),
        "defs": db.query(TaskDef).count(),
        "logs": db.query(TaskLog).count(),
        "attachments": db.query(TaskAttachment).count(),
        "task_files": db.query(TaskFile).count(),
        "depts": db.query(Department).count(),
        "inactive_depts": db.query(Department).filter(Department.active.is_(False)).count(),
        "staffs": db.query(Staff).count(),
        "inactive_staffs": db.query(Staff).filter(Staff.active.is_(False)).count(),
        "dicts": db.query(DictItem).count(),
        "task_types": db.query(TaskType).count(),
        "inactive_task_types": db.query(TaskType).filter(TaskType.active.is_(False)).count(),
        "type_steps": db.query(TaskTypeStep).count(),
        "inactive_type_steps": db.query(TaskTypeStep)
        .filter(TaskTypeStep.active.is_(False))
        .count(),
    }


def _dir_stat(path: Path) -> dict:
    files = 0
    size = 0
    if path.exists():
        for p in path.rglob("*"):
            if p.is_file():
                files += 1
                try:
                    size += p.stat().st_size
                except OSError:
                    pass
    return {"files": files, "size": size, "size_human": human_size(size)}


def storage_stats() -> dict:
    db_size = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    arc = _dir_stat(ARCHIVE_DIR)
    docs = _dir_stat(ARCHIVE_DIR / DOC_ARCHIVE_SUBDIR)
    tasks = _dir_stat(ARCHIVE_DIR / TASK_ARCHIVE_SUBDIR)
    backups = _dir_stat(BACKUP_DIR)

    disk = shutil.disk_usage(str(DATA_DIR))
    return {
        "db_path": str(DB_PATH),
        "db_size": db_size,
        "db_size_human": human_size(db_size),
        "archive": arc,
        "archive_docs": docs,
        "archive_tasks": tasks,
        "backups": backups,
        "disk_total_human": human_size(disk.total),
        "disk_free_human": human_size(disk.free),
        "disk_used_pct": round((disk.total - disk.free) / disk.total * 100, 1) if disk.total else 0,
    }


# ================================================================ 备份


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def list_backups() -> list[dict]:
    if not BACKUP_DIR.exists():
        return []
    # 按修改时间倒序。**不能按文件名排** —— 同一秒内的多份备份
    # （backup_X.zip / backup_X_2.zip）用字符串比较会错序。
    files = sorted(BACKUP_DIR.glob("backup_*.zip"), key=lambda p: (_mtime(p), p.name), reverse=True)
    rows = []
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        rows.append(
            {
                "name": p.name,
                "size": st.st_size,
                "size_human": human_size(st.st_size),
                "created_at": datetime.fromtimestamp(st.st_mtime),
            }
        )
    return rows


def backup_path(name: str) -> Path:
    """把备份名解析成路径。名字必须严格匹配白名单，杜绝路径穿越。"""
    if not BACKUP_NAME_RE.match(name or ""):
        raise AdminError("备份文件名不合法。")
    p = (BACKUP_DIR / name).resolve()
    if BACKUP_DIR.resolve() not in p.parents:
        raise AdminError("备份文件路径不合法。")
    if not p.exists():
        raise AdminError("备份文件不存在。")
    return p


def create_backup(note: str = "") -> dict:
    """做一份一致性备份：库快照 + 档案目录，打成一个 zip 落到 data/backups。

    用的是 sqlite3 的 backup() 快照接口，不是直接拷文件 —— 直接拷有可能拷到
    一个写了一半的库。zip 边写边落盘，不占内存。
    """
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    # 文件名带上「备份时的版本号」，升级后翻备份目录能一眼看出这份是哪版的数据。
    # 版本号里的 "." 一律换成 "_"（2026-12-16 大杨要求）：文件名不带点更干净，
    # 也避免还原上传时被白名单卡住（曾经因为名字带点导致自己的备份还原不了）。
    # 版本号读不出来（_VERSION.txt 缺失/损坏）就不加这一段，退回老格式。
    ver = current_version()
    tag = f"_v{ver.replace('.', '_')}" if is_valid_version(ver) else ""
    # 同一秒内连续点两次备份会撞名 → 加后缀，绝不静默覆盖已有备份
    name = f"backup_{ts}{tag}.zip"
    seq = 2
    while (BACKUP_DIR / name).exists():
        name = f"backup_{ts}{tag}_{seq}.zip"
        seq += 1
    target = BACKUP_DIR / name
    snapshot = BACKUP_DIR / f".snapshot_{ts}_{seq}.db"

    try:
        # 1) 数据库一致性快照
        src = sqlite3.connect(str(DB_PATH))
        try:
            dst = sqlite3.connect(str(snapshot))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()

        # 2) 打包（库 + 档案 + 说明）
        doc_count = arc_count = 0
        with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(str(snapshot), "task.db")
            if ARCHIVE_DIR.exists():
                for p in sorted(ARCHIVE_DIR.rglob("*")):
                    if not p.is_file() or p.name.startswith("."):
                        continue
                    rel = p.relative_to(DATA_DIR).as_posix()
                    zf.write(str(p), rel)
                    arc_count += 1
            db = sqlite3.connect(str(snapshot))
            try:
                doc_count = db.execute("select count(*) from incoming_docs").fetchone()[0]
                task_count = db.execute("select count(*) from tasks").fetchone()[0]
            except sqlite3.Error:
                task_count = 0
            finally:
                db.close()

            zf.writestr(
                "_备份说明.txt",
                "\r\n".join(
                    [
                        "任务管理系统 —— 数据备份包",
                        f"备份时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                        f"系统版本：{ver if is_valid_version(ver) else '未识别（_VERSION.txt 缺失或损坏）'}",
                        f"事件：{doc_count} 条　　任务：{task_count} 条　　档案文件：{arc_count} 个",
                        f"备注：{note.strip() or '（无）'}",
                        "",
                        "恢复方法：把这个 zip 解开，把 task.db 放回 data\\ 目录，",
                        "把 archive\\ 放回 data\\ 目录（覆盖原目录即可），然后重启服务。",
                    ]
                ),
            )
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        snapshot.unlink(missing_ok=True)

    prune_backups(protect=target)
    st = target.stat()
    return {
        "name": name,
        "size": st.st_size,
        "size_human": human_size(st.st_size),
        "docs": doc_count,
        "archive_files": arc_count,
    }


def prune_backups(keep: int | None = None, protect: Path | None = None) -> int:
    """只保留最近 keep 份，多出来的删掉（防止备份把磁盘吃满）。

    两个坑：
    1. keep **不能写成函数默认值** `keep=BACKUP_KEEP` —— 默认参数在定义时就求值，
       之后再改模块常量就不生效了。
    2. 必须按**修改时间**排序，且必须 `protect` 刚生成的那一份。按文件名排序时，
       同一秒内 `backup_X.zip` 会排到 `backup_X_2.zip` 后面，导致刚做好的备份
       被自己这一步删掉（曾实测复现：备份报"文件找不到"，且丢了一份备份）。
    """
    if keep is None:
        keep = BACKUP_KEEP
    if not BACKUP_DIR.exists():
        return 0

    files = sorted(
        BACKUP_DIR.glob("backup_*.zip"), key=lambda p: (_mtime(p), p.name), reverse=True
    )
    keepers: set[str] = set()
    if protect is not None and protect.exists():
        keepers.add(protect.name)

    removed = 0
    for p in files:
        if p.name in keepers:
            continue
        if len(keepers) < keep:
            keepers.add(p.name)
            continue
        p.unlink(missing_ok=True)
        removed += 1
    return removed


def delete_backup(name: str) -> None:
    backup_path(name).unlink(missing_ok=True)


# ================================================================ 档案体检


def _db_file_paths(db: Session) -> set[str]:
    paths = {f.stored_path for f in db.query(DocFile).all() if f.stored_path}
    paths |= {f.stored_path for f in db.query(TaskFile).all() if f.stored_path}
    return paths


def archive_health(db: Session) -> dict:
    """体检报告：库里记录但磁盘没文件（断链）、磁盘有文件但库里没记录（孤儿）。

    注意排除**系统自动生成**的说明文件（`_事件档案目录.txt` / `_任务佐证目录.txt`，
    见 archive.write_doc_index / write_task_index）。它们本来就只落盘不入库，
    如果不排除就会被误判成孤儿 —— 一键"清理孤儿"会把用户的档案目录说明删掉。
    实测在真实数据上撞过这个坑。
    """
    recorded = _db_file_paths(db)

    on_disk: set[str] = set()
    generated = 0
    if ARCHIVE_DIR.exists():
        for p in ARCHIVE_DIR.rglob("*"):
            if not p.is_file() or p.name.startswith("."):
                continue
            if p.name.startswith("_"):
                generated += 1  # 系统生成的目录说明，不算孤儿
                continue
            on_disk.add(p.relative_to(ARCHIVE_DIR).as_posix())

    missing = sorted(recorded - on_disk)
    orphan = sorted(on_disk - recorded)
    return {
        "recorded": len(recorded),
        "on_disk": len(on_disk),
        "generated": generated,
        "missing": missing[:200],
        "missing_count": len(missing),
        "orphan": orphan[:200],
        "orphan_count": len(orphan),
    }


def clean_orphans(db: Session) -> int:
    """删除"磁盘有、库里没有"的孤儿文件（比如手工删了记录没删文件）。"""
    report = archive_health(db)
    removed = 0
    for rel in report["orphan"]:
        p = (ARCHIVE_DIR / rel).resolve()
        if ARCHIVE_DIR.resolve() not in p.parents:
            continue  # 保险：绝不动 archive 以外的路径
        p.unlink(missing_ok=True)
        removed += 1
    # 顺手清掉空目录
    if ARCHIVE_DIR.exists():
        for d in sorted(ARCHIVE_DIR.rglob("*"), reverse=True):
            if d.is_dir() and not any(d.iterdir()):
                try:
                    d.rmdir()
                except OSError:
                    pass
    return removed


# ================================================================ 危险操作


def wipe_business_data(db: Session, remove_files: bool = True) -> dict:
    """清空全部业务数据（事件/任务/日志/佐证），**保留**科室、人员、字典。

    适用于"演示数据清干净，准备正式启用"。
    """
    counts = {
        "task_files": db.query(TaskFile).count(),
        "doc_files": db.query(DocFile).count(),
        "logs": db.query(TaskLog).count(),
        "phases": db.query(TaskPhase).count(),
        "attachments": db.query(TaskAttachment).count(),
        "tasks": db.query(Task).count(),
        "defs": db.query(TaskDef).count(),
        "docs": db.query(IncomingDoc).count(),
    }

    db.query(TaskFile).delete()
    db.query(DocFile).delete()
    db.query(TaskLog).delete()
    db.query(TaskPhase).delete()
    db.query(TaskAttachment).delete()
    # 先清子任务（parent_id 自引用），避免约束问题
    db.query(Task).filter(Task.parent_id.isnot(None)).delete(synchronize_session=False)
    db.query(Task).delete()
    db.query(TaskDef).delete()
    db.query(IncomingDoc).delete()
    db.commit()

    if remove_files:
        for sub in (DOC_ARCHIVE_SUBDIR, TASK_ARCHIVE_SUBDIR):
            d = ARCHIVE_DIR / sub
            if d.exists() and ARCHIVE_DIR.resolve() in d.resolve().parents:
                shutil.rmtree(d, ignore_errors=True)

    return counts


def reset_demo_data(db: Session) -> None:
    """恢复出厂演示数据：连基础数据一起清掉，再用种子重建。

    复用 `app.seed.run(reset=False)` —— 它的逻辑是"表为空才写入"，
    所以清干净之后一调即可，不需要在服务里删库文件
    （Windows 上服务开着库文件，删是删不掉的）。
    """
    from app import seed

    db.query(TaskFile).delete()
    db.query(DocFile).delete()
    db.query(TaskLog).delete()
    db.query(TaskPhase).delete()
    db.query(TaskAttachment).delete()
    db.query(Task).delete()
    db.query(TaskDef).delete()
    db.query(IncomingDoc).delete()
    db.query(DictItem).delete()
    db.query(TaskType).delete()  # 步骤随 cascade 一并删除
    db.query(Staff).delete()
    db.query(Department).delete()
    db.commit()
    db.close()

    for sub in (DOC_ARCHIVE_SUBDIR, TASK_ARCHIVE_SUBDIR):
        d = ARCHIVE_DIR / sub
        if d.exists() and ARCHIVE_DIR.resolve() in d.resolve().parents:
            shutil.rmtree(d, ignore_errors=True)

    seed.run(reset=False)
    # 任务类型属于"基础数据"，清空后要重新写回出厂值（否则套用类型时没有可选项）
    ensure_task_type_defaults()
