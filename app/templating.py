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
    dict_options=dict_options,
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
    IMPORTANCE_LEVELS=IMPORTANCE_LEVELS,
    SECRECY_COLORS=SECRECY_COLORS,
    SECRECY_BG_COLORS=SECRECY_BG_COLORS,
    URGENCY_COLORS=URGENCY_COLORS,
    IMPORTANCE_COLORS=IMPORTANCE_COLORS,
    LEVEL_COLOR_FALLBACK=LEVEL_COLOR_FALLBACK,
    today=_today,
)
