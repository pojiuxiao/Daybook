"""存量校正：已派单但仍停在「未开始」的任务自动转为「进行中」（2026-12-22）。

背景：新增「生成派单自动开始办理」前，正式库已有少量先派单、后开工的任务。
本迁移只把这类任务的 status 从 not_started 校正为 doing（progress 0→10），
并在 task_logs 留一条办理痕迹说明原因；不删任何业务数据，不改其他字段。

幂等：只筛 status='not_started' 的任务，执行完即不再命中。
迁移红线：只做数据校正 + 留痕，绝不 DELETE 业务数据、绝不 DROP 业务表。
"""

VERSION = "0.16.1"
NAME = "m_0025_dispatch_auto_start"
ORDER = 2


def up(conn) -> None:
    rows = conn.exec_driver_sql(
        """
        SELECT d.task_id, d.code
        FROM dispatches d
        JOIN tasks t ON t.id = d.task_id
        WHERE t.status = 'not_started'
        ORDER BY d.task_id, d.id
        """
    ).fetchall()
    grouped: dict[int, list[str]] = {}
    for tid, code in rows:
        grouped.setdefault(int(tid), []).append(str(code))

    for tid, codes in grouped.items():
        conn.exec_driver_sql(
            """
            UPDATE tasks
            SET status = 'doing',
                progress = CASE WHEN progress = 0 THEN 10 ELSE progress END
            WHERE id = ? AND status = 'not_started'
            """,
            (tid,),
        )
        conn.exec_driver_sql(
            """
            INSERT INTO task_logs (task_id, action, content, operator, created_at)
            VALUES (?, 'dispatch', ?, '系统', CURRENT_TIMESTAMP)
            """,
            (tid, f"已有供应商派单 {'、'.join(codes)}，自动开始办理"),
        )
