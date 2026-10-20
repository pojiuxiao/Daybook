"""首个迁移（VERSION 0.8.0）：补齐外键索引。

为什么做这件事：SQLAlchemy 的 create_all 不会给外键自动建索引。本项目大量按
task_id / doc_id / def_id 等外键查询（台账列表、详情、归档、办理记录），大表上
没索引会全表扫描。这里用 `CREATE INDEX IF NOT EXISTS`，幂等、可重复执行。

后续版本的库变更：在本目录新增一个 `m_XXXX_名称.py`，暴露 VERSION / NAME / up(conn)，
引擎会自动按顺序执行未执行过的迁移。例：

    VERSION = "0.9.0"
    NAME = "m_0002_add_tasks_archived_at"
    def up(conn):
        # SQLite 不支持 ADD COLUMN IF NOT EXISTS，先探测
        cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tasks)")).fetchall()]
        if "archived_at" not in cols:
            conn.execute(text("ALTER TABLE tasks ADD COLUMN archived_at TEXT"))
"""
from __future__ import annotations

from sqlalchemy import text

VERSION = "0.8.0"
NAME = "m_0001_fk_indexes"

# (索引名, 表, 列)
_INDEXES = [
    ("ix_tasks_doc_id", "tasks", "doc_id"),
    ("ix_tasks_def_id", "tasks", "def_id"),
    ("ix_tasks_parent_id", "tasks", "parent_id"),
    ("ix_tasks_type_id", "tasks", "type_id"),
    ("ix_task_phases_task_id", "task_phases", "task_id"),
    ("ix_task_logs_task_id", "task_logs", "task_id"),
    ("ix_task_attachments_task_id", "task_attachments", "task_id"),
    ("ix_task_files_task_id", "task_files", "task_id"),
    ("ix_task_files_attachment_id", "task_files", "attachment_id"),
    ("ix_doc_files_doc_id", "doc_files", "doc_id"),
    ("ix_user_perms_user_id", "user_perms", "user_id"),
    ("ix_task_type_steps_type_id", "task_type_steps", "type_id"),
]


def up(conn) -> None:
    for idx, table, col in _INDEXES:
        conn.execute(text(f"CREATE INDEX IF NOT EXISTS {idx} ON {table} ({col})"))
