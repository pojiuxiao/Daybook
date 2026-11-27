# -*- coding: utf-8 -*-
"""人员与科室合并（2026-10-26 大杨拍板）：临时库，不碰正式 task.db。

覆盖三件事：
  1. 页面合并 —— 科室成为人员管理页的第二个标签，导航不再单列；老地址 303 跳转
  2. 停用拦截 —— 科室还有在职人员时不许停用（说明原因并列出人名）
  3. 权限合并 —— 权限点 depts 并入 staffs，老授权记录仍能进页面（迁移 + 读取折算）
  4. 改名同步 —— 顺手补的老漏洞：TaskPhase.dept 与 Task.co_depts 一起改，且不误伤同前缀科室
"""
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, ".")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import (  # noqa: E402
    PERM_CODES,
    Department,
    Staff,
    Task,
    TaskPhase,
    User,
    UserPerm,
)
from app.services import admin_service as adm  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="wb_merge_test_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DATA_DIR = TMP
adm.DB_PATH = TMP / "t.db"
adm.ARCHIVE_DIR = TMP / "archive"
dbmod.Base.metadata.create_all(engine)
dbmod.init_db()

results = []


def check(name, ok, extra=""):
    results.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"))


# ---------------------------------------------------------------- 基础数据
db = dbmod.SessionLocal()
db.add(User(username="boss", display_name="管理员", password_hash=hash_password("pw123456"),
            role="admin", active=True))
# 特权用户：一个只有老的 depts 授权（模拟升级前配的），一个两个都有（模拟重复授权）
p_old = User(username="privold", display_name="老授权", password_hash=hash_password("pw123456"),
             role="privileged", active=True)
p_both = User(username="privboth", display_name="重复授权", password_hash=hash_password("pw123456"),
              role="privileged", active=True)
db.add_all([p_old, p_both])

d_info = Department(name="信息科", sort=1, active=True)
d_center = Department(name="信息科中心", sort=2, active=True)
d_yb = Department(name="医保办", sort=3, active=True)
db.add_all([d_info, d_center, d_yb])

# 信息科：1 在职 + 1 停用；医保办：1 在职；信息科中心：无人
db.add_all([
    Staff(name="张三", dept="信息科", role="handler", active=True),
    Staff(name="李四", dept="信息科", role="handler", active=False),
    Staff(name="王五", dept="医保办", role="handler", active=True),
])
db.commit()

db.add(UserPerm(user_id=p_old.id, perm="depts"))
db.add(UserPerm(user_id=p_both.id, perm="depts"))
db.add(UserPerm(user_id=p_both.id, perm="staffs"))
db.commit()

# 一条带阶段与协办科室的任务，用来验改名同步
t1 = Task(code="M-1", title="信息科任务", content="", relation="normal",
          dept="信息科", owner="张三", co_depts="信息科,医保办", priority="mid",
          issue_date=date.today(), due_date=date.today() + timedelta(days=7),
          status="not_started", progress=0)
db.add(t1)
db.flush()
db.add(TaskPhase(task_id=t1.id, seq=1, name="办理", dept="信息科", status="doing"))
# 另一条只把「信息科中心」写在协办里，验不误伤同前缀
t2 = Task(code="M-2", title="中心任务", content="", relation="normal",
          dept="信息科中心", owner="张三", co_depts="信息科中心", priority="mid",
          issue_date=date.today(), due_date=date.today() + timedelta(days=7),
          status="not_started", progress=0)
db.add(t2)
db.commit()

info_id, yb_id, center_id = d_info.id, d_yb.id, d_center.id
t1_id, t2_id = t1.id, t2.id
db.close()


# ---------------------------------------------------------------- 1. 权限常量
check("权限点已合并：depts 已移除", "depts" not in PERM_CODES, PERM_CODES)
check("权限点保留 staffs", "staffs" in PERM_CODES, PERM_CODES)
from app.models import PERM_LABELS  # noqa: E402

check("staffs 的中文名叫「人员与科室」", PERM_LABELS.get("staffs") == "人员与科室", PERM_LABELS.get("staffs"))

# ---------------------------------------------------------------- 2. 页面合并
c = TestClient(main_mod.app)
c.post("/login", data={"username": "boss", "password": "pw123456", "next": ""})

r = c.get("/admin/staffs")
h = r.text
check("人员页 200", r.status_code == 200, r.status_code)
check("标题改为「人员与科室」", "<h1>人员与科室</h1>" in h)
check("有两个标签", 'class="tab-bar' in h and "tab=staffs" in h and "tab=depts" in h)
check("默认在人员标签：渲染人员树+人员表", 'class="staff-layout' in h and 'class="dept-tree' in h)
check("默认在人员标签：不渲染科室列表", "<h2>科室列表</h2>" not in h)

r = c.get("/admin/staffs?tab=depts")
h2 = r.text
check("科室标签 200", r.status_code == 200, r.status_code)
check("科室标签渲染科室列表", "<h2>科室列表</h2>" in h2)
check("科室标签不渲染人员树", 'class="staff-layout' not in h2 and 'class="dept-tree' not in h2)
check("科室标签渲染三个科室", all(n in h2 for n in ("信息科", "信息科中心", "医保办")))
check("科室标签高亮在科室", 'tab on" href="/admin/staffs?tab=depts"' in h2.replace("\n", " ").replace("  ", " ")
      or 'class="tab on" href="/admin/staffs?tab=depts"' in h2.replace("\n", " "))
check("科室标签页脚提示「还有人不能停用」", "还有人不能停用" in h2)

# 导航：不再单列科室管理
check("导航无「科室管理」", "科室管理" not in h)
check("导航有「人员与科室」", "人员与科室" in h and 'href="/admin/staffs"' in h)

# 老地址保活
r = c.get("/admin/depts", follow_redirects=False)
check("老地址 /admin/depts → 303", r.status_code == 303, r.status_code)
check("跳转目标是科室标签", "/admin/staffs?tab=depts" in r.headers.get("location", ""), r.headers.get("location"))
check("跟随跳转后能看到科室列表", "科室列表" in c.get("/admin/depts").text)

# ---------------------------------------------------------------- 3. 停用拦截
def toggle(did):
    return c.post(f"/admin/depts/{did}/toggle", follow_redirects=False)


r = toggle(info_id)
db = dbmod.SessionLocal()
d = db.get(Department, info_id)
err_msg = unquote(r.headers.get("location", ""))
check("停用有人科室 → 303 带回错误", r.status_code == 303 and "err=" in err_msg, err_msg[:80])
check("提示写清原因（在职人员）", "在职人员" in err_msg, err_msg[:120])
check("提示列出具体人名", "张三" in err_msg, err_msg[:120])
check("提示不列已停用人员", "李四" not in err_msg, err_msg[:120])
check("科室仍是启用状态", d.active is True, d.active)
db.close()

# 信息科中心没人 → 可停用
r = toggle(center_id)
db = dbmod.SessionLocal()
check("无人的科室可停用", db.get(Department, center_id).active is False)
db.close()
# 再点一次 → 启用（启用不设拦）
r = toggle(center_id)
db = dbmod.SessionLocal()
check("已停用科室可再启用", db.get(Department, center_id).active is True)
db.close()

# 把人转走之后，信息科可以停用（转到信息科中心，别转进医保办 —— 后面要单独验医保办）
db = dbmod.SessionLocal()
db.query(Staff).filter(Staff.name == "张三").update({"dept": "信息科中心"})
db.commit()
db.close()
r = toggle(info_id)
db = dbmod.SessionLocal()
check("在职人员转走后可停用", db.get(Department, info_id).active is False)
db.close()

# 停用人员后也能停用科室（用医保办验证：王五在职 → 先停用他 → 科室可停）
r = toggle(yb_id)
check("医保办有人 → 仍被拦", "在职人员" in unquote(r.headers.get("location", "")))
db = dbmod.SessionLocal()
db.query(Staff).filter(Staff.name == "王五").update({"active": False})
db.commit()
db.close()
r = toggle(yb_id)
db = dbmod.SessionLocal()
check("人员停用后科室可停用", db.get(Department, yb_id).active is False)
db.close()

# 全部恢复启用，后面的改名测试不受影响
db = dbmod.SessionLocal()
for did in (info_id, yb_id, center_id):
    db.get(Department, did).active = True
db.query(Staff).filter(Staff.name == "张三").update({"dept": "信息科"})
db.query(Staff).filter(Staff.name == "王五").update({"active": True})
db.commit()
db.close()

# ---------------------------------------------------------------- 4. 改名同步（补老漏洞）
db = dbmod.SessionLocal()
dept = db.get(Department, info_id)
synced = adm.update_dept(db, dept, "信息中心", sync_history=True)
db.close()

db = dbmod.SessionLocal()
check("任务的责任科室同步", db.get(Task, t1_id).dept == "信息中心", db.get(Task, t1_id).dept)
check("阶段承办科室同步（老版本漏的）", db.query(TaskPhase).filter_by(task_id=t1_id).one().dept == "信息中心",
      db.query(TaskPhase).filter_by(task_id=t1_id).one().dept)
check("人员所属科室同步", {s.dept for s in db.query(Staff).filter(Staff.name == "张三")} == {"信息中心"})
co = db.get(Task, t1_id).co_depts
check("协办科室里的旧名同步", co.split(",") == ["信息中心", "医保办"] or set(co.split(",")) == {"信息中心", "医保办"}, co)
check("同前缀科室不被误伤（信息科中心）", db.get(Task, t2_id).dept == "信息科中心", db.get(Task, t2_id).dept)
check("同前缀协办也不被误伤", db.get(Task, t2_id).co_depts == "信息科中心", db.get(Task, t2_id).co_depts)
check("同步条数 > 0", synced > 0, synced)
db.close()

# 改名时若协办串里同时有新旧名，去重后不应出现「信息中心,信息中心」
db = dbmod.SessionLocal()
t3 = Task(code="M-3", title="重复协办", content="", relation="normal",
          dept="信息中心", owner="张三", co_depts="信息中心,信息中心", priority="mid",
          issue_date=date.today(), due_date=date.today() + timedelta(days=3),
          status="not_started", progress=0)
db.add(t3)
db.commit()
t3_id = t3.id
db.close()
db = dbmod.SessionLocal()
adm.update_dept(db, db.get(Department, info_id), "信息科", sync_history=True)
db.close()
db = dbmod.SessionLocal()
check("协办去重：不留重复段", db.get(Task, t3_id).co_depts == "信息科", db.get(Task, t3_id).co_depts)
db.close()

# ---------------------------------------------------------------- 5. 权限合并：读取折算
c2 = TestClient(main_mod.app)
c2.post("/login", data={"username": "privold", "password": "pw123456", "next": ""})
r = c2.get("/admin/staffs")
check("只有旧 depts 授权的账号仍能进人员与科室页", r.status_code == 200, r.status_code)
check("该账号也能进科室标签", c2.get("/admin/staffs?tab=depts").status_code == 200)
r = c2.get("/admin/staffs", follow_redirects=False)
check("老授权账号导航显示「人员与科室」", "人员与科室" in r.text)

# ---------------------------------------------------------------- 6. 迁移把存量授权改成新码
from app.migrations import m_0005_perm_merge_depts as mig  # noqa: E402

with engine.begin() as conn:
    mig.up(conn)

db = dbmod.SessionLocal()
old_perms = [p.perm for p in db.query(UserPerm).filter_by(user_id=p_old.id).all()]
both_perms = [p.perm for p in db.query(UserPerm).filter_by(user_id=p_both.id).all()]
check("迁移后老 depts 改成 staffs", old_perms == ["staffs"], old_perms)
check("迁移后不残留 depts", "depts" not in old_perms + both_perms, both_perms)
check("重复授权被合并成一条", both_perms == ["staffs"], both_perms)
db.close()

# 再跑一次（幂等）
with engine.begin() as conn:
    mig.up(conn)
db = dbmod.SessionLocal()
check("迁移可重复执行", [p.perm for p in db.query(UserPerm).filter_by(user_id=p_old.id).all()] == ["staffs"])
db.close()

# ---------------------------------------------------------------- 收尾
bad = [n for n, ok in results if not ok]
print(f"\n合计 {len(results) - len(bad)}/{len(results)} 通过" + ("" if not bad else f"，失败：{bad}"))
sys.exit(1 if bad else 0)
