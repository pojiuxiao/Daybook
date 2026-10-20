"""数据库迁移引擎：把「版本间 schema 演进」写成可执行的迁移脚本，自动顺序执行。

## 为什么不用 Alembic

内网单机 SQLite，Alembic 的 autogenerate / 迁移链 + alembic.ini + env.py 对我们使用
场景过重。这里只需三件事：① 知道哪些迁移已执行 ② 按（版本, 顺序）执行没执行过的
③ 记录结果可追溯。迁移脚本直接是 Python 函数，能写任意 SQL / 数据迁移，零额外依赖。

## 迁移脚本放哪

`app/migrations/`，每个文件 `m_XXXX_名称.py`，暴露 VERSION / NAME / up(conn) /
可选 down(conn)。扫描时只认以 `m_` 或 `v` 开头的模块，`__init__.py` 与普通工具模块忽略。

## 幂等与安全

- 一张 `_schema_migrations` 表记录已执行迁移（name 唯一）。执行前查记录，已存在跳过。
- 每条迁移在自己的事务里跑（up + 写入记录一起提交）；单条失败则中止、不记录该条，
  前面已成功的保留。迁移内部请用 `CREATE INDEX IF NOT EXISTS` / 先 PRAGMA 探测再加列，
  保证重跑不报错。
- 绝不删除数据、绝不 DROP 业务表。演进只做「加列 / 加索引 / 改默认值 / 数据校正」。

## 与 init_db 的关系

- init_db 保留作「傻瓜兜底」（create_all 建新表 + PRAGMA 补列），不依赖迁移层。
- 迁移层负责 init_db 覆盖不到的：建索引、重命名列、删列、改列类型、数据迁移、版本演进记录。
- 两者不冲突：init_db 是「缺啥补啥」，迁移加完列后 init_db 不会再补；运行顺序上
  init_db 先跑（建表兜底），迁移后跑（演进 + 记录）。
"""
from __future__ import annotations

import hashlib
import importlib
import inspect
import pkgutil
from datetime import datetime

from sqlalchemy import text

from app.database import engine

MIGRATIONS_TABLE = "_schema_migrations"
MIGRATIONS_PKG = "app.migrations"


def _ensure_table(conn) -> None:
    """确保迁移记录表存在（自身不需迁移，引擎自管）。"""
    conn.execute(
        text(
            f"CREATE TABLE IF NOT EXISTS {MIGRATIONS_TABLE} ("
            f"id INTEGER PRIMARY KEY AUTOINCREMENT,"
            f"name TEXT UNIQUE NOT NULL,"
            f"version TEXT NOT NULL,"
            f"applied_at TEXT NOT NULL,"
            f"checksum TEXT NOT NULL,"
            f"status TEXT NOT NULL DEFAULT 'ok'"
            f")"
        )
    )


def _discover() -> list[dict]:
    """扫描 app.migrations 包，返回排序后的迁移描述（未导入执行）。"""
    import app.migrations as pkg

    out: list[dict] = []
    for modinfo in pkgutil.iter_modules(pkg.__path__):
        name = modinfo.name
        if not (name.startswith("m_") or name.startswith("v")):
            continue
        module = importlib.import_module(f"{MIGRATIONS_PKG}.{name}")
        up = getattr(module, "up", None)
        if up is None or not callable(up):
            continue
        out.append(
            {
                "module": name,
                "name": getattr(module, "NAME", name),
                "version": str(getattr(module, "VERSION", "")),
                "order": int(getattr(module, "ORDER", 0)),
                "module_obj": module,
            }
        )
    out.sort(key=lambda d: (d["version"], d["order"], d["module"]))
    return out


def _checksum(module) -> str:
    try:
        src = inspect.getsource(module)
    except (OSError, TypeError):
        src = module.__name__
    return hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]


def applied_names(conn) -> set[str]:
    _ensure_table(conn)
    rows = conn.execute(
        text(f"SELECT name FROM {MIGRATIONS_TABLE} WHERE status='ok'")
    ).fetchall()
    return {r[0] for r in rows}


def pending() -> list[str]:
    """返回尚未执行的迁移 NAME 列表（给页面/脚本用）。"""
    migs = _discover()
    with engine.connect() as conn:
        done = applied_names(conn)
    return [m["name"] for m in migs if m["name"] not in done]


def run_pending(raise_on_error: bool = False) -> dict:
    """执行所有未执行的迁移。

    返回 {applied:[name...], skipped:[name...], error:str|None, count:int}
    - 每条迁移在独立事务中执行（up + 写记录一起提交）；单条失败则中止、不记录该条。
    - raise_on_error=True 时遇到失败直接抛异常（CLI 用，方便 subprocess 拿非零退出码）。
    """
    # 先确保表已建好（create_all + PRAGMA 补列兜底）。迁移建立在这之上演进，
    # 这样即便库还没初始化过（全新安装后第一次升级），迁移也能安全跑，不会因缺表而失败。
    from app.database import init_db

    init_db()

    migs = _discover()
    with engine.connect() as conn:
        _ensure_table(conn)
        done = applied_names(conn)

    applied: list[str] = []
    skipped: list[str] = []
    error: str | None = None

    for m in migs:
        if m["name"] in done or m["name"] in applied:
            skipped.append(m["name"])
            continue
        try:
            with engine.begin() as conn:
                m["module_obj"].up(conn)
                conn.execute(
                    text(
                        f"INSERT INTO {MIGRATIONS_TABLE} "
                        f"(name, version, applied_at, checksum, status) "
                        f"VALUES (:name, :version, :at, :ck, 'ok')"
                    ),
                    {
                        "name": m["name"],
                        "version": m["version"],
                        "at": datetime.now().isoformat(timespec="seconds"),
                        "ck": _checksum(m["module_obj"]),
                    },
                )
            applied.append(m["name"])
        except Exception as e:  # noqa: BLE001
            error = f"迁移 {m['name']} 失败：{e}"
            if raise_on_error:
                raise
            break

    return {"applied": applied, "skipped": skipped, "error": error, "count": len(applied)}


def status() -> dict:
    """给后台页面用的迁移状态汇总。"""
    migs = _discover()
    with engine.connect() as conn:
        _ensure_table(conn)
        done = applied_names(conn)
        rows = conn.execute(
            text(
                f"SELECT name, version, applied_at FROM {MIGRATIONS_TABLE} "
                f"WHERE status='ok' ORDER BY applied_at"
            )
        ).fetchall()
    records = [{"name": r[0], "version": r[1], "applied_at": r[2]} for r in rows]
    pend = [m["name"] for m in migs if m["name"] not in done]
    latest = migs[-1]["version"] if migs else "—"
    return {
        "total": len(migs),
        "applied": len(records),
        "pending": pend,
        "pending_count": len(pend),
        "records": records,
        "latest_version": latest,
    }
