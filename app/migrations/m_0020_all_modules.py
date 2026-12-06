"""业务模块授权推到全站：把任务台账/事件登记/档案库/周期任务定义/打印中心也纳入（2026-12-06）。

背景（大杨要求）：
「把发文和资产管理的授权模式推到全站」—— 也就是剩下这五个业务入口不再「登录即可用」，
统一改成 `dept_modules`（科室开通）× `staff_modules`（人员被授权）的判定。

本迁移只做一件事，**不删不改任何老数据**：
    按现状初始化，保证上线当天没人被误关 ——
    所有科室 × 5 个新模块全开，所有在职人员 × 5 个新模块全勾。
    （升级前这五个入口对所有登录用户开放，所以「全开」= 行为完全不变；
      之后由管理员在「后台 → 模块授权」里按科室/人员逐个收。）

为什么不给 `tasks` 也全开就完事：`tasks` 是首页权限，收掉后首页会降级成「可用模块」导航页，
不会把人挡在门外（详见 `app/routers/tasks.py::ledger`）。

重复执行安全：建表用 IF NOT EXISTS，初始化用 NOT EXISTS 去重。
"""

VERSION = "0.13"
NAME = "m_0020_all_modules"
ORDER = 5

# 本次新纳入的五个模块（assets / issued 已由 m_0019 处理）
NEW_MODULES = ("tasks", "docs", "archive", "defs", "print")

DDL = (
    """
    CREATE TABLE IF NOT EXISTS dept_modules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dept VARCHAR(60) NOT NULL,
        module VARCHAR(20) NOT NULL,
        CONSTRAINT uq_dept_module UNIQUE (dept, module)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS staff_modules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        staff_id INTEGER NOT NULL REFERENCES staffs(id),
        module VARCHAR(20) NOT NULL,
        CONSTRAINT uq_staff_module UNIQUE (staff_id, module)
    )
    """,
)


def up(conn) -> None:
    # 兜底建表：正常情况 m_0019 已经建过，这里只为「跳过 m_0019 的异常库」不炸
    for sql in DDL:
        conn.exec_driver_sql(sql)

    for mod in NEW_MODULES:
        # 1) 科室层：所有科室全开
        conn.exec_driver_sql(
            f"""
            INSERT INTO dept_modules (dept, module)
            SELECT d.name, '{mod}' FROM departments d
            WHERE NOT EXISTS (
                SELECT 1 FROM dept_modules x WHERE x.dept = d.name AND x.module = '{mod}'
            )
            """
        )
        # 2) 人员层：所有人员全勾（含停用的，避免以后重新启用还要补授权）
        conn.exec_driver_sql(
            f"""
            INSERT INTO staff_modules (staff_id, module)
            SELECT s.id, '{mod}' FROM staffs s
            WHERE NOT EXISTS (
                SELECT 1 FROM staff_modules x WHERE x.staff_id = s.id AND x.module = '{mod}'
            )
            """
        )
