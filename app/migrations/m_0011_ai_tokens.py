"""迁移：新增 AI 助手（MCP）专用令牌表 ai_tokens。

2026-11-25：把 MCP 从统一 flow_admin 代理账号改成人手一把的 PAT。
只建新表 + 索引，不改动、不删除任何既有业务数据。

迁移红线：只加列/索引/默认值/校正数据，绝不 DELETE 业务数据、绝不 DROP 业务表。
"""


def up(conn):
    exists = conn.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_tokens'"
    ).fetchone()
    if not exists:
        conn.exec_driver_sql(
            """
            CREATE TABLE ai_tokens (
                id INTEGER NOT NULL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                name VARCHAR(60) NOT NULL DEFAULT '',
                prefix VARCHAR(20) NOT NULL DEFAULT '',
                token_hash VARCHAR(200) NOT NULL DEFAULT '',
                active BOOLEAN NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                last_used_at DATETIME
            )
            """
        )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_ai_tokens_prefix ON ai_tokens (prefix)"
    )
    conn.exec_driver_sql(
        "CREATE INDEX IF NOT EXISTS ix_ai_tokens_user ON ai_tokens (user_id)"
    )
