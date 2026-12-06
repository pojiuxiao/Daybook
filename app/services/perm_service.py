"""业务模块授权（科室 × 人员）判定服务 —— 2026-12-05。

口径（大杨定）：
    users.role = admin / privileged  → 业务模块全放行（沿用原三角色，本服务不改它）
    users.role = user：
        未关联人员                    → 一个模块都没有（页面提示去绑定人员）
        关联人员 staff.role = admin    → 全放行
        关联人员 staff.role = supervisor → 本科室**已开通**的全部模块（督办不受人员层限制）
        关联人员 staff.role = handler   → 本科室已开通 ∩ 本人被授权

一句话：**权限跟着人员走，不跟账号走**。换登录账号不影响权限，人调岗改人员即可。

后台那 7 个权限点（staffs/dicts/types/assets/system/backup/danger）不走这里，
仍由 users.role + user_perms 控制，科室维度不掺和（避免科室能点备份/危险操作）。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models import MODULE_CODES, DeptModule, MODULE_LABELS, Staff, StaffModule

# 每个模块的入口路径（侧栏 / 无权限降级页的「可用模块」卡片都读这里）
MODULE_HOME = {
    "tasks": "/",
    "docs": "/docs",
    "issued": "/issued",
    "assets": "/assets",
    "archive": "/archive",
    "defs": "/defs",
    "print": "/print/center",
}


# ---------------------------------------------------------------- 小工具（兼容 dict 快照与 ORM）

def _field(user, key, default=""):
    if user is None:
        return default
    if isinstance(user, dict):
        v = user.get(key, default)
    else:
        v = getattr(user, key, default)
    return default if v is None else v


def user_role(user) -> str:
    return str(_field(user, "role", "") or "").strip()


def staff_role(user) -> str:
    return str(_field(user, "staff_role", "") or "").strip()


def staff_name(user) -> str:
    return str(_field(user, "staff_name", "") or "").strip()


def dept_name(user) -> str:
    return str(_field(user, "dept", "") or "").strip()


def resolve_staff_id(db: Session, user) -> int:
    """取关联人员 id：优先快照里的 staff_id，没有就按姓名回查（模板/测试里常有只给姓名的）。"""
    sid = _field(user, "staff_id", None)
    try:
        sid = int(sid or 0)
    except (TypeError, ValueError):
        sid = 0
    if sid:
        return sid
    name = staff_name(user)
    if not name:
        return 0
    row = db.query(Staff).filter(Staff.name == name).first()
    return row.id if row else 0


# ---------------------------------------------------------------- 读写授权

def dept_granted(db: Session, dept: str) -> set[str]:
    dept = (dept or "").strip()
    if not dept:
        return set()
    rows = db.query(DeptModule.module).filter(DeptModule.dept == dept).all()
    return {r[0] for r in rows}


def staff_granted(db: Session, staff_id: int) -> set[str]:
    if not staff_id:
        return set()
    rows = db.query(StaffModule.module).filter(StaffModule.staff_id == staff_id).all()
    return {r[0] for r in rows}


def allowed_modules(db: Session, user) -> set[str]:
    """该用户实际可用的业务模块集合（中间件/模板/路由共用这一处判定）。"""
    if not user:
        return set()
    role = user_role(user)
    if role in ("admin", "privileged"):
        return set(MODULE_CODES)
    if role != "user":
        return set()
    srole = staff_role(user)
    if srole == "admin":
        return set(MODULE_CODES)
    if not staff_name(user):
        return set()          # 未关联人员：一个模块都不给
    dept = dept_name(user)
    if not dept:
        return set()
    dm = dept_granted(db, dept)
    if not dm:
        return set()
    if srole == "supervisor":
        return dm             # 督办 = 本科室已开通的全给
    return dm & staff_granted(db, resolve_staff_id(db, user))


def module_allowed(db: Session, user, module: str) -> bool:
    return module in allowed_modules(db, user)


# ---------------------------------------------------------------- 后台授权页用的矩阵

def dept_matrix(db: Session) -> list[dict]:
    """科室 × 模块矩阵：一行一个启用科室。"""
    from app.models import Department

    rows = db.query(Department).order_by(Department.sort, Department.name).all()
    out = []
    for d in rows:
        granted = dept_granted(db, d.name)
        out.append({
            "dept": d.name,
            "active": bool(d.active),
            "modules": [{"code": c, "label": MODULE_LABELS[c], "on": c in granted} for c in MODULE_CODES],
        })
    return out


def staff_matrix(db: Session) -> list[dict]:
    """人员 × 模块矩阵：按科室分组，只列在职人员；督办/管理员行标出来（他们吃科室授权）。"""
    rows = (
        db.query(Staff)
        .filter(Staff.active.is_(True))
        .order_by(Staff.dept, Staff.role, Staff.name)
        .all()
    )
    out = []
    for s in rows:
        granted = staff_granted(db, s.id)
        dm = dept_granted(db, s.dept) if s.dept else set()
        out.append({
            "id": s.id,
            "name": s.name,
            "dept": s.dept,
            "role": s.role,
            "by_dept": s.role in ("supervisor", "admin"),
            "dept_modules": dm,
            "modules": [{"code": c, "label": MODULE_LABELS[c], "on": c in granted} for c in MODULE_CODES],
        })
    return out


def panels(db: Session) -> list[dict]:
    """授权页左右栏数据（2026-12-05）：左边一个科室，点开看本科室人员。

    每段：dept / active / granted（科室已开通）/ modules（勾选态）/ staffs[]
    每名人员：id / name / role / role_label / by_dept（督办/管理员吃科室授权）/
              granted（本人被勾选）/ effective（实际可用）/ modules / effective_labels
    """
    from app.models import Department

    depts = db.query(Department).order_by(Department.sort, Department.name).all()
    staffs = (
        db.query(Staff).filter(Staff.active.is_(True)).order_by(Staff.role, Staff.name).all()
    )
    role_label = {"handler": "办理人", "supervisor": "督办", "admin": "管理员"}
    grouped: dict[str, list] = {}
    for s in staffs:
        grouped.setdefault((s.dept or "").strip(), []).append(s)

    def _pack(s: Staff, dept_mods: set[str]) -> dict:
        g = staff_granted(db, s.id)
        by_dept = s.role in ("supervisor", "admin")
        eff = dept_mods if by_dept else (dept_mods & g)
        return {
            "id": s.id,
            "name": s.name,
            "role": s.role,
            "role_label": role_label.get(s.role, s.role),
            "by_dept": by_dept,
            "granted": sorted(g),
            "effective": sorted(eff),
            "effective_labels": [MODULE_LABELS[c] for c in MODULE_CODES if c in eff],
            "modules": [{"code": c, "label": MODULE_LABELS[c], "on": c in g} for c in MODULE_CODES],
        }

    out: list[dict] = []
    for d in depts:
        dm = dept_granted(db, d.name)
        out.append({
            "dept": d.name,
            "active": bool(d.active),
            "granted": sorted(dm),
            "modules": [{"code": c, "label": MODULE_LABELS[c], "on": c in dm} for c in MODULE_CODES],
            "staffs": [_pack(s, dm) for s in grouped.get(d.name, [])],
        })
    loose = grouped.get("", [])
    if loose:
        out.append({
            "dept": "", "active": True, "granted": [], "modules": [],
            "staffs": [_pack(s, set()) for s in loose],
        })
    return out


def set_dept_modules(db: Session, dept: str, modules) -> None:
    """整体覆盖某科室的模块授权（勾上的留下、没勾的删掉）。"""
    dept = (dept or "").strip()
    if not dept:
        return
    want = {m for m in modules if m in MODULE_CODES}
    have = dept_granted(db, dept)
    for m in have - want:
        db.query(DeptModule).filter(DeptModule.dept == dept, DeptModule.module == m).delete()
    for m in want - have:
        db.add(DeptModule(dept=dept, module=m))


def set_staff_modules(db: Session, staff_id: int, modules) -> None:
    """整体覆盖某人员的模块授权。"""
    if not staff_id:
        return
    want = {m for m in modules if m in MODULE_CODES}
    have = staff_granted(db, staff_id)
    for m in have - want:
        db.query(StaffModule).filter(
            StaffModule.staff_id == staff_id, StaffModule.module == m
        ).delete()
    for m in want - have:
        db.add(StaffModule(staff_id=staff_id, module=m))


def effective_summary(db: Session, user) -> dict:
    """给后台授权页/人员页展示用：这个人为什么有/没有权限。"""
    role = user_role(user)
    if role in ("admin", "privileged") or staff_role(user) == "admin":
        return {"source": "账号角色直通", "modules": list(MODULE_CODES)}
    if not staff_name(user):
        return {"source": "未关联人员", "modules": []}
    if staff_role(user) == "supervisor":
        return {"source": "科室督办（本科室已开通）", "modules": sorted(dept_granted(db, dept_name(user)))}
    mods = sorted(allowed_modules(db, user))
    return {"source": "科室 ∩ 本人授权", "modules": mods}
