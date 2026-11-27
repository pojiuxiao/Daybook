"""迁移（VERSION 0.9.0）：审核模式配置与会签支撑。

- 新建 settings 表：存「后台可改、重启不丢」的全局配置，首项是 approval_mode（self/strict）。
- 新建 task_approvals 表：严审模式下各相关科室督办人的会签留痕。
- tasks 增加 submitted_by 列：谁提交的审核，用于严审模式排除「自己审自己」。

幂等：CREATE TABLE IF NOT EXISTS + PRAGMA 探测后加列，重跑不报错。
这三个结构在 app/database.py 的 _ensure_columns 里也有兜底（init_db 启动即建/补），
这里登记为显式迁移是为了可追溯——能明确每个库变更是哪个版本引入的。
"""

from __future__ import annotations

from sqlalchemy import text

VERSION = "0.9.0"
NAME = "m_0006_settings_and_approvals"


def up(conn) -> None:
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS settings ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL DEFAULT '', "
            "value_type TEXT NOT NULL DEFAULT 'str', "
            "label TEXT NOT NULL DEFAULT '', "
            "remark TEXT NOT NULL DEFAULT ''"
            ")"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS task_approvals ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "task_id INTEGER NOT NULL, "
            "dept TEXT NOT NULL DEFAULT '', "
            "approver_id INTEGER, "
            "approver_name TEXT NOT NULL DEFAULT '', "
            "decision TEXT NOT NULL DEFAULT 'approved', "
            "comment TEXT NOT NULL DEFAULT '', "
            "created_at DATETIME"
            ")"
        )
    )

    cols = [r[1] for r in conn.execute(text("PRAGMA table_info(tasks)")).fetchall()]
    if "submitted_by" not in cols:
        conn.execute(text("ALTER TABLE tasks ADD COLUMN submitted_by INTEGER"))
