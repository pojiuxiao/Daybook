# -*- coding: utf-8 -*-
"""任务内容关联（双向、无向边）端到端回归（临时库，不碰正式数据）。

覆盖：
1. 添加关联后两个任务详情页均可看到对方、状态标签、关联说明与跳转链接
2. 自关联 / 重复关联 / 不存在任务 / 非法 id 均拒绝
3. 取消关联后两端同步消失
4. 可见性：私密任务与跨科室任务不通过关联泄露，也不能把不可见任务加为关联
5. 审计日志 oplog 留痕；匿名访问跳登录
6. 迁移 m_0026_task_links 幂等、不删业务数据
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ["LICENSE_ENFORCE"] = "0"

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.migrations import m_0026_task_links as mig
from app.models import (
    MODULE_CODES,
    DeptModule,
    Department,
    OpLog,
    Staff,
    StaffModule,
    Task,
    TaskLink,
    User,
)

RESULTS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_task_links_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

db.add_all([
    Department(name="信息科", active=True),
    Department(name="医保办", active=True),
])
db.flush()
db.add_all([
    Staff(name="张管理", dept="信息科", role="admin", active=True),
    Staff(name="alice", dept="信息科", role="handler", active=True),
    Staff(name="bob", dept="信息科", role="handler", active=True),
    Staff(name="carol", dept="医保办", role="handler", active=True),
])
db.flush()
s = {x.name: x.id for x in db.query(Staff).all()}
db.add_all([
    User(username="admin", display_name="张管理", role="admin", active=True,
         password_hash=hash_password("pw")),
    User(username="alice", display_name="alice", role="user", active=True,
         password_hash=hash_password("pw"), staff_id=s["alice"]),
    User(username="bob", display_name="bob", role="user", active=True,
         password_hash=hash_password("pw"), staff_id=s["bob"]),
    User(username="carol", display_name="carol", role="user", active=True,
         password_hash=hash_password("pw"), staff_id=s["carol"]),
])
for dept in ("信息科", "医保办"):
    for m in MODULE_CODES:
        db.add(DeptModule(dept=dept, module=m))
for sid in s.values():
    for m in MODULE_CODES:
        db.add(StaffModule(staff_id=sid, module=m))
db.commit()

t1 = Task(code="RW-2026-1001", title="采购 CT 设备", dept="信息科",
          handle_dept="信息科", status="doing", created_by="alice")
t2 = Task(code="RW-2026-1002", title="CT 机房改造", dept="医保办",
          handle_dept="医保办", status="not_started", created_by="carol")
t3 = Task(code="RW-2026-1003", title="涉密采购谈判纪要", dept="信息科",
          handle_dept="信息科", status="not_started", created_by="secret_owner",
          is_private=True, allowed_viewers="bob")
db.add_all([t1, t2, t3])
db.commit()
db.expire_all()
t1, t2, t3 = (db.get(Task, x) for x in (t1.id, t2.id, t3.id))


def login(u: str):
    c = TestClient(main_mod.app, raise_server_exceptions=False)
    r = c.post("/login", data={"username": u, "password": "pw"}, follow_redirects=False)
    assert r.status_code == 303, (u, r.status_code)
    return c


def loc(r) -> str:
    return unquote(r.headers.get("location") or "")


def link_opts(html: str) -> str:
    m = re.search(r'<select[^>]*id="linkSelect".*?</select>', html, re.S)
    return m.group(0) if m else ""


adm = login("admin")
alice = login("alice")
bob = login("bob")
anon = TestClient(main_mod.app, raise_server_exceptions=False)

# ---------------------------------------------------------------- 1. 初始页面
p1 = adm.get(f"/tasks/{t1.id}").text
check("任务详情含关联任务区块", "关联任务" in p1 and 'id="linkedTasksCard"' in p1)
check("初始无关联提示", "还没有关联任务" in p1)
check("候选下拉含其它任务", f'value="{t2.id}"' in link_opts(p1) and f'value="{t3.id}"' in link_opts(p1))
check("候选下拉排除自身", f'value="{t1.id}"' not in link_opts(p1))
check("候选筛选脚本存在", 'id="linkSearch"' in p1 and 'id="linkSelect"' in p1)

# ---------------------------------------------------------------- 2. 添加关联
r = adm.post(f"/tasks/{t1.id}/links", data={
    "related_id": str(t2.id), "note": "同一 CT 项目",
}, follow_redirects=False)
check("添加关联 303", r.status_code == 303, str(r.status_code))
check("添加成功提示", "已关联任务" in loc(r))

pa = adm.get(f"/tasks/{t1.id}").text
pb = adm.get(f"/tasks/{t2.id}").text
check("A 详情看到 B", f'href="/tasks/{t2.id}"' in pa and t2.code in pa and "CT 机房改造" in pa)
check("B 详情看到 A（双向）", f'href="/tasks/{t1.id}"' in pb and t1.code in pb and "采购 CT 设备" in pb)
check("关联说明双向显示", "同一 CT 项目" in pa and "同一 CT 项目" in pb)
check("显示关联任务状态标签", "未开始" in pa and "进行中" in pb)
check("候选下拉排除已关联", f'value="{t2.id}"' not in link_opts(pa) and f'value="{t1.id}"' not in link_opts(pb))
check("数据库只存一条无向边", db.query(TaskLink).count() == 1)
check("规范化存小 id 在前", (lambda x: x.task_id == min(t1.id, t2.id) and x.related_id == max(t1.id, t2.id))(
    db.query(TaskLink).one()))

# 从 B 端再次添加相同关联应拒绝
r = adm.post(f"/tasks/{t2.id}/links", data={"related_id": str(t1.id)}, follow_redirects=False)
check("反向重复关联拒绝", "无需重复添加" in loc(r))
check("重复关联未落库", db.query(TaskLink).count() == 1)

# 非法输入
for label, data in (
    ("自关联拒绝", {"related_id": str(t1.id)}),
    ("不存在任务拒绝", {"related_id": "999999"}),
    ("空任务拒绝", {"related_id": ""}),
    ("非数字拒绝", {"related_id": "abc"}),
):
    rr = adm.post(f"/tasks/{t1.id}/links", data=data, follow_redirects=False)
    check(label, rr.status_code == 303 and "err=" in (rr.headers.get("location") or ""))
check("非法输入未落库", db.query(TaskLink).count() == 1)

# 审计日志
check("关联写入 oplog", db.query(OpLog).filter(OpLog.action == "link").count() >= 1)

# ---------------------------------------------------------------- 3. 私密 / 科室可见性
# alice 看 t1 时不应出现医保办的 t2（跨科室）
pa_u = alice.get(f"/tasks/{t1.id}").text
check("普通用户看不到跨科室关联", t2.code not in pa_u and "CT 机房改造" not in pa_u)
check("普通用户候选不含跨科室任务", f'value="{t2.id}"' not in link_opts(pa_u))
# bob 可见私密 t3，alice 不可见
check("bob 可见私密任务 t3", bob.get(f"/tasks/{t3.id}").status_code == 200)
r_priv = alice.get(f"/tasks/{t3.id}", follow_redirects=False)
check("alice 不可见私密任务 t3", r_priv.status_code == 303, f"status={r_priv.status_code} loc={loc(r_priv)}")

# admin 把 t1 与私密 t3 关联；alice 在 t1 详情应看不到 t3
r = adm.post(f"/tasks/{t1.id}/links", data={"related_id": str(t3.id)}, follow_redirects=False)
check("管理员可关联私密任务", r.status_code == 303 and "err=" not in loc(r))
pa_u = alice.get(f"/tasks/{t1.id}").text
check("私密关联对无权者隐藏", t3.code not in pa_u and "涉密采购谈判纪要" not in pa_u)
check("私密任务不在无权者候选", f'value="{t3.id}"' not in link_opts(pa_u))
pb_u = bob.get(f"/tasks/{t1.id}").text
check("授权可见者能看到私密关联", t3.code in pb_u and "涉密采购谈判纪要" in pb_u)
check("私密任务详情反向可见", t1.code in bob.get(f"/tasks/{t3.id}").text)

# 普通用户不能把不可见任务加为关联
r = alice.post(f"/tasks/{t1.id}/links", data={"related_id": str(t3.id)}, follow_redirects=False)
check("无权关联私密任务被拒", "err=" in (r.headers.get("location") or ""))
r = alice.post(f"/tasks/{t1.id}/links", data={"related_id": str(t2.id)}, follow_redirects=False)
check("无权关联跨科室任务被拒", "err=" in (r.headers.get("location") or ""))

# ---------------------------------------------------------------- 4. 取消关联
r = adm.post(f"/tasks/{t2.id}/links/{t1.id}/delete", follow_redirects=False)
check("从 B 端取消关联 303", r.status_code == 303 and "已取消任务关联" in loc(r))
check("A 端同步消失", f'href="/tasks/{t2.id}"' not in adm.get(f"/tasks/{t1.id}").text)
check("B 端同步消失", f'href="/tasks/{t1.id}"' not in adm.get(f"/tasks/{t2.id}").text)
check("取消写入 oplog", db.query(OpLog).filter(OpLog.action == "unlink").count() >= 1)
r = adm.post(f"/tasks/{t2.id}/links/{t1.id}/delete", follow_redirects=False)
check("重复取消提示不存在", "该关联不存在" in loc(r))
check("仅剩私密关联一条", db.query(TaskLink).count() == 1)

# ---------------------------------------------------------------- 5. 匿名
r = anon.get(f"/tasks/{t1.id}", follow_redirects=False)
check("匿名访问详情跳登录", r.status_code in (302, 303))
r = anon.post(f"/tasks/{t1.id}/links", data={"related_id": str(t2.id)}, follow_redirects=False)
check("匿名添加关联跳登录", r.status_code in (302, 303))

# ---------------------------------------------------------------- 6. 迁移幂等
with engine.begin() as conn:
    mig.up(conn)
    mig.up(conn)
check("迁移重复执行幂等", db.query(TaskLink).count() == 1 and db.query(Task).count() == 3)

bad = [n for ok, n in RESULTS if not ok]
print(f"\nRESULT {len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
if bad:
    print("FAILED:", " | ".join(bad))
    sys.exit(1)
