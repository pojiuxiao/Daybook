"""任务加「外部引用键」external_ref（REST API v1.1.0 对接用）。

WorkMG 等外部系统把本地任务主键写进来（形如 workmg:42）做幂等键：
网络超时重试时凭它认出已建过的任务，避免造重复任务。

只加列 + 唯一索引，不动任何既有数据：
    tasks.external_ref VARCHAR(100) NULL
    CREATE UNIQUE INDEX ix_tasks_external_ref ON tasks(external_ref)

关键：列可空、不加 NOT NULL DEFAULT ''。SQLite 唯一索引里 NULL 互不冲突，
所以网页手工建的任务（external_ref 留空）可以任意多条，不会被唯一约束卡住。
只有真正写了值的外部任务才参与去重。

迁移红线：只加列/索引，绝不 DELETE 业务数据、绝不 DROP 业务表。
重复执行安全（PRAGMA table_info + IF NOT EXISTS 双重保护）。
"""

VERSION = "0.15.1"
NAME = "m_0023_task_external_ref"
ORDER = 8

TABLE = "tasks"
COLUMN = "external_ref"
DDL = "VARCHAR(100) NULL"
INDEX = "ix_tasks_external_ref"


def up(conn) -> None:
    existing = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({TABLE})").fetchall()}
    if COLUMN not in existing:
        conn.exec_driver_sql(f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} {DDL}")
    conn.exec_driver_sql(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX} ON {TABLE} ({COLUMN})"
    )
