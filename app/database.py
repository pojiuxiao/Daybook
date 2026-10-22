"""数据库连接与会话管理（SQLite，单文件，随程序走）。"""

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "task.db"
DB_URL = "sqlite:///" + DB_PATH.as_posix()

engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False},
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """FastAPI 依赖注入用的会话工厂。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _ensure_columns() -> None:
    """给老库补上后来新增的列（幂等，SQLite 专用）。

    项目没有 Alembic，`create_all` 只会建**新表**、不会给已存在的表加列。
    没有这个兜底，一旦给老表加字段就必须手删 task.db —— 而同事的库里
    是有真实台账的，绝对不能删。这里用 PRAGMA 查一遍，缺哪列补哪列。
    只做"加列"，永不删列改类型，所以对老数据零风险。
    """
    wanted = {
        "departments": {"active": "BOOLEAN NOT NULL DEFAULT 1"},
        "staffs": {"active": "BOOLEAN NOT NULL DEFAULT 1"},
        # 任务类型（v0.6.0）：任务挂类型、阶段带承办科室
        "tasks": {"type_id": "INTEGER"},
        "task_defs": {"type_id": "INTEGER", "phases_tpl": "TEXT NOT NULL DEFAULT ''"},
        "task_phases": {
            "dept": "VARCHAR(60) NOT NULL DEFAULT ''",
            "result": "TEXT NOT NULL DEFAULT ''",
        },
        # 事件重要程度（2026-10-22）：一般/重要/紧急，台账标题底色区分
        # 事件登记者（2026-10-22）：只有本人可修改事件内容
        "incoming_docs": {
            "importance": "VARCHAR(20) NOT NULL DEFAULT '一般'",
            "created_by": "VARCHAR(40) NOT NULL DEFAULT ''",
        },
    }
    with engine.begin() as conn:
        for table, cols in wanted.items():
            rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            if not rows:
                continue  # 表还不存在（全新库），create_all 已按新结构建好
            have = {r[1] for r in rows}
            for col, ddl in cols.items():
                if col not in have:
                    conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


# 旧版（v0.5.x）把"办理阶段"存成一张全局词库表 phase_templates；v0.6.0 改成
# "任务类型下的固定步骤"。老表**不删**：改名为 _archived_phase_templates 归档保留
# （原来的默认步骤已作为出厂类型「通用办理流程」重建，需要时可在库里翻老表对账）。
LEGACY_PHASE_TABLE = "phase_templates"
LEGACY_ARCHIVED_TABLE = "_archived_phase_templates"


def _archive_legacy_phase_templates() -> None:
    """把旧全局阶段词库改名归档（幂等，只做一次）。"""
    with engine.begin() as conn:
        names = {
            r[0]
            for r in conn.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if LEGACY_PHASE_TABLE not in names:
            return  # 新库或已迁移过
        if LEGACY_ARCHIVED_TABLE in names:
            conn.exec_driver_sql(f"DROP TABLE {LEGACY_ARCHIVED_TABLE}")
        conn.exec_driver_sql(
            f"ALTER TABLE {LEGACY_PHASE_TABLE} RENAME TO {LEGACY_ARCHIVED_TABLE}"
        )


def init_db() -> None:
    """建表（幂等）+ 补列 + 老数据迁移 + 出厂默认值。"""
    from app import models  # noqa: F401  确保模型已注册

    Base.metadata.create_all(bind=engine)
    _ensure_columns()
    _archive_legacy_phase_templates()

    # 字典默认值：仅当字典表里还没有该分类时写入，不覆盖管理员改过的内容
    from app.services.admin_service import ensure_dict_defaults, ensure_task_type_defaults

    ensure_dict_defaults()
    # 任务类型出厂值：同样只在类型表为空时写入
    ensure_task_type_defaults()

    # 默认管理员：仅当用户表为空时写入（首次启动，初始密码 admin123）
    from app.auth import ensure_default_admin

    ensure_default_admin(SessionLocal())
