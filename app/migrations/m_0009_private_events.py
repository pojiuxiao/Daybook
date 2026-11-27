"""迁移（VERSION 0.9.x）：事件与任务增加「私密」可见性字段。

- incoming_docs 增加 is_private（布尔）、allowed_viewers（可查看用户名，逗号分隔）
- tasks 增加 is_private、allowed_viewers、created_by（继承自私密事件）

语义：私密事件仅「登记人本人 + 指定用户」可见，管理员全局可见；
拆解出的任务继承同一套限制。幂等：PRAGMA 探测后加列，重跑不报错。
该列在 app/database.py 的 _ensure_columns 里也有兜底（init_db 启动即补）。
"""

from __future__ import annotations

from sqlalchemy import text

VERSION = "0.9.9"
NAME = "m_0009_private_events"


def up(conn) -> None:
    doc_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(incoming_docs)")).fetchall()]
    if "is_private" not in doc_cols:
        conn.execute(text("ALTER TABLE incoming_docs ADD COLUMN is_private BOOLEAN NOT NULL DEFAULT 0"))
    if "allowed_viewers" not in doc_cols:
        conn.execute(text("ALTER TABLE incoming_docs ADD COLUMN allowed_viewers VARCHAR(400) NOT NULL DEFAULT ''"))

    task_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tasks)")).fetchall()]
    if "is_private" not in task_cols:
        conn.execute(text("ALTER TABLE tasks ADD COLUMN is_private BOOLEAN NOT NULL DEFAULT 0"))
    if "allowed_viewers" not in task_cols:
        conn.execute(text("ALTER TABLE tasks ADD COLUMN allowed_viewers VARCHAR(400) NOT NULL DEFAULT ''"))
    if "created_by" not in task_cols:
        conn.execute(text("ALTER TABLE tasks ADD COLUMN created_by VARCHAR(40) NOT NULL DEFAULT ''"))
