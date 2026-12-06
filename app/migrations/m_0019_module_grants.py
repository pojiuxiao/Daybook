"""业务模块授权（科室 × 人员）两张表 + 按现状初始化（2026-12-05）。

背景（大杨口径）：
- 权限跟着**人员**走，不跟账号走。科室先开模块，办理人再被点到才真的能用。
- 科室督办人自动拥有本科室已开通的全部模块，不需要逐人配。
- 未关联人员的普通账号一个业务模块都不给（页面会提示去绑定）。

本迁移只做两件事，不删不改任何老数据：
1. 建 `dept_modules` / `staff_modules` 两张表（若不存在）。
2. **按现状初始化，保证上线当天没人被误关**：
   - 资产管理：所有启用的科室 × `assets`，所有在职人员 × `assets`
     （原来所有登录用户都能看资产，先全开，之后由管理员逐个收）。
   - 发文登记：`departments.can_issue=1` 的科室才开 `issued`，该科室所有在职人员也开
     （原来就是"只有院办能发文"，这样迁移后行为与今天完全一致）。
   - `can_issue` 列保留不删（历史兼容），但功能判定改走模块授权。

重复执行安全：建表用 IF NOT EXISTS，初始化用 NOT EXISTS 去重。
"""

VERSION = "0.13"
NAME = "m_0019_module_grants"
ORDER = 4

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
    for sql in DDL:
        conn.exec_driver_sql(sql)

    # 1) 资产管理：全开（与迁移前"所有登录用户可见"一致）
    conn.exec_driver_sql(
        """
        INSERT INTO dept_modules (dept, module)
        SELECT d.name, 'assets' FROM departments d
        WHERE NOT EXISTS (
            SELECT 1 FROM dept_modules m WHERE m.dept = d.name AND m.module = 'assets'
        )
        """
    )
    conn.exec_driver_sql(
        """
        INSERT INTO staff_modules (staff_id, module)
        SELECT s.id, 'assets' FROM staffs s
        WHERE NOT EXISTS (
            SELECT 1 FROM staff_modules m WHERE m.staff_id = s.id AND m.module = 'assets'
        )
        """
    )

    # 2) 发文登记：沿用 departments.can_issue 的现状（院办等已授权科室）
    conn.exec_driver_sql(
        """
        INSERT INTO dept_modules (dept, module)
        SELECT d.name, 'issued' FROM departments d
        WHERE d.can_issue = 1 AND NOT EXISTS (
            SELECT 1 FROM dept_modules m WHERE m.dept = d.name AND m.module = 'issued'
        )
        """
    )
    conn.exec_driver_sql(
        """
        INSERT INTO staff_modules (staff_id, module)
        SELECT s.id, 'issued' FROM staffs s
        JOIN departments d ON d.name = s.dept
        WHERE d.can_issue = 1 AND NOT EXISTS (
            SELECT 1 FROM staff_modules m WHERE m.staff_id = s.id AND m.module = 'issued'
        )
        """
    )
