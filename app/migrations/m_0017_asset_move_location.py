"""资产管理：单据明细增加存放位置前后快照（2026-12-04）。

用于「信息变更」「转移调拨」两类单据精确记录变更前后，支持冲销回滚。
只加两列，不改动任何既有业务数据；重复执行安全。
"""

VERSION = "0.13"
NAME = "m_0017_asset_move_location"
ORDER = 2

ADD_COLS = {
    "asset_move_items": {
        "before_location": "VARCHAR(100) NOT NULL DEFAULT ''",
        "to_location": "VARCHAR(100) NOT NULL DEFAULT ''",
    },
}


def up(conn) -> None:
    for table, cols in ADD_COLS.items():
        existing = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()}
        for col, ddl in cols.items():
            if col not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
