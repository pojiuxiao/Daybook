"""供应商管理模块：供应商档案、服务人员、保密协议、任务派单（2026-12-22）。

首期 MVP（大杨拍板）：
    嵌进任务管理系统，作为第 8 个业务模块；院内全代办（无供应商登录门户）；
    保密协议一人一份 + 签章扫描件；派单挂在任务下，验收回写任务办理记录。

只建 6 张新表 + 新索引 + 按现状初始化 suppliers 模块授权，绝不改动/删除任何既有业务数据：
    suppliers / supplier_files / supplier_staffs / supplier_ndas / dispatches / dispatch_logs

授权初始化沿用 m_0020 口径「全开」，保证上线当天没人被误关；
之后管理员可在「后台 → 模块授权」按科室/人员收拢（协议扫描件敏感时尤其建议收）。

重复执行安全：全部 IF NOT EXISTS / NOT EXISTS 去重。
迁移红线：只加表/索引/授权行，绝不 DELETE 业务数据、绝不 DROP 业务表。
"""

VERSION = "0.16.1"
NAME = "m_0024_suppliers"
ORDER = 1

STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS suppliers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name VARCHAR(200) NOT NULL DEFAULT '',
        credit_code VARCHAR(50) NOT NULL DEFAULT '',
        category VARCHAR(100) NOT NULL DEFAULT '',
        contact VARCHAR(60) NOT NULL DEFAULT '',
        phone VARCHAR(40) NOT NULL DEFAULT '',
        address VARCHAR(300) NOT NULL DEFAULT '',
        qualification_expiry DATE,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        note TEXT NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_suppliers_status ON suppliers (status)",
    "CREATE INDEX IF NOT EXISTS ix_suppliers_name ON suppliers (name)",
    """
    CREATE TABLE IF NOT EXISTS supplier_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        supplier_id INTEGER NOT NULL DEFAULT 0,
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
    "CREATE INDEX IF NOT EXISTS ix_supplier_files_supplier ON supplier_files (supplier_id)",
    """
    CREATE TABLE IF NOT EXISTS supplier_staffs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        supplier_id INTEGER NOT NULL DEFAULT 0,
        name VARCHAR(60) NOT NULL DEFAULT '',
        role VARCHAR(60) NOT NULL DEFAULT '',
        phone VARCHAR(40) NOT NULL DEFAULT '',
        status VARCHAR(20) NOT NULL DEFAULT 'active',
        entry_permit_expiry DATE,
        note VARCHAR(300) NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_supplier_staffs_supplier ON supplier_staffs (supplier_id)",
    """
    CREATE TABLE IF NOT EXISTS supplier_ndas (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        staff_id INTEGER NOT NULL DEFAULT 0,
        supplier_id INTEGER NOT NULL DEFAULT 0,
        code VARCHAR(60) NOT NULL DEFAULT '',
        signed_on DATE,
        expires_on DATE,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        name VARCHAR(200) NOT NULL DEFAULT '',
        stored_path VARCHAR(300) NOT NULL DEFAULT '',
        note VARCHAR(300) NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_supplier_ndas_staff ON supplier_ndas (staff_id)",
    "CREATE INDEX IF NOT EXISTS ix_supplier_ndas_supplier ON supplier_ndas (supplier_id)",
    """
    CREATE TABLE IF NOT EXISTS dispatches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code VARCHAR(40) NOT NULL DEFAULT '',
        task_id INTEGER NOT NULL DEFAULT 0,
        supplier_id INTEGER NOT NULL DEFAULT 0,
        staff_id INTEGER NOT NULL DEFAULT 0,
        nda_id INTEGER NOT NULL DEFAULT 0,
        status VARCHAR(20) NOT NULL DEFAULT 'pending',
        assigned_by VARCHAR(40) NOT NULL DEFAULT '',
        assigned_at DATETIME,
        due_at DATETIME,
        accepted_at DATETIME,
        finished_at DATETIME,
        accept_note VARCHAR(300) NOT NULL DEFAULT '',
        void_reason VARCHAR(300) NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_dispatches_code ON dispatches (code)",
    "CREATE INDEX IF NOT EXISTS ix_dispatches_task ON dispatches (task_id)",
    "CREATE INDEX IF NOT EXISTS ix_dispatches_supplier ON dispatches (supplier_id)",
    "CREATE INDEX IF NOT EXISTS ix_dispatches_status ON dispatches (status)",
    """
    CREATE TABLE IF NOT EXISTS dispatch_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dispatch_id INTEGER NOT NULL DEFAULT 0,
        action VARCHAR(30) NOT NULL DEFAULT '',
        operator VARCHAR(40) NOT NULL DEFAULT '',
        note VARCHAR(300) NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_dispatch_logs_dispatch ON dispatch_logs (dispatch_id)",
    """
    CREATE TABLE IF NOT EXISTS dept_modules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dept VARCHAR(60) NOT NULL,
        module VARCHAR(20) NOT NULL,
        CONSTRAINT uq_dept_module UNIQUE (dept, module)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS staff_modules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        staff_id INTEGER NOT NULL REFERENCES staffs(id),
        module VARCHAR(20) NOT NULL,
        CONSTRAINT uq_staff_module UNIQUE (staff_id, module)
    )
    """,
]


def up(conn) -> None:
    for sql in STATEMENTS:
        conn.exec_driver_sql(sql)

    # 按现状初始化：所有科室全开、所有人员全勾（与 m_0020 一致），避免上线当天没人能用
    conn.exec_driver_sql(
        """
        INSERT INTO dept_modules (dept, module)
        SELECT d.name, 'suppliers' FROM departments d
        WHERE NOT EXISTS (
            SELECT 1 FROM dept_modules x WHERE x.dept = d.name AND x.module = 'suppliers'
        )
        """
    )
    conn.exec_driver_sql(
        """
        INSERT INTO staff_modules (staff_id, module)
        SELECT s.id, 'suppliers' FROM staffs s
        WHERE NOT EXISTS (
            SELECT 1 FROM staff_modules x WHERE x.staff_id = s.id AND x.module = 'suppliers'
        )
        """
    )
