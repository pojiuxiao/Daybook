# -*- coding: utf-8 -*-
"""临时库数据完整性校验（不碰正式库）。"""
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app import models as M
from app.services import task_service as svc
from collections import Counter

DB = sys.argv[1] if len(sys.argv) > 1 else "C:/Users/Y/AppData/Local/Temp/testdata_check.db"
eng = create_engine(f"sqlite:///{DB}")
db = sessionmaker(bind=eng)()
errs = []

u1 = db.query(M.User).filter_by(username="user01").first()
admin = db.query(M.User).filter_by(username="admin").first()
print("admin role:", admin.role, "| user01 role:", u1.role, "| user01 dept:", u1.dept)

# 引用完整性
for t in db.query(M.Task).all():
    if t.doc_id and not db.get(M.IncomingDoc, t.doc_id): errs.append(f"task{t.id} bad doc_id")
    if t.def_id and not db.get(M.TaskDef, t.def_id): errs.append(f"task{t.id} bad def_id")
    if t.parent_id and not db.get(M.Task, t.parent_id): errs.append(f"task{t.id} bad parent_id")
    if t.type_id and not db.get(M.TaskType, t.type_id): errs.append(f"task{t.id} bad type_id")
    if t.dept not in ("", "科室1", "科室2", "科室3", "科室4", "科室5", "科室6"):
        errs.append(f"task{t.id} bad dept {t.dept}")

# 一人一号
sids = [u.staff_id for u in db.query(M.User).all() if u.staff_id]
print("staff_id 唯一:", len(sids) == len(set(sids)), "| 绑定账号数:", len(sids))

# 可见性：普通用户只看到责任/办理科室或自己可见的私密任务
ud = {"username": "user01", "role": "user", "dept": u1.dept}
vd = svc.viewer_dept_for(ud)
vis = svc.query_tasks(db, view="all", viewer_dept=vd, viewer_user=ud, include_archived=True)
bad = [t for t in vis if not (t.dept == vd or t.handle_dept == vd or
       (t.is_private and "user01" in svc.allowed_viewer_set(t.allowed_viewers, t.created_by)))]
print(f"可见性 user01({vd}): 可见 {len(vis)} 条, 越界 {len(bad)}")

# 打印汇总口径（按年）
allt = svc.query_tasks(db, year=2026, view="all", include_archived=True)
print("2026 任务:", len(allt), "| 状态:", dict(Counter(t.status for t in allt)))

# 每科室 supervisor
for dname in ["科室1", "科室2", "科室3", "科室4", "科室5", "科室6"]:
    sup = db.query(M.Staff).filter_by(dept=dname, role="supervisor").count()
    if sup < 1: errs.append(f"{dname} 无 supervisor")

# 拒收字段完整
rejected = db.query(M.Task).filter_by(status="rejected").all()
badrej = [t.id for t in rejected if not (t.reject_reason and t.rejected_by and t.rejected_at)]
print("已退回任务:", len(rejected), "| 拒收字段不全:", badrej)

# 待审核 submitted_by
rev = db.query(M.Task).filter_by(status="reviewing").all()
print("待审核任务:", len(rev), "| 有 submitted_by:", sum(1 for t in rev if t.submitted_by))

print("引用/结构错误:", errs if errs else "NONE")
db.close()
