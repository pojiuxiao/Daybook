"""v0.13 资产模块 v2：出入库单据化（2026-12-04）。

只加新表和列，绝不改动/删除任何既有业务数据。正式库资产表当前为空，
本迁移对老库也安全 —— 存量资产保持原状态，老数据不强行补单据。
重复执行安全（全部 IF NOT EXISTS / ALTER 前查列）。
"""

VERSION = "0.13"
NAME = "m_0016_asset_moves"
ORDER = 1

STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS asset_moves (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code VARCHAR(40) NOT NULL DEFAULT '',
        kind VARCHAR(20) NOT NULL DEFAULT 'purchase',
        direction VARCHAR(4) NOT NULL DEFAULT 'in',
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        move_date DATE,
        expected_return DATE,
        reason VARCHAR(500) NOT NULL DEFAULT '',
        operator VARCHAR(40) NOT NULL DEFAULT '',
        approver VARCHAR(40) NOT NULL DEFAULT '',
        approve_date DATE,
        reject_reason VARCHAR(300) NOT NULL DEFAULT '',
        cancel_reason VARCHAR(300) NOT NULL DEFAULT '',
        reverse_of INTEGER,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_asset_moves_code ON asset_moves (code)",
    "CREATE INDEX IF NOT EXISTS ix_asset_moves_kind ON asset_moves (kind)",
    "CREATE INDEX IF NOT EXISTS ix_asset_moves_status ON asset_moves (status)",
    "CREATE INDEX IF NOT EXISTS ix_asset_moves_date ON asset_moves (move_date)",
    """
    CREATE TABLE IF NOT EXISTS asset_move_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        move_id INTEGER NOT NULL DEFAULT 0,
        asset_id INTEGER NOT NULL DEFAULT 0,
        before_status VARCHAR(20) NOT NULL DEFAULT '',
        after_status VARCHAR(20) NOT NULL DEFAULT '',
        before_dept VARCHAR(60) NOT NULL DEFAULT '',
        before_custodian VARCHAR(40) NOT NULL DEFAULT '',
        before_expected DATE,
        to_dept VARCHAR(60) NOT NULL DEFAULT '',
        to_user VARCHAR(40) NOT NULL DEFAULT '',
        note VARCHAR(300) NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_asset_move_items_move ON asset_move_items (move_id)",
    "CREATE INDEX IF NOT EXISTS ix_asset_move_items_asset ON asset_move_items (asset_id)",
]


ADD_COLS = {
    "assets": {
        "expected_return": "DATE",
        "last_move_id": "INTEGER",
    },
    "asset_repairs": {
        "send_move_id": "INTEGER",
        "back_move_id": "INTEGER",
    },
    "asset_scraps": {
        "move_id": "INTEGER",
    },
}


def up(conn) -> None:
    for sql in STATEMENTS:
        conn.exec_driver_sql(sql)
    for table, cols in ADD_COLS.items():
        existing = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()}
        for col, ddl in cols.items():
            if col not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
