"""迁移（VERSION 0.8.5）：权限点合并 —— 老的「科室维护 depts」并入「人员与科室 staffs」。

背景（2026-10-26 大杨拍板）：

- 科室页已经并进人员管理页的第二个标签，导航里不再单列。
- 拆成两个权限点会出现"能看人员、改不了科室"的别扭组合，所以合成一个。
- `app/models.py` 的 `PERM_ALIASES` 已让**读权限**时自动把 depts 折算成 staffs，
  本迁移负责把**存量的授权记录**也改过来，让后台「用户与权限」页面显示干净、不残留失效码。

处理顺序（uq_user_perm 是 (user_id, perm) 唯一索引，不能直接 UPDATE 撞车）：

1. 先删掉"同一个用户已经有 staffs 授权"的那些 depts 记录（合并后重复）；
2. 再把剩下的 depts 改名为 staffs。

幂等：第二次跑时 `WHERE perm='depts'` 已无匹配，什么也不做。
"""
from __future__ import annotations

from sqlalchemy import text

VERSION = "0.8.5"
NAME = "m_0005_perm_merge_depts"


def up(conn) -> None:
    # 表不存在（极早期库）就跳过 —— init_db 会建表，之后的 run 再处理
    has = conn.execute(
        text("SELECT name FROM sqlite_master WHERE type='table' AND name='user_perms'")
    ).first()
    if not has:
        return

    # 1) 已有 staffs 授权的用户，其 depts 记录属于重复，直接删
    conn.execute(
        text(
            "DELETE FROM user_perms WHERE perm = 'depts' AND user_id IN "
            "(SELECT user_id FROM user_perms WHERE perm = 'staffs')"
        )
    )
    # 2) 其余 depts 记录合并为 staffs
    conn.execute(text("UPDATE user_perms SET perm = 'staffs' WHERE perm = 'depts'"))
