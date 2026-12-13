"""Jinja2 模板环境（全局变量与过滤器）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app import APP_NAME, __version__
from app.models import (
    IMPORTANCE_COLORS,
    IMPORTANCE_LEVELS,
    LEVEL_COLOR_FALLBACK,
    level_color,
    PERIOD_LABELS,
    PERM_LABELS,
    PRIORITY_LABELS,
    RELATION_LABELS,
    SECRECY_BG_COLORS,
    SECRECY_COLORS,
    STATUS_FLOW,
    STATUS_LABELS,
    STATUS_TONE,
    URGENCY_COLORS,
    USER_ROLE_LABELS,
)

BASE_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def asset_url(path: str) -> str:
    """静态资源 URL，带文件 mtime 版本号。

    为什么需要：/static/css/app.css 这种固定 URL 在升级换文件后，
    浏览器（或中间代理）可能继续用旧缓存副本，表现为「模板新了、样式还是旧的」
    —— 图例色块不出来、标题底色不出来。带上 mtime 后 URL 随文件变化，
    浏览器必然重新拉取。文件不存在时回退 0，不影响页面渲染。
    """
    clean = path.lstrip("/")
    try:
        ver = int((STATIC_DIR / clean).stat().st_mtime)
    except OSError:
        ver = 0
    return f"/static/{clean}?v={ver}"


# ---------------------------------------------------------------- 过滤器


def fmt_date(value, default: str = "—") -> str:
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    return value or default


def fmt_md(value, default: str = "—") -> str:
    if isinstance(value, (date, datetime)):
        return value.strftime("%m-%d")
    return value or default


def fmt_dt(value, default: str = "—") -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return fmt_date(value, default)


templates.env.filters["d"] = fmt_date
templates.env.filters["md"] = fmt_md
templates.env.filters["dt"] = fmt_dt


# ---------------------------------------------------------------- 全局变量


def _today() -> date:
    return date.today()


def nav_counts() -> dict:
    """侧边栏待办角标（每次渲染时现算，数据量小可接受）。"""
    from app.database import SessionLocal
    from app.models import Task
    from app.services.task_service import OPEN_STATUS

    db = SessionLocal()
    try:
        rows = db.query(Task).filter(Task.status.in_(OPEN_STATUS)).all()
        today = date.today()
        return {
            "open": len(rows),
            "overdue": sum(1 for t in rows if t.is_overdue),
            "due_soon": sum(
                1 for t in rows if t.due_date and today <= t.due_date <= today + timedelta(days=3)
            ),
        }
    except Exception:
        return {"open": 0, "overdue": 0, "due_soon": 0}
    finally:
        db.close()


def can_use(request, module: str) -> bool:
    """业务模块授权（2026-12-05）：模板里判侧栏入口/按钮用。

    权限由中间件一次算好放在 request.state.modules，优先读它；
    没有（比如模板被单独渲染）就现算一遍。异常一律按无权限处理。
    """
    mods = getattr(request.state, "modules", None)
    if mods is not None:
        return module in mods
    user = getattr(request.state, "user", None)
    if not user:
        return False
    from app.database import SessionLocal
    from app.services import perm_service

    db = SessionLocal()
    try:
        return perm_service.module_allowed(db, user, module)
    except Exception:
        return False
    finally:
        db.close()


def can_issue(user) -> bool:
    """当前用户能否发文（2026-11-30，2026-12-05 改走模块授权）。

    历史上是「本科室 departments.can_issue=1」，现在统一成 `issued` 模块：
    科室开通 ∩ 人员被授权（督办自动拥有本科室已开通模块），管理员/特权直通。
    查询不到一律 False（宁可少显示入口，不可越权）。
    """
    if not user:
        return False
    from app.database import SessionLocal
    from app.services import perm_service

    db = SessionLocal()
    try:
        return perm_service.module_allowed(db, user, "issued")
    except Exception:
        return False
    finally:
        db.close()


def pending_issued(user) -> dict:
    """顶部消息条：当前用户所在科室有几份发文还没带入成事件。

    模板全局函数，每个页面渲染时现算；查询失败一律按 0 处理，绝不让提醒条
    把正常页面搞崩。口径与「从发文导入」一致（app.services.issued_service）。
    """
    if not user:
        return {"count": 0, "latest": ""}
    from app.database import SessionLocal
    from app.services.issued_service import pending_receipts

    db = SessionLocal()
    try:
        rows = pending_receipts(db, user)
        # 最新的排前面：日期倒序、同日按 id 倒序
        rows.sort(key=lambda r: (r.issue_date or date.min, r.id), reverse=True)
        return {"count": len(rows), "latest": rows[0].title if rows else ""}
    except Exception:
        return {"count": 0, "latest": ""}
    finally:
        db.close()


def dict_options(kind: str) -> list[dict]:
    """从字典表读某类可选项（只取启用项，按 sort 排序）。

    供登记表单渲染下拉框用。表还没建 / 该分类没有数据时，回退到出厂默认值，
    保证下拉框永远不会变成空白（否则用户根本没法登记）。
    后台管理里新增的取值，这里立刻就能读到，无需改代码。
    """
    from app.database import SessionLocal
    from app.models import DictItem

    db = SessionLocal()
    try:
        rows = (
            db.query(DictItem)
            .filter(DictItem.kind == kind, DictItem.active.is_(True))
            .order_by(DictItem.sort, DictItem.id)
            .all()
        )
        if rows:
            return [
                {"code": r.code, "label": r.label or r.code, "is_default": r.is_default}
                for r in rows
            ]
    except Exception:
        pass
    finally:
        db.close()

    from app.services.admin_service import DICT_DEFAULTS

    return [
        {"code": label, "label": label, "is_default": is_default}
        for label, is_default in DICT_DEFAULTS.get(kind, [])
    ]


templates.env.globals.update(
    nav_counts=nav_counts,
    can_use=can_use,
    can_issue=can_issue,
    pending_issued=pending_issued,
    dict_options=dict_options,
    asset_url=asset_url,
    APP_NAME=APP_NAME,
    APP_VERSION=__version__,
    STATUS_LABELS=STATUS_LABELS,
    STATUS_TONE=STATUS_TONE,
    STATUS_FLOW=STATUS_FLOW,
    PRIORITY_LABELS=PRIORITY_LABELS,
    PERIOD_LABELS=PERIOD_LABELS,
    RELATION_LABELS=RELATION_LABELS,
    USER_ROLE_LABELS=USER_ROLE_LABELS,
    PERM_LABELS=PERM_LABELS,
    # 台账图例配色（图例与表格色标共用）
    level_color=level_color,
    IMPORTANCE_LEVELS=IMPORTANCE_LEVELS,
    SECRECY_COLORS=SECRECY_COLORS,
    SECRECY_BG_COLORS=SECRECY_BG_COLORS,
    URGENCY_COLORS=URGENCY_COLORS,
    IMPORTANCE_COLORS=IMPORTANCE_COLORS,
    LEVEL_COLOR_FALLBACK=LEVEL_COLOR_FALLBACK,
    today=_today,
)
