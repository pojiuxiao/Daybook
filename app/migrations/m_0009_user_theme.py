"""迁移：用户表新增 theme 字段（个人 UI 主题偏好）。

v0.9.x 起支持每人自选界面主题（简约 default / 深色护眼 dark / 医疗青绿 medical），
偏好存在 users.theme，默认 'default'。该列在 app/database.py 的 _ensure_columns
里也有兜底（init_db 启动即补），两者幂等共存：_ensure_columns 先补列，本迁移
探测到已存在则跳过，不会重复 ALTER。
"""


def up(conn):
    cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(users)").fetchall()]
    if "theme" not in cols:
        conn.exec_driver_sql(
            "ALTER TABLE users ADD COLUMN theme VARCHAR(20) NOT NULL DEFAULT 'default'"
        )
