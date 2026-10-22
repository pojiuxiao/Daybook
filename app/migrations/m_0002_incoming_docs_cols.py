"""迁移（VERSION 0.8.2）：事件表 incoming_docs 新增重要程度与登记者字段。

- incoming_docs.importance：一般/重要/紧急，台账与事件列表标题底色区分
- incoming_docs.created_by：登记者用户名，只有本人或管理员可修改事件内容

这两个列在 app/database.py 的 _ensure_columns 里也有兜底（init_db 启动即补），
这里登记为显式迁移是为了「可追溯」——能明确每个库变更是哪个版本引入的。
两者幂等共存：_ensure_columns 先补列，本迁移探测到已存在则跳过，不会重复 ALTER。
"""
from __future__ import annotations

from sqlalchemy import text

VERSION = "0.8.2"
NAME = "m_0002_incoming_docs_cols"

_COLS = {
    "importance": "VARCHAR(20) NOT NULL DEFAULT '一般'",
    "created_by": "VARCHAR(40) NOT NULL DEFAULT ''",
}


def up(conn) -> None:
    cols = [r[1] for r in conn.execute(text("PRAGMA table_info(incoming_docs)")).fetchall()]
    for col, ddl in _COLS.items():
        if col not in cols:
            conn.execute(text(f"ALTER TABLE incoming_docs ADD COLUMN {col} {ddl}"))
