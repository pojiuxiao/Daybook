"""迁移（VERSION 0.8.5）：用户表 users 新增关联人员字段，为审核流程铺垫。

- users.staff_id：指向 staffs.id，可空（纯管理账号可以不对应办理人）
- 建**条件唯一索引**：一个人员最多绑定一个登录账号；NULL 不参与唯一性，
  所以"多个账号都不关联人员"仍然合法

列本身在 app/database.py 的 _ensure_columns 里也有兜底（init_db 启动即补），
这里登记为显式迁移是为了可追溯 —— 能明确每个库变更是哪个版本引入的。
两者幂等共存：init_db 先补列，本迁移探测到列已存在就只建索引。
"""
from __future__ import annotations

from sqlalchemy import text

VERSION = "0.8.5"
NAME = "m_0003_users_staff_id"

_COL = ("staff_id", "INTEGER")

# 条件唯一索引：staff_id 为 NULL 的行不参与判重（SQLite 的 UNIQUE 索引本来就允许多个 NULL，
# 但显式写 WHERE 更能表达意图，也方便以后换成部分索引语义）
_IDX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_staff_id "
    "ON users(staff_id) WHERE staff_id IS NOT NULL"
)


def up(conn) -> None:
    cols = [r[1] for r in conn.execute(text("PRAGMA table_info(users)")).fetchall()]
    if _COL[0] not in cols:
        conn.execute(text(f"ALTER TABLE users ADD COLUMN {_COL[0]} {_COL[1]}"))
    conn.execute(text(_IDX))
