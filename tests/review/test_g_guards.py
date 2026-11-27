# -*- coding: utf-8 -*-
"""G 簇守卫（临时库，不碰正式数据）。

覆盖：
G1 责任人/科室强校验
  1. 拆解任务填不存在的人 → 整批拒绝、一条任务都不建
  2. 名字打错时给相似名建议
  3. 责任人不在人员表 → 拒绝，原值不变
  4. 阶段责任人不在人员表 → 拒绝，不新增阶段
  5. 周期定义（模板）责任人不在人员表 → 拒绝
  6. 停用人员仍可指派（历史任务要能编辑）
  7. 空责任人放行（待指派）
G2 日期交叉校验
  8. 拆解时手填时限早于下达日 → 拒绝
  9. 修改任务项把时限改到下达日之前 → 拒绝
 10. 存量"时限早于下达"的脏任务仍能改其它字段（不锁死）
G4 归档前置完整性
 11. 缺责任人 → 拒绝归档，状态停在已办结
 12. 有责任人但没佐证 → 拒绝，提示佐证材料
 13. 责任人 + 佐证 + 阶段全办结 → 可归档
 14. 勾选强制归档 → 可归档，且办理记录写明"强制归档"
G3 操作日志
 15. 登记事件写 create 日志
 16. 改事件写 update 日志，且带"密级：内部 → 秘密"前后值
 17. 改任务项写 task 实体日志
 18. 改账号角色写 user 日志；单独重置密码记 reset
 19. 后台操作日志页可访问并显示记录
 20. 迁移 m_0004 幂等（连跑两次不报错）
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.models as models
from app.auth import hash_password
from app.migrations import m_0004_op_logs as m4

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_g_guards_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

# ---- 基础数据
for name, active in [("张三", True), ("李四", True), ("赵六", False)]:
    db.add(models.Staff(name=name, dept="信息科", role="handler", active=active))
for dname in ("信息科", "医务科"):
    db.add(models.Department(name=dname, sort=1, active=True))
db.add(
    models.User(
        username="admin", display_name="管理员",
        password_hash=hash_password("pw123456"), role="admin", active=True,
    )
)
db.commit()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("管理员登录", r.status_code == 303, r.status_code)


def refresh() -> None:
    db.expire_all()


def loc(resp) -> str:
    return unquote(resp.headers.get("location", ""))


def task_rows(**over) -> dict:
    """构造一次拆解提交的表单（httpx 用 list 表达多值）。"""
    base = {
        "title": ["测试任务"],
        "dept": ["信息科"],
        "owner": ["张三"],
        "due": [""],
        "priority": ["mid"],
        "deliverable": [""],
        "type_id": [""],
    }
    base.update(over)
    return base


def new_doc(title: str) -> int:
    r = client.post(
        "/docs/new",
        data={"title": title, "secrecy": "内部", "urgency": "普通", "importance": "一般"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.status_code
    return int(loc(r).split("/docs/")[1].split("?")[0])


# ================================================================ G1 责任人校验
doc1 = new_doc("G1 校验用事件")
refresh()
check("事件已建立", db.query(models.IncomingDoc).filter_by(id=doc1).count() == 1)

n0 = db.query(models.Task).filter_by(doc_id=doc1).count()
r = client.post(f"/docs/{doc1}/tasks", data=task_rows(owner=["王二麻子"]), follow_redirects=False)
refresh()
check("G1-1 不存在责任人 → 拒绝", r.status_code == 303 and "不在人员表" in loc(r), loc(r))
check(
    "G1-1 拒绝时一条任务都不建",
    db.query(models.Task).filter_by(doc_id=doc1).count() == n0,
)

r = client.post(f"/docs/{doc1}/tasks", data=task_rows(owner=["张三丰"]), follow_redirects=False)
check("G1-2 打错名字给相似名建议", "是不是「张三」" in loc(r), loc(r))

r = client.post(f"/docs/{doc1}/tasks", data=task_rows(dept=["不存在科室"]), follow_redirects=False)
check("G1-2b 科室不在科室表 → 拒绝", "不在科室表" in loc(r), loc(r))

# 建一条合法任务，用于后续修改类断言
r = client.post(f"/docs/{doc1}/tasks", data=task_rows(title=["合法任务"]), follow_redirects=False)
refresh()
check("G1-7 空/合法责任人正常创建", r.status_code == 303 and "created=1" in loc(r), loc(r))
task1 = db.query(models.Task).filter_by(doc_id=doc1).one()

r = client.post(
    f"/docs/{doc1}/tasks/{task1.id}/update",
    data={"title": "合法任务", "dept": "信息科", "owner": "查无此人", "due": "", "priority": "mid"},
    follow_redirects=False,
)
refresh()
check("G1-3 改任务项填不存在责任人 → 拒绝", "不在人员表" in loc(r), loc(r))
check("G1-3 原责任人未被改掉", db.get(models.Task, task1.id).owner == "张三")

# 停用人员仍可指派
r = client.post(
    f"/docs/{doc1}/tasks/{task1.id}/update",
    data={"title": "合法任务", "dept": "信息科", "owner": "赵六", "due": "", "priority": "mid"},
    follow_redirects=False,
)
refresh()
check("G1-6 停用人员仍可指派（历史兼容）", db.get(models.Task, task1.id).owner == "赵六", loc(r))

# 阶段
ph0 = db.query(models.TaskPhase).filter_by(task_id=task1.id).count()
r = client.post(
    f"/tasks/{task1.id}/phases/add",
    data={"name": "初审", "dept": "信息科", "owner": "不知道谁", "due": ""},
    follow_redirects=False,
)
refresh()
check("G1-4 阶段责任人不存在 → 拒绝", "不在人员表" in loc(r), loc(r))
check(
    "G1-4 阶段未新增",
    db.query(models.TaskPhase).filter_by(task_id=task1.id).count() == ph0,
)

# 周期定义
r = client.post(
    "/defs/new",
    data={"name": "G1 周期定义", "period": "month", "gen_day": 1, "duration_days": 20,
          "lead_days": 5, "dept": "信息科", "owner": "影子人"},
    follow_redirects=False,
)
refresh()
check("G1-5 模板责任人不存在 → 拒绝", "不在人员表" in loc(r), loc(r))
check(
    "G1-5 模板未创建",
    db.query(models.TaskDef).filter_by(name="G1 周期定义").count() == 0,
)

# ================================================================ G2 日期校验
r = client.post(
    f"/docs/{doc1}/tasks",
    data=task_rows(title=["时限倒挂"], due=["2020-01-01"]),
    follow_redirects=False,
)
refresh()
check("G2-8 手填时限早于下达日 → 拒绝", "早于" in loc(r), loc(r))
check(
    "G2-8 未创建该任务",
    db.query(models.Task).filter_by(doc_id=doc1, title="时限倒挂").count() == 0,
)

r = client.post(
    f"/docs/{doc1}/tasks/{task1.id}/update",
    data={"title": "合法任务", "dept": "信息科", "owner": "赵六", "due": "2020-01-01", "priority": "mid"},
    follow_redirects=False,
)
refresh()
t1 = db.get(models.Task, task1.id)
check("G2-9 把时限改到下达日之前 → 拒绝", "早于" in loc(r), loc(r))
check("G2-9 时限未被改掉", t1.due_date != date(2020, 1, 1), str(t1.due_date))

# 存量脏任务：issue_date 晚于 due_date，只改标题应放行
dirty = models.Task(
    code="G-DIRTY-1", title="存量脏任务", content="", relation="normal",
    doc_id=doc1, dept="信息科", owner="张三", priority="mid",
    issue_date=date(2026, 10, 20), due_date=date(2026, 10, 1),
    status="not_started", progress=0,
)
db.add(dirty)
db.commit()
dirty_id, dirty_due = dirty.id, dirty.due_date

r = client.post(
    f"/docs/{doc1}/tasks/{dirty_id}/update",
    data={"title": "存量脏任务(改名)", "dept": "信息科", "owner": "张三",
          "due": dirty_due.isoformat(), "priority": "mid"},
    follow_redirects=False,
)
refresh()
check(
    "G2-10 脏数据只改其它字段仍放行（不锁死）",
    db.get(models.Task, dirty_id).title == "存量脏任务(改名)",
    loc(r),
)

# ================================================================ G4 归档前置检查
def make_done_task(code: str, owner: str, with_file: bool, phases_done: bool = True,
                   finish_days_ago: int = 0) -> int:
    t = models.Task(
        code=code, title=f"归档测试 {code}", content="", relation="normal",
        doc_id=doc1, dept="信息科", owner=owner, priority="mid",
        issue_date=date.today(), due_date=date.today() + timedelta(days=7),
        status="done", progress=100,
        finish_date=date.today() - timedelta(days=finish_days_ago),
    )
    db.add(t)
    db.flush()
    if phases_done:
        db.add(models.TaskPhase(task_id=t.id, seq=1, name="办理", status="done"))
    if with_file:
        db.add(models.TaskFile(task_id=t.id, name="回执.pdf", stored_path="x/y.pdf", ext=".pdf"))
    db.commit()
    return t.id


ta = make_done_task("G-ARC-1", owner="", with_file=True)
r = client.post(f"/tasks/{ta}/status", data={"to": "archived"}, follow_redirects=False)
refresh()
check("G4-11 缺责任人 → 拒绝归档", "未指定责任人" in loc(r), loc(r))
check("G4-11 状态停在已办结", db.get(models.Task, ta).status == "done")

tb = make_done_task("G-ARC-2", owner="张三", with_file=False)
r = client.post(f"/tasks/{tb}/status", data={"to": "archived"}, follow_redirects=False)
refresh()
check("G4-12 没佐证材料 → 拒绝归档", "佐证材料" in loc(r), loc(r))
check("G4-12 状态停在已办结", db.get(models.Task, tb).status == "done")

tc = make_done_task("G-ARC-3", owner="张三", with_file=True, finish_days_ago=31)
r = client.post(f"/tasks/{tc}/status", data={"to": "archived"}, follow_redirects=False)
refresh()
check("G4-13 材料齐全 → 归档成功", db.get(models.Task, tc).status == "archived", loc(r))

td = make_done_task("G-ARC-4", owner="", with_file=False)
r = client.post(
    f"/tasks/{td}/status", data={"to": "archived", "force": "1"}, follow_redirects=False
)
refresh()
td_row = db.get(models.Task, td)
logs = db.query(models.TaskLog).filter_by(task_id=td).all()
check("G4-14 强制归档可绕过检查", td_row.status == "archived", loc(r))
check(
    "G4-14 强制归档留下痕迹",
    any("强制归档" in (lg.content or "") for lg in logs),
    "；".join(lg.content for lg in logs),
)

# 阶段未办结也要拦
te = make_done_task("G-ARC-5", owner="张三", with_file=True, phases_done=False)
db.add(models.TaskPhase(task_id=te, seq=1, name="复核", status="doing"))
db.commit()
r = client.post(f"/tasks/{te}/status", data={"to": "archived"}, follow_redirects=False)
check("G4 阶段未办结 → 拒绝归档", "阶段未办结" in loc(r), loc(r))

# ================================================================ G3 操作日志
refresh()
doc_logs = db.query(models.OpLog).filter_by(entity="doc", entity_id=doc1).all()
check("G3-15 登记事件写了 create 日志", any(x.action == "create" for x in doc_logs), str(len(doc_logs)))
check(
    "G3-15 日志带操作人",
    all(x.operator == "admin" for x in doc_logs),
    "；".join(x.operator for x in doc_logs),
)

r = client.post(
    f"/docs/{doc1}/edit",
    data={"title": "G1 校验用事件", "doc_no": "测〔2026〕1号", "secrecy": "秘密",
          "urgency": "加急", "importance": "重要"},
    follow_redirects=False,
)
refresh()
upd = (
    db.query(models.OpLog)
    .filter_by(entity="doc", entity_id=doc1, action="update")
    .order_by(models.OpLog.id.desc())
    .first()
)
check("G3-16 改事件写了 update 日志", upd is not None)
check(
    "G3-16 日志含密级前后值",
    upd is not None and "密级：内部 → 秘密" in upd.detail,
    upd.detail if upd else "无日志",
)

r = client.post(
    f"/docs/{doc1}/tasks/{task1.id}/update",
    data={"title": "合法任务改名", "dept": "信息科", "owner": "赵六", "due": "", "priority": "mid"},
    follow_redirects=False,
)
refresh()
tlog = (
    db.query(models.OpLog)
    .filter_by(entity="task", entity_id=task1.id)
    .order_by(models.OpLog.id.desc())
    .first()
)
check("G3-17 改任务项写了 task 日志", tlog is not None and "任务名称" in (tlog.detail or ""), tlog.detail if tlog else "无")

# 账号：改角色 + 重置密码
uid_row = db.query(models.User).filter_by(username="admin").one()
other = models.User(
    username="user9", display_name="测试员", password_hash=hash_password("old12345"),
    role="user", active=True,
)
db.add(other)
db.commit()
other_id = other.id

r = client.post(
    f"/admin/users/{other_id}/update",
    data={"display_name": "测试员", "role": "privileged", "password": "", "staff_id": ""},
    follow_redirects=False,
)
refresh()
ulog = (
    db.query(models.OpLog)
    .filter_by(entity="user", entity_id=other_id, action="update")
    .order_by(models.OpLog.id.desc())
    .first()
)
check("G3-18 改角色写了 user 日志", ulog is not None and "角色" in (ulog.detail or ""), ulog.detail if ulog else "无")

r = client.post(
    f"/admin/users/{other_id}/update",
    data={"display_name": "测试员", "role": "privileged", "password": "new12345", "staff_id": ""},
    follow_redirects=False,
)
refresh()
rlog = (
    db.query(models.OpLog)
    .filter_by(entity="user", entity_id=other_id, action="reset")
    .order_by(models.OpLog.id.desc())
    .first()
)
check("G3-18 单独重置密码记 reset", rlog is not None and "密码" in (rlog.detail or ""), rlog.detail if rlog else "无")

r = client.get("/admin/oplogs")
check("G3-19 操作日志页可访问", r.status_code == 200, r.status_code)
check("G3-19 页面显示改动明细", "密级：内部 → 秘密" in r.text)
check("G3-19 页面显示导航项", "操作日志" in r.text)

r = client.get("/admin/oplogs?entity=user&limit=100")
check("G3-19 按对象筛选不报错", r.status_code == 200 and "测试员" in r.text or r.status_code == 200)

# ================================================================ 迁移幂等
with engine.begin() as conn:
    m4.up(conn)
    m4.up(conn)
check("G3-20 迁移 m_0004 连跑两次不报错", True)

print()
ok_n = sum(1 for ok, _, _ in RESULTS if ok)
print(f"RESULT: {ok_n}/{len(RESULTS)} PASS")
if ok_n != len(RESULTS):
    print("失败项：")
    for ok, name, detail in RESULTS:
        if not ok:
            print("  -", name, "|", detail)
    sys.exit(1)
