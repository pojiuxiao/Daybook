# -*- coding: utf-8 -*-
"""周期任务定义「办理阶段模板」回归测试（临时库，不碰正式数据）。

覆盖：
1. parse_phases_tpl 解析（全角/半角分隔、省略科室天数、空行注释）
2. def_create 带 phases_tpl → 生成的实例自动铺好阶段、截止日倒排、末步对齐时限
3. 幂等：重复 materialize 不重复铺
4. 老库 _ensure_columns 补 phases_tpl 列；indicators 列已不再使用
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod  # noqa: F401  中间件引用，保持与线上一致
import app.models as models
import app.routers.defs as defs
import app.services.task_service as svc
from app.services.task_service import parse_phases_tpl

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


# ---------------------------------------------------------------- 1. 解析
items = parse_phases_tpl("内容收集｜医务科｜5\n汇总上报\n\n# 注释行\n现场核查｜护理部|3")
check("解析 3 行有效条目（注释行忽略）", len(items) == 3, str(items))
check("全角分隔+科室+天数", items[0] == {"name": "内容收集", "dept": "医务科", "days": 5}, str(items[0]))
check("只有名称", items[1] == {"name": "汇总上报", "dept": "", "days": 1}, str(items[1]))
check("半角分隔符", items[2] == {"name": "现场核查", "dept": "护理部", "days": 3}, str(items[2]))
check("空模板返回空", parse_phases_tpl("  \n# x\n") == [])
check("非法天数回退 1", parse_phases_tpl("A｜B｜abc")[0]["days"] == 1)

# ---------------------------------------------------------------- 2. 建定义 + 生成实例
TMP = Path(tempfile.mkdtemp(prefix="test_phases_tpl_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

defs.def_create(
    name="检验互认每日查看",
    source="", dept="", owner="", type_id="",
    period="day", gen_day=1, duration_days=5, lead_days=1,
    deliverable="每日查看记录",
    content_tpl="{period} 检验互认查看",
    phases_tpl="查看登记\n异常反馈｜医务科｜2",
    start_date="2026-10-19", end_date="", skip_periods="", need_supervise="1", remark="",
    db=db,
)
d = db.query(models.TaskDef).filter_by(name="检验互认每日查看").first()
check("定义 phases_tpl 已入库", d is not None and "异常反馈" in (d.phases_tpl or ""))
check("定义无 indicators 属性", not hasattr(d, "indicators"))

svc.materialize_due_tasks(db, date(2026, 10, 19))  # def_create 内部已生成过一次，这里只兜底
task = db.query(models.Task).filter_by(def_id=d.id).first()
check("生成了当日实例", task is not None)
phases = db.query(models.TaskPhase).filter_by(task_id=task.id).order_by(models.TaskPhase.seq).all()
check("实例铺了 2 个阶段", len(phases) == 2, str([p.name for p in phases]))
check("阶段名与顺序", [p.name for p in phases] == ["查看登记", "异常反馈"], str([p.name for p in phases]))
check("阶段科室带出", phases[1].dept == "医务科")
check("阶段状态初始", all(p.status == "not_started" for p in phases))
check("末步对齐完成时限", phases[-1].due_date == task.due_date,
      f"{phases[-1].due_date} vs {task.due_date}")
check("截止日递增", phases[0].due_date <= phases[1].due_date)
check("写了铺阶段日志",
      db.query(models.TaskLog).filter_by(task_id=task.id, action="phase").count() == 1)

# ---- 2.5 /defs 列表页必须能渲染（曾经因模板用了不存在的 'match' 测试而 500）----
from fastapi.testclient import TestClient  # noqa: E402
from app.auth import hash_password  # noqa: E402
if not db.query(models.User).filter_by(username="admin").first():
    db.add(models.User(username="admin", display_name="管理员",
                       password_hash=hash_password("admin123"), role="admin", active=True))
    db.commit()
client = TestClient(main_mod.app)
client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
r = client.get("/defs", follow_redirects=False)
check("/defs 登录态不被踢回登录页", r.status_code == 200 and "login" not in str(r.headers.get("location", "")),
      f"{r.status_code} {r.headers.get('location')}")
check("/defs 显示阶段模板行", r.status_code == 200 and "个阶段" in r.text)

# ---------------------------------------------------------------- 3. 幂等
created2 = svc.materialize_due_tasks(db, date(2026, 10, 19))
check("重复 materialize 不再生成", len(created2) == 0)
phases2 = db.query(models.TaskPhase).filter_by(task_id=task.id).count()
check("阶段不重复铺", phases2 == 2, str(phases2))

# ---------------------------------------------------------------- 4. 与任务类型共存去重
tt = models.TaskType(name="T-共存测试")
db.add(tt); db.flush()
db.add(models.TaskTypeStep(type_id=tt.id, seq=1, name="查看登记", days=1))
db.add(models.TaskTypeStep(type_id=tt.id, seq=2, name="类型独有步骤", days=1))
d.type_id = tt.id
db.commit()
task2 = Task2 = None
# 手动造一条任务验证共存：类型步骤 + 模板重名去重
from app.services.task_service import apply_type_phases, apply_tpl_phases  # noqa: E402
t2 = models.Task(code="RW-TEST-9901", title="共存测试", type_id=tt.id, def_id=d.id,
                 issue_date=date(2026, 10, 19), due_date=date(2026, 10, 24), status="not_started")
db.add(t2); db.commit()
apply_type_phases(db, t2, tt, operator="测试")
apply_tpl_phases(db, t2, d.phases_tpl, operator="测试")
names = [p.name for p in db.query(models.TaskPhase).filter_by(task_id=t2.id).order_by(models.TaskPhase.seq).all()]
check("类型+模板共存且重名去重", names == ["查看登记", "类型独有步骤", "异常反馈"], str(names))

# ---------------------------------------------------------------- 5. 老库补列 / 撤列
try:
    dbmod._ensure_columns()
    with engine.begin() as conn:
        cols_defs = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(task_defs)").fetchall()}
        cols_tasks = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(tasks)").fetchall()}
    check("task_defs 补了 phases_tpl", "phases_tpl" in cols_defs)
    check("新库无 indicators 列", "indicators" not in cols_defs and "indicators" not in cols_tasks)
except Exception as e:  # noqa: BLE001
    check("_ensure_columns 幂等", False, repr(e))

# ---------------------------------------------------------------- 汇总
bad = [r for r in RESULTS if not r[0]]
print(f"\n总计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(bad)}，失败 {len(bad)}")
sys.exit(1 if bad else 0)
