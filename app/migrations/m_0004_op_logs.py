"""迁移（VERSION 0.8.5）：新增操作日志表 op_logs（审计用）。

为什么要这张表：

- 原来只有 `task_logs`（办理痕迹，跟着一件任务走，还会打印上纸）。事件和账号
  根本没有"任务"可挂，塞进去只能造假 task_id。
- 于是"谁把密级从秘密改成公开"、"谁给这个账号加了权限"这类问题查不到。
- 现在事件 / 任务 / 账号三类编辑动作统一写 `op_logs`，并且记**字段前后值**。

表结构由 `Base.metadata.create_all` 在 init_db 时自动建；本迁移负责在**已有库**
上显式补建并建索引，保证只跑迁移、不重启服务也能得到同样结构。幂等，可重复执行。
"""
from __future__ import annotations

from sqlalchemy import text

VERSION = "0.8.5"
NAME = "m_0004_op_logs"

_DDL = """
CREATE TABLE IF NOT EXISTS op_logs (
    id INTEGER NOT NULL PRIMARY KEY,
    entity VARCHAR(20) NOT NULL DEFAULT '',
    entity_id INTEGER NOT NULL DEFAULT 0,
    entity_label VARCHAR(200) NOT NULL DEFAULT '',
    action VARCHAR(20) NOT NULL DEFAULT 'update',
    summary VARCHAR(300) NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    operator VARCHAR(60) NOT NULL DEFAULT '',
    created_at DATETIME NOT NULL
)
"""


def up(conn) -> None:
    conn.execute(text(_DDL))
    # 按对象查某一条的改动历史；按时间倒序翻最新一页 —— 这两个是实际会用到的查询
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_op_logs_entity ON op_logs(entity, entity_id)")
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_op_logs_created ON op_logs(created_at)")
    )
