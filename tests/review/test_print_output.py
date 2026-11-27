# -*- coding: utf-8 -*-
"""打印输出：事件登记表 + 任务打印单区块顺序（临时库，不碰正式数据）。

覆盖：
1. 事件详情页有「打印事件表单」入口
2. /print/doc/{id} 200，含标题/文号/密级/重要程度/已拆任务清单/审核意见
3. 不存在的事件 → 303 回列表
4. /print/task/{id}：办理阶段 → 交付物与验收标准 → 佐证材料（顺序正确）
5. 任务打印单不再显示「办理过程」
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.models as models
from app.auth import hash_password

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_print_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("admin123"), role="admin", active=True))
# 2026-10-26 起责任人 / 科室必须在基础数据里存在才允许录入（G1 守卫）。
# 前端下拉本来也只能选出库里的人，所以测试数据里要先把人和科室建出来。
db.add(models.Staff(name="大杨", dept="信息科", role="handler", active=True))
db.add(models.Department(name="信息科", sort=1, active=True))
db.commit()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
check("登录成功", r.status_code == 303, r.status_code)

# 造事件
r = client.post("/docs/new", data={
    "title": "医保基金专项检查通知", "doc_no": "闽医保〔2026〕38号",
    "source_org": "市医疗保障局", "received_date": "2026-10-20", "deadline": "2026-11-30",
    "secrecy": "秘密", "urgency": "加急", "importance": "重要",
    "supervisor": "院办督办", "summary": "开展医保基金使用情况专项检查，形成问题清单。",
}, follow_redirects=False)
check("登记事件 303", r.status_code == 303, r.status_code)
db.expire_all()
doc = db.query(models.IncomingDoc).filter_by(title="医保基金专项检查通知").first()
check("事件已落库", doc is not None)

# 拆一条任务
r = client.post(f"/docs/{doc.id}/tasks", data={
    "title": ["导出医保结算明细"], "dept": ["信息科"], "owner": ["大杨"],
    "due": ["2026-11-20"], "priority": ["high"], "deliverable": ["明细表 Excel"],
    "type_id": [""],
}, follow_redirects=False)
check("拆解任务 303", r.status_code == 303, r.status_code)
db.expire_all()
task = db.query(models.Task).filter_by(title="导出医保结算明细").first()
check("任务已创建", task is not None)

# 补阶段 + 办理记录（用于验证打印顺序与「办理过程」是否出现）
db.add(models.TaskPhase(task_id=task.id, seq=1, name="收集数据", dept="信息科",
                        status="done", result="已完成", finish_date=date(2026, 10, 21)))
db.add(models.TaskLog(task_id=task.id, action="phase", content="阶段「收集数据」更新为 已办结", operator="大杨"))
task.standard = "数据完整、口径清晰"
db.commit()

# ---- 1. 详情页入口 ----
html_detail = client.get(f"/docs/{doc.id}").text
check("事件详情页有「打印事件表单」入口", "打印事件表单" in html_detail)
check("入口指向 /print/doc/", f"/print/doc/{doc.id}" in html_detail)

# ---- 2. 事件打印表单 ----
r = client.get(f"/print/doc/{doc.id}")
check("事件表单 200", r.status_code == 200, r.status_code)
html = r.text
check("表单标题「事件登记表」", "事件登记表" in html)
check("含事件标题", "医保基金专项检查通知" in html)
check("含文号", "闽医保〔2026〕38号" in html)
check("含事件单位", "市医疗保障局" in html)
check("含密级", ">密级<" in html and "秘密" in html)
check("含紧急程度", ">紧急程度<" in html and "加急" in html)
check("含重要程度", ">重要程度<" in html and "重要" in html)
check("含登记人", "登记人" in html and "管理员" in html)
check("含要求摘要", "开展医保基金使用情况专项检查" in html)
check("含已拆任务清单", "已拆解的任务项" in html and "导出医保结算明细" in html)
check("含审核意见与签字栏", "审核意见" in html and "登记人签字" in html)

# ---- 3. 不存在的事件 ----
r = client.get("/print/doc/99999", follow_redirects=False)
check("不存在的事件 → 303", r.status_code == 303, r.status_code)

# ---- 4/5. 任务打印单顺序 ----
r = client.get(f"/print/task/{task.id}")
check("任务打印单 200", r.status_code == 200, r.status_code)
th = r.text
i_phase = th.find("办理阶段")
i_deliv = th.find("交付物与验收标准")
i_files = th.find("佐证材料")
check("三个区块都存在", i_phase > 0 and i_deliv > 0 and i_files > 0,
      f"{i_phase},{i_deliv},{i_files}")
check("交付物在办理阶段之后", i_deliv > i_phase, f"阶段={i_phase} 交付物={i_deliv}")
check("交付物在佐证材料之前", i_deliv < i_files, f"交付物={i_deliv} 佐证={i_files}")
check("交付物与验收标准内容都在", "明细表 Excel" in th and "数据完整、口径清晰" in th)
check("打印单不再显示「办理过程」", "办理过程" not in th)
check("办理记录内容未泄漏到打印单", "阶段「收集数据」更新为" not in th)

# ---- 6. 按事件打印相关清单：只打本事件的任务 ----
for i, (t_title, issue) in enumerate(
    [("补齐材料", date(2026, 10, 21)), ("去年下达的老任务", date(2025, 12, 1))], start=1
):
    db.add(models.Task(code=f"RW-PRINT-{i}", title=t_title, doc_id=doc.id, status="not_started",
                       issue_date=issue, priority="mid"))
doc_b = models.IncomingDoc(title="无关事件", created_by="admin")
db.add(doc_b)
db.flush()
db.add(models.Task(code="RW-OTHER-1", title="别的事件的任务", doc_id=doc_b.id, status="not_started",
                   issue_date=date(2026, 10, 1), priority="mid"))
db.commit()

r = client.get(f"/print/list?doc_id={doc.id}")
check("按事件打印 200", r.status_code == 200, r.status_code)
h = r.text
check("含本事件全部 3 条任务", all(x in h for x in ["导出医保结算明细", "补齐材料", "去年下达的老任务"]),
      "缺任务名")
check("不含其他事件的任务", "别的事件的任务" not in h)
check("已拆任务数=3", "已拆任务" in h and "3 项" in h)
check("显示事件标题字段", "事件标题" in h and "医保基金专项检查通知" in h)
check("登记表样式(字段表+审核+签字)", "密级" in h and "审核意见" in h and "登记人签字" in h)
check("按事件打印与事件登记表同样式", "事件登记表" in h)
check("返回按钮回到事件详情", f"/docs/{doc.id}" in h)
check("按事件打印不显示年度筛选表单", "重新生成" not in h)

r = client.get("/print/list?doc_id=99999", follow_redirects=False)
check("不存在的事件打印 → 303", r.status_code == 303, r.status_code)

r = client.get("/print/list")
check("普通台账清单仍正常", r.status_code == 200 and "年度任务办理台账" in r.text)

# ---- 7. 事件详情页按钮：只留「打印事件表单」，不再有「打印相关清单」 ----
r = client.get(f"/docs/{doc.id}")
check("事件详情页 200", r.status_code == 200, r.status_code)
hd = r.text
check("仍有「打印事件表单」按钮", f"/print/doc/{doc.id}" in hd)
check("「打印相关清单」按钮已撤掉", "打印相关清单" not in hd and "/print/list?doc_id=" not in hd)

# ---- 8. 按周期定义打印清单：只打这个定义生成的实例，不掺其他任务 ----
defn = models.TaskDef(name="医保结算数据月度自查", dept="医务科", owner="陈医生",
                      period="month", gen_day=1, duration_days=20, active=True)
db.add(defn)
db.commit()

for m, tname in [(8, "医保结算数据月度自查（2026-08）"),
                 (9, "医保结算数据月度自查（2026-09）"),
                 (10, "医保结算数据月度自查（2026-10）")]:
    db.add(models.Task(code=f"RW-DEF-{m}", title=tname, def_id=defn.id, status="not_started",
                       issue_date=date(2026, m, 1), due_date=date(2026, m, 20),
                       dept="医务科", owner="陈医生", priority="mid"))
# 同年度但不属于这个定义的任务（模拟"凑热闹"的普通任务），必须打不出来
db.add(models.Task(code="RW-NOISE-1", title="病历书写缺陷集中整改", status="not_started",
                   issue_date=date(2026, 10, 1), dept="医务科", priority="mid"))
db.add(models.Task(code="RW-NOISE-2", title="别的定义的周期任务",
                   def_id=None, status="not_started", issue_date=date(2026, 10, 2),
                   dept="信息科", priority="mid"))
db.commit()

r = client.get(f"/print/list?def_id={defn.id}")
check("按周期定义打印 200", r.status_code == 200, r.status_code)
hdef = r.text
check("含该定义全部 3 期任务",
      all(x in hdef for x in ["（2026-08）", "（2026-09）", "（2026-10）"]), "缺期次")
check("不含其他普通任务", "病历书写缺陷集中整改" not in hdef and "别的定义的周期任务" not in hdef)
check("不含事件任务", "导出医保结算明细" not in hdef)
check("合计条数=3", "共 3 项" in hdef)
check("标题为周期任务办理清单", "周期任务办理清单" in hdef)
check("副标题显示周期定义名", "周期定义：" in hdef and "医保结算数据月度自查" in hdef)
check("不是年度台账标题", "年度任务办理台账" not in hdef)
check("返回按钮回周期定义页", "/defs" in hdef)

r = client.get("/print/list?def_id=99999", follow_redirects=False)
check("不存在的周期定义 → 303", r.status_code == 303, r.status_code)

db.close()
import shutil
shutil.rmtree(TMP, ignore_errors=True)

print()
n_fail = sum(1 for ok, _, _ in RESULTS if not ok)
print("RESULT:", "ALL PASS" if n_fail == 0 else f"{n_fail} FAILED")
sys.exit(1 if n_fail else 0)
