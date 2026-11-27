"""AI 助手令牌（PAT）的后台支撑：签发、一次性展示、撤销、列表。

明文令牌只在签发后的一次展示里可见：
- 不写数据库（库里只有 prefix + PBKDF2 哈希）；
- 不塞 URL 查询参数（避免留在浏览器历史和服务日志里）；
- 存在进程内存，5 分钟过期，读一次即删。服务重启后未读的明文直接作废。

撤销后立即生效：MCP 每次调用都重验令牌 active 与用户 active。
"""

from __future__ import annotations

import time
from datetime import datetime

from sqlalchemy.orm import Session

from app.auth import create_ai_token, revoke_ai_token
from app.models import AiToken, User

_REVEAL: dict[int, tuple[str, float]] = {}
_REVEAL_TTL = 300  # 5 分钟


def issue(db: Session, user_id: int, name: str = "") -> AiToken:
    """签发令牌并登记一次性展示内容。返回记录（明文请用 reveal 取）。"""
    rec, plain = create_ai_token(db, user_id, name)
    _REVEAL[rec.id] = (plain, time.time() + _REVEAL_TTL)
    return rec


def reveal(token_id: int | None) -> str | None:
    """取走并清除一次性明文；不存在或已过期返回 None。"""
    if not token_id:
        return None
    item = _REVEAL.pop(token_id, None)
    if not item:
        return None
    plain, expire = item
    return plain if time.time() < expire else None


def revoke(db: Session, token_id: int, *, user_id: int | None = None) -> bool:
    """撤销令牌。传 user_id 时强制只能撤自己的。"""
    _REVEAL.pop(token_id, None)
    return revoke_ai_token(db, token_id, user_id=user_id)


def list_tokens(db: Session, *, user_id: int | None = None) -> list[tuple[AiToken, User]]:
    """令牌列表（含所属用户）。传 user_id 时只看该用户自己的。"""
    q = db.query(AiToken, User).join(User, AiToken.user_id == User.id)
    if user_id is not None:
        q = q.filter(AiToken.user_id == user_id)
    return q.order_by(AiToken.id.desc()).all()
