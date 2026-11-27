"""迁移：任务表新增「拆解人」与「办理科室拒收」字段。

2026-11-09 三项需求：
- 拆解人 dissected_by：事件详情页「继续拆解」提交时记录实际操作人，支撑「我的拆解」视图；
- 办理科室拒收 reject_reason / rejected_by / rejected_at：办理科室可拒收任务，理由必填，记入办理痕迹。
"""


def up(conn):
    cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(tasks)").fetchall()]
    for col, ddl in (
        ("dissected_by", "VARCHAR(40) NOT NULL DEFAULT ''"),
        ("reject_reason", "VARCHAR(400) NOT NULL DEFAULT ''"),
        ("rejected_by", "VARCHAR(40) NOT NULL DEFAULT ''"),
        ("rejected_at", "DATETIME"),
    ):
        if col not in cols:
            conn.exec_driver_sql(f"ALTER TABLE tasks ADD COLUMN {col} {ddl}")
