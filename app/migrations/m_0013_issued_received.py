"""迁移：发文表新增「已接收科室」回执列（顶部未接收来文提醒用）。

2026-11-30：只加一列、默认值空字符串，不改任何既有业务数据。
老库里已有的发文全部视为「还没有科室接收」，提醒会出现在对应接收科室；
一键导入后由路由写入科室名，提醒自动消失。
"""

VERSION = "0.12.0"
NAME = "m_0013_issued_received"
ORDER = 13


def up(conn):
    rows = conn.exec_driver_sql("PRAGMA table_info(issued_docs)").fetchall()
    if not rows:
        return  # 全新库：create_all 已按 models.py 新结构建好
    cols = [r[1] for r in rows]
    if "received_depts" not in cols:
        conn.exec_driver_sql(
            "ALTER TABLE issued_docs ADD COLUMN received_depts VARCHAR(500) NOT NULL DEFAULT ''"
        )
