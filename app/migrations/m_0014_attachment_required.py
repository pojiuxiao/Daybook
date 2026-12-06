"""迁移：佐证材料项新增「是否必交」列（拆解交付物必交校验用）。

2026-12-02：只加一列，默认 0（选交）。
老库已有的材料项全部视为选交，不会被新的办结校验卡住历史任务；
只有拆解时新勾选的交付物才是必交，办结前必须上传佐证。
"""

VERSION = "0.13.0"
NAME = "m_0014_attachment_required"
ORDER = 14


def up(conn):
    rows = conn.exec_driver_sql("PRAGMA table_info(task_attachments)").fetchall()
    if not rows:
        return  # 全新库：create_all 已按 models.py 新结构建好
    cols = [r[1] for r in rows]
    if "required" not in cols:
        conn.exec_driver_sql(
            "ALTER TABLE task_attachments ADD COLUMN required BOOLEAN NOT NULL DEFAULT 0"
        )
