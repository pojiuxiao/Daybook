"""迁移：任务表新增「催办」相关字段。

v0.9.x 起的催办功能需要记录催办次数、最近催办时间、最近催办人。
这里登记为显式迁移是为了可追溯——能明确每个库变更是哪个版本引入的。
"""


def up(conn):
    cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(tasks)").fetchall()]
    if "urge_count" not in cols:
        conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN urge_count INTEGER NOT NULL DEFAULT 0")
    if "last_urge_at" not in cols:
        conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN last_urge_at DATETIME")
    if "urged_by" not in cols:
        conn.exec_driver_sql("ALTER TABLE tasks ADD COLUMN urged_by VARCHAR(40) NOT NULL DEFAULT ''")
