"""数据库迁移脚本包。

每个迁移是一个独立模块，文件名以 `m_`（或 `v`）开头，例如 `m_0001_fk_indexes.py`。
模块里必须暴露：

    VERSION = "0.8.0"          # 该迁移对应的系统版本（用于展示与排序）
    NAME    = "m_0001_fk_indexes"   # 唯一标识，记录进 _schema_migrations 表
    def up(conn):              # 执行演进；conn 是 SQLAlchemy Connection
        conn.execute(text("CREATE INDEX IF NOT EXISTS ..."))

可选：`down(conn)` 用于回滚（当前引擎不自动调用，留作人工/文档用途）。

排序规则：`(VERSION, ORDER, 文件名)` 升序，依次执行未执行过的。
幂等约定：迁移内部用 `CREATE INDEX IF NOT EXISTS` / 先 PRAGMA 探测再加列，
保证重复执行不报错。引擎也会按 NAME 去重，已记录的绝不重跑。

新增一次库变更：复制 `m_0001_fk_indexes.py` 改名为 `m_0002_xxx.py`，
改 VERSION/NAME/up 即可，无需登记到任何列表，引擎自动发现。
"""
