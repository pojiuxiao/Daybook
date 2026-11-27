"""操作日志（审计）写入器。

约定：

- `log()` **不提交事务**，跟随调用方。业务写失败时日志也不落，不会留下
  "记了一条但其实没改"的假账。
- `diff_fields()` 负责把字段前后值拼成一句话，解决原来只记"修改了责任人"、
  却不记"原来是谁"的问题。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping

from sqlalchemy.orm import Session

from app.models import OpLog


MAX_FMT_LEN = 80


def fmt(value: Any) -> str:
    """把一个字段值变成人能读的短文本（超长截断，别让审计页被一段正文撑爆）。"""
    if value is None:
        return "（空）"
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    if not text:
        return "（空）"
    if len(text) > MAX_FMT_LEN:
        return text[:MAX_FMT_LEN] + "…"
    return text


def diff_fields(
    old: Mapping[str, Any], new: Mapping[str, Any], labels: Mapping[str, str]
) -> str:
    """只列出真正变化的字段。

    labels 用有序映射（dict 保持插入顺序），拼出来的先后就是字段的业务顺序。
    """
    bits: list[str] = []
    for key, label in labels.items():
        if old.get(key) == new.get(key):
            continue
        bits.append(f"{label}：{fmt(old.get(key))} → {fmt(new.get(key))}")
    return "；".join(bits)


def log(
    db: Session,
    *,
    entity: str,
    entity_id: int = 0,
    entity_label: str = "",
    action: str = "update",
    summary: str = "",
    detail: str = "",
    operator: str = "",
) -> OpLog:
    """记一条审计日志（不 commit，由调用方统一提交）。"""
    row = OpLog(
        entity=entity,
        entity_id=entity_id or 0,
        entity_label=(entity_label or "")[:200],
        action=action,
        summary=(summary or "")[:300],
        detail=detail or "",
        operator=operator or "",
    )
    db.add(row)
    return row
