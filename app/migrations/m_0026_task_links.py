"""任务内容关联：新增 task_links 表（无向边，双向可查）。

背景：任务链（tasks.parent_id）只描述「派生整改」这类父子关系；有些任务
彼此没有派生关系，但内容上互相关联，回头查看时希望能一键跳到对方。

表设计：
    task_links(task_id, related_id, note, created_by, created_at)
    · 规范化存一条无向边：task_id 恒为较小 id，related_id 恒为较大 id；
      查询时 WHERE task_id = :tid OR related_id = :tid，两端等价。
    · 唯一约束 (task_id, related_id) + CHECK (task_id < related_id)，
      保证不会自己关联自己或重复建边。
    · related_id 单独建索引，反向查询也走索引。

只建 1 张新表 + 2 个索引，绝不改动/删除任何既有业务数据。
重复执行安全（全部 IF NOT EXISTS）。
迁移红线：只加表/索引，绝不 DELETE 业务数据、绝不 DROP 业务表。
"""

VERSION = "0.17.1"
NAME = "m_0026_task_links"
ORDER = 1

STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS task_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id INTEGER NOT NULL REFERENCES tasks(id),
        related_id INTEGER NOT NULL REFERENCES tasks(id),
        note VARCHAR(200) NOT NULL DEFAULT '',
        created_by VARCHAR(40) NOT NULL DEFAULT '',
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CONSTRAINT uq_task_links_pair UNIQUE (task_id, related_id),
        CONSTRAINT ck_task_links_order CHECK (task_id < related_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_task_links_related ON task_links (related_id)",
]


def up(conn) -> None:
    for sql in STATEMENTS:
        conn.exec_driver_sql(sql)
