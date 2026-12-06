"""v0.13 资产管理模块：资产主档 + 流转日志 + 维修单 + 报废单 + 附件。

2026-12-04。只建新表和新索引，绝不改动/删除任何既有业务数据。

说明：create_all 已按模型建好这些表，本迁移再做一次 IF NOT EXISTS 是双保险 ——
即便某个老库因为启动顺序没跑到 create_all，也能靠迁移补齐，不会缺表报错。
重复执行安全。
"""

VERSION = "0.13"
NAME = "m_0015_assets"
ORDER = 0

STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS assets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code VARCHAR(40) NOT NULL DEFAULT '',
        name VARCHAR(120) NOT NULL DEFAULT '',
        category VARCHAR(60) NOT NULL DEFAULT '',
        brand VARCHAR(60) NOT NULL DEFAULT '',
        model VARCHAR(80) NOT NULL DEFAULT '',
        sn VARCHAR(80) NOT NULL DEFAULT '',
        spec VARCHAR(300) NOT NULL DEFAULT '',
        purchase_date DATE,
        purchase_price VARCHAR(30) NOT NULL DEFAULT '',
        supplier VARCHAR(100) NOT NULL DEFAULT '',
        warranty_until DATE,
        dept VARCHAR(60) NOT NULL DEFAULT '',
        location VARCHAR(100) NOT NULL DEFAULT '',
        status VARCHAR(20) NOT NULL DEFAULT 'in_stock',
        custodian VARCHAR(40) NOT NULL DEFAULT '',
        custodian_since DATE,
        remark VARCHAR(500) NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        created_by VARCHAR(40) NOT NULL DEFAULT ''
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_assets_code ON assets (code)",
    "CREATE INDEX IF NOT EXISTS ix_assets_dept ON assets (dept)",
    "CREATE INDEX IF NOT EXISTS ix_assets_status ON assets (status)",
    "CREATE INDEX IF NOT EXISTS ix_assets_custodian ON assets (custodian)",
    """
    CREATE TABLE IF NOT EXISTS asset_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_id INTEGER NOT NULL DEFAULT 0,
        action VARCHAR(20) NOT NULL DEFAULT 'edit',
        detail VARCHAR(500) NOT NULL DEFAULT '',
        from_dept VARCHAR(60) NOT NULL DEFAULT '',
        to_dept VARCHAR(60) NOT NULL DEFAULT '',
        from_user VARCHAR(40) NOT NULL DEFAULT '',
        to_user VARCHAR(40) NOT NULL DEFAULT '',
        operator VARCHAR(40) NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_asset_logs_asset ON asset_logs (asset_id)",
    """
    CREATE TABLE IF NOT EXISTS asset_repairs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_id INTEGER NOT NULL DEFAULT 0,
        fault VARCHAR(500) NOT NULL DEFAULT '',
        reported_by VARCHAR(40) NOT NULL DEFAULT '',
        report_date DATE,
        vendor VARCHAR(100) NOT NULL DEFAULT '',
        cost VARCHAR(30) NOT NULL DEFAULT '',
        result VARCHAR(500) NOT NULL DEFAULT '',
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        finished_date DATE,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_asset_repairs_asset ON asset_repairs (asset_id)",
    """
    CREATE TABLE IF NOT EXISTS asset_scraps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_id INTEGER NOT NULL DEFAULT 0,
        reason VARCHAR(500) NOT NULL DEFAULT '',
        applied_by VARCHAR(40) NOT NULL DEFAULT '',
        apply_date DATE,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        approver VARCHAR(40) NOT NULL DEFAULT '',
        approve_date DATE,
        reject_reason VARCHAR(300) NOT NULL DEFAULT '',
        disposal_method VARCHAR(100) NOT NULL DEFAULT '',
        disposal_date DATE,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_asset_scraps_asset ON asset_scraps (asset_id)",
    """
    CREATE TABLE IF NOT EXISTS asset_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_id INTEGER NOT NULL DEFAULT 0,
        name VARCHAR(200) NOT NULL DEFAULT '',
        stored_path VARCHAR(300) NOT NULL DEFAULT '',
        ext VARCHAR(20) NOT NULL DEFAULT '',
        size INTEGER NOT NULL DEFAULT 0,
        content_type VARCHAR(100) NOT NULL DEFAULT '',
        checksum VARCHAR(64) NOT NULL DEFAULT '',
        category VARCHAR(20) NOT NULL DEFAULT 'other',
        uploader VARCHAR(40) NOT NULL DEFAULT '',
        uploaded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_asset_files_asset ON asset_files (asset_id)",
]


def up(conn) -> None:
    for sql in STATEMENTS:
        conn.exec_driver_sql(sql)
