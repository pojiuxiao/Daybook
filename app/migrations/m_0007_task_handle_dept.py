"""迁移（VERSION 0.9.0）：任务增加「办理科室」字段。

- tasks 增加 handle_dept 列：任务实际承办的科室（与责任科室、配合科室区分——
  责任科室负总责、配合科室协办、办理科室是真正动手办的那个科）。

幂等：PRAGMA 探测后加列，重跑不报错。该列在 app/database.py 的 _ensure_columns
里也有兜底（init_db 启动即补），这里登记为显式迁移是为了可追溯。
"""

from __future__ import annotations

from sqlalchemy import text

VERSION = "0.9.0"
NAME = "m_0007_task_handle_dept"


def up(conn) -> None:
    cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tasks)")).fetchall()]
    if "handle_dept" not in cols:
        conn.execute(text("ALTER TABLE tasks ADD COLUMN handle_dept VARCHAR(60) NOT NULL DEFAULT ''"))
