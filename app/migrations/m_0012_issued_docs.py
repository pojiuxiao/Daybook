"""迁移：新增发文模块（issued_docs / issued_files）+ 科室 can_issue 授权列。

2026-11-30：发文 → 来文导入链路。只建新表 + 补列 + 加索引，
不改动、不删除任何既有业务数据（迁移红线）。

create_all 会按 models.py 的新结构直接建新表；本迁移负责老库：
- departments 缺 can_issue → 补列（默认 0，即所有科室默认无发文权限）；
- issued_docs / issued_files 不存在 → 建表（结构与 models.py 一致）。
"""


def up(conn):
    # 1. 科室发文授权列（默认关闭，保持老库行为不变）
    cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(departments)").fetchall()]
    if "can_issue" not in cols:
        conn.exec_driver_sql(
            "ALTER TABLE departments ADD COLUMN can_issue BOOLEAN NOT NULL DEFAULT 0"
        )

    # 2. 发文主表
    exists = conn.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='issued_docs'"
    ).fetchone()
    if not exists:
        conn.exec_driver_sql(
            """
            CREATE TABLE issued_docs (
                id INTEGER NOT NULL PRIMARY KEY,
                doc_no VARCHAR(80) NOT NULL DEFAULT '',
                title VARCHAR(300) NOT NULL,
                issuer_dept VARCHAR(60) NOT NULL DEFAULT '',
                receive_depts VARCHAR(500) NOT NULL DEFAULT '',
                issue_date DATE,
                deadline DATE,
                secrecy VARCHAR(20) NOT NULL DEFAULT '内部',
                urgency VARCHAR(20) NOT NULL DEFAULT '普通',
                importance VARCHAR(20) NOT NULL DEFAULT '一般',
                summary TEXT NOT NULL DEFAULT '',
                remark TEXT NOT NULL DEFAULT '',
                created_by VARCHAR(40) NOT NULL DEFAULT '',
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                source_doc_id INTEGER
            )
            """
        )

    # 3. 发文附件表
    exists = conn.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='issued_files'"
    ).fetchone()
    if not exists:
        conn.exec_driver_sql(
            """
            CREATE TABLE issued_files (
                id INTEGER NOT NULL PRIMARY KEY,
                issued_id INTEGER NOT NULL REFERENCES issued_docs(id),
                name VARCHAR(300) NOT NULL,
                stored_path VARCHAR(400) NOT NULL DEFAULT '',
                ext VARCHAR(20) NOT NULL DEFAULT '',
                size INTEGER NOT NULL DEFAULT 0,
                category VARCHAR(20) NOT NULL DEFAULT 'original',
                content_type VARCHAR(120) NOT NULL DEFAULT '',
                checksum VARCHAR(40) NOT NULL DEFAULT '',
                note VARCHAR(300) NOT NULL DEFAULT '',
                uploader VARCHAR(40) NOT NULL DEFAULT '',
                uploaded_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_issued_files_issued ON issued_files (issued_id)"
    )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_issued_docs_dept ON issued_docs (issuer_dept)"
    )
