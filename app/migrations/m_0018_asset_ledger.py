"""资产管理按原型重做：补网络信息、单据数量/来源去向、报废原状态（2026-12-04）。

只加列，不动既有数据：
- assets.ip / assets.mac：网络设备信息（抽屉「网络信息」区）
- asset_move_items.qty / party：单据行数量 + 供应商/领用人（来源去向）
- asset_scraps.before_status：提交报废申请前的资产状态，驳回时精确回滚

状态集同时扩展（borrowed 借用 / pending_scrap 待报废），status 是 VARCHAR(20)，
无需改表结构；老数据 in_stock 仅显示名从「在库」改为「闲置」。
重复执行安全。
"""

VERSION = "0.13"
NAME = "m_0018_asset_ledger"
ORDER = 3

ADD_COLS = {
    "assets": {
        "ip": "VARCHAR(40) NOT NULL DEFAULT ''",
        "mac": "VARCHAR(40) NOT NULL DEFAULT ''",
    },
    "asset_move_items": {
        "qty": "INTEGER NOT NULL DEFAULT 1",
        "party": "VARCHAR(100) NOT NULL DEFAULT ''",
    },
    "asset_scraps": {
        "before_status": "VARCHAR(20) NOT NULL DEFAULT ''",
    },
}


def up(conn) -> None:
    for table, cols in ADD_COLS.items():
        existing = {r[1] for r in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()}
        for col, ddl in cols.items():
            if col not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
