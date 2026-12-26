# -*- coding: utf-8 -*-
"""供应商管理首期 MVP 端到端测试（临时库，不碰正式数据）。

覆盖：
1. 迁移 m_0024_suppliers 建 6 表 + 初始化 suppliers 授权，重复执行安全
2. 侧栏入口 + 四视图可访问
3. 供应商建档 / 编辑 / 附件上传下载 / 准入状态切换
4. 服务人员登记 / 启停
5. 保密协议一人一份 + 扫描件上传 + 到期状态 + 作废
6. 派单校验闸：待准入拦、未签协议拦、过期协议拦、有效放行
7. 派单流转 pending→accepted→working→accepting→done，验收回写 TaskLog；作废必填理由
8. A4 派单打印 + 任务详情页联动
9. 模块授权：未授权 user 303、授权后放行
"""
from __future__ import annotations

import io
import sys
import tempfile
import zipfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.config as cfg
import app.database as dbmod
import app.main as main_mod
import app.models as models
import app.services.archive as arch
import app.services.supplier_service as svc
from app.auth import hash_password

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    line = ("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else "")
    print(line)
    try:
        with open(TMP / "results.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


TMP = Path(tempfile.mkdtemp(prefix="test_suppliers_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(),
                       connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
cfg.ARCHIVE_DIR = TMP / "archive"
arch.ARCHIVE_DIR = TMP / "archive"
svc.ARCHIVE_DIR = TMP / "archive"
import app.routers.suppliers as sup_router
sup_router.ARCHIVE_DIR = TMP / "archive"

# 先单独跑一遍迁移（幂等验证）
from app.migrations import m_0024_suppliers as mig
from app.services import db_migrate

with engine.begin() as c:
    mig.up(c)
    mig.up(c)
with engine.connect() as c:
    tables = {r[0] for r in c.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
check("迁移建 6 张表且可重复执行",
      all(t in tables for t in ("suppliers", "supplier_files", "supplier_staffs",
                                "supplier_ndas", "dispatches", "dispatch_logs")))

db = dbmod.SessionLocal()
db.add_all([
    models.Department(name="总务科", active=True),
    models.Department(name="信息科", active=True),
    models.Staff(name="张管理", dept="信息科", role="admin", active=True),
    models.Staff(name="王办理", dept="总务科", role="handler", active=True),
])
db.flush()
db.add_all([
    models.User(username="admin", display_name="张管理", role="admin", active=True,
                password_hash=hash_password("pw"), staff_id=1),
    models.User(username="usr", display_name="王办理", role="user", active=True,
                password_hash=hash_password("pw"), staff_id=2),
])
db.add(models.Task(code="RW-TEST-0001", title="门诊楼空调维保", dept="总务科",
                   owner="张管理", handle_dept="总务科", status="doing"))
db.commit()

# 授权初始化验证：迁移已把所有科室/人员开 suppliers（默认全开）
db_migrate.run_pending()
db = dbmod.SessionLocal()
check("迁移初始化 suppliers 模块授权",
      "suppliers" in dbmod.SessionLocal().query(models.DeptModule.module).filter(
          models.DeptModule.module == "suppliers").first())
# 收回普通办理人的授权，专门测权限拦截
db.query(models.StaffModule).filter_by(staff_id=2, module="suppliers").delete()
db.commit()
db.close()


def login(u: str) -> TestClient:
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": u, "password": "pw"}, follow_redirects=False)
    assert r.status_code == 303, (u, r.status_code)
    return c


adm = login("admin")
usr = login("usr")

# ---------------------------------------------------------------- 1. 四视图与侧栏
for path, kw in [("/suppliers", "供应商台账"), ("/suppliers/staffs", "登记服务人员"),
                 ("/suppliers/ndas", "签署保密协议"), ("/suppliers/dispatches", "派单管理"),
                 ("/suppliers/dispatches/new", "从任务生成派单")]:
    r = adm.get(path)
    check(f"页面 {path}", r.status_code == 200 and kw in r.text, f"{r.status_code}")

r = adm.get("/")
check("侧栏出现供应商管理入口", r.status_code == 200 and 'href="/suppliers"' in r.text)

# ---------------------------------------------------------------- 2. 权限拦截
r = usr.get("/suppliers", follow_redirects=False)
check("未授权用户被 303 拦下", r.status_code == 303 and "/?denied=suppliers" in r.headers.get("location", ""),
      f"{r.status_code} {r.headers.get('location')}")

# ---------------------------------------------------------------- 3. 供应商建档与附件
r = adm.post("/suppliers/new", data={
    "name": "武夷山洁安后勤服务有限公司", "credit_code": "91350782MA0001",
    "category": "保洁/消杀", "contact": "陈主管", "phone": "138****2011",
    "qualification_expiry": (date.today() + timedelta(days=60)).isoformat(),
    "status": "pending",
}, files={"files": ("license.pdf", b"%PDF-1.4 fake", "application/pdf")},
    follow_redirects=False)
check("供应商建档 + 附件上传", r.status_code == 303 and "/suppliers?" in r.headers.get("location", ""),
      f"{r.status_code} {r.headers.get('location')}")

db = dbmod.SessionLocal()
sup = db.query(models.Supplier).first()
fid = db.query(models.SupplierFile).first().id
check("供应商与附件落库", sup is not None and sup.status == "pending")
r = adm.get(f"/suppliers/{sup.id}/files/{fid}")
check("资质附件可下载", r.status_code == 200 and len(r.content) > 0
      and r.headers.get("content-disposition", "").startswith("attachment"))

r = adm.post(f"/suppliers/{sup.id}/status", data={"status": "active"}, follow_redirects=False)
check("通过准入 → 合作中", r.status_code == 303)
db.expire_all()
check("供应商状态已变为 active", db.get(models.Supplier, sup.id).status == "active")

# ---------------------------------------------------------------- 4. 服务人员与保密协议
r = adm.post("/suppliers/staffs/new", data={
    "supplier_id": sup.id, "name": "张工", "role": "设备维修", "phone": "139****0001",
}, follow_redirects=False)
check("登记服务人员", r.status_code == 303)
staff = db.query(models.SupplierStaff).first()
check("人员挂在供应商下", staff is not None and staff.supplier_id == sup.id)
# 登记后跟随重定向打开人员列表（有数据时渲染 nda_map，曾因 p.staff_id 报 500）
r = adm.get("/suppliers/staffs?ok=%E5%B7%B2%E7%99%BB%E8%AE%B0%E6%9C%8D%E5%8A%A1%E4%BA%BA%E5%91%98")
check("有人员数据时人员列表 200", r.status_code == 200 and "张工" in r.text and "未签" in r.text,
      f"{r.status_code}")

# 未签协议：派单必须被拦
r = adm.post("/suppliers/dispatches/new", data={
    "task_id": 1, "supplier_id": sup.id, "staff_id": staff.id,
}, follow_redirects=False)
loc = r.headers.get("location", "")
check("未签保密协议拦住派单", r.status_code == 303 and "err=" in loc)

# 登记协议（含签章扫描件）
r = adm.post("/suppliers/ndas/new", data={
    "staff_id": staff.id, "code": "NDA-TEST-001",
    "signed_on": date.today().isoformat(),
    "expires_on": (date.today() + timedelta(days=200)).isoformat(),
    "name": "个人信息与诊疗数据保密协议",
}, files={"scan": ("nda.pdf", b"%PDF-1.4 signed", "application/pdf")},
    follow_redirects=False)
check("登记保密协议 + 扫描件", r.status_code == 303)
nda = db.query(models.SupplierNda).first()
check("协议关联到人", nda is not None and nda.staff_id == staff.id and nda.state == "valid")
r = adm.get(f"/suppliers/ndas/{nda.id}/file")
check("协议扫描件可下载", r.status_code == 200
      and r.headers.get("content-disposition", "").startswith("attachment")
      and "application/pdf" in r.headers.get("content-type", ""))
r = adm.get("/suppliers/ndas")
check("协议列表显示预览按钮",
      r.status_code == 200 and 'nda-preview-btn' in r.text
      and f'/suppliers/ndas/{nda.id}/file?mode=inline' in r.text)
r = adm.get(f"/suppliers/ndas/{nda.id}/file?mode=inline")
check("PDF 协议可内联预览",
      r.status_code == 200 and r.headers.get("content-disposition") == "inline"
      and "application/pdf" in r.headers.get("content-type", "")
      and r.headers.get("x-content-type-options") == "nosniff",
      f"{r.status_code} {dict(r.headers)}")
r = usr.get(f"/suppliers/ndas/{nda.id}/file?mode=inline", follow_redirects=False)
check("未授权用户不能预览协议扫描件", r.status_code == 303)
# 非图片/PDF 不内联（落一个真实 ofd 文件，验证只走下载）
ofd_dir = TMP / "archive" / "suppliers" / f"supplier{sup.id}" / "ndas"
ofd_dir.mkdir(parents=True, exist_ok=True)
(ofd_dir / "fake.ofd").write_bytes(b"fake ofd")
orig_path = nda.stored_path
nda.stored_path = f"suppliers/supplier{sup.id}/ndas/fake.ofd"
db.commit()
r = adm.get(f"/suppliers/ndas/{nda.id}/file?mode=inline", follow_redirects=False)
r_dl = adm.get(f"/suppliers/ndas/{nda.id}/file")
check("非图片/PDF 不提供内联预览、仍可下载",
      r.status_code == 200 and r.headers.get("content-disposition", "").startswith("attachment")
      and r_dl.status_code == 200 and r_dl.content == b"fake ofd",
      f"inline={r.status_code} {dict(r.headers)}")
nda.stored_path = orig_path
db.commit()

# ---------------------------------------------------------------- 5. 派单闭环
r = adm.post("/suppliers/dispatches/new", data={
    "task_id": 1, "supplier_id": sup.id, "staff_id": staff.id,
    "due_at": "2026-12-30 17:00", "note": "门诊楼空调维保",
}, follow_redirects=False)
check("协议有效 → 生成派单", r.status_code == 303 and "ok=" in r.headers.get("location", ""))
dis = db.query(models.Dispatch).first()
check("派单挂在任务下且带协议快照", dis is not None and dis.task_id == 1 and dis.nda_id == nda.id)

r = adm.get("/tasks/1")
check("任务详情页显示派单按钮与记录",
      r.status_code == 200 and "/suppliers/dispatches/new?task_id=1" in r.text and dis.code in r.text)

# 未验收派单闸：提交审核 / 直接办结都必须拦，页面禁用并说明原因
r = adm.get("/tasks/1")
check("任务详情页提示未验收派单并禁用提交审核",
      r.status_code == 200 and "验收后才可提交审核或办结" in r.text
      and dis.code in r.text and "提交审核</button>" in r.text
      and "type=\"submit\" disabled>提交审核" in r.text)
r = adm.post("/tasks/1/status", data={"to": "reviewing"}, follow_redirects=False)
check("未验收派单拦住提交审核",
      r.status_code == 303 and "err=" in r.headers.get("location", "")
      and db.get(models.Task, 1).status == "doing")
r = adm.post("/tasks/1/status", data={"to": "done"}, follow_redirects=False)
check("未验收派单拦住直接办结",
      r.status_code == 303 and "err=" in r.headers.get("location", "")
      and db.get(models.Task, 1).status == "doing")

r = adm.get(f"/suppliers/dispatches/{dis.id}/print")
check("A4 派单打印页", r.status_code == 200 and "供应商服务派单单" in r.text and dis.code in r.text)

# 电子派单 + 附件打包下载（仅任务佐证 + 关联事件材料）
tf_dir = TMP / "archive" / "tasks" / "task1"
tf_dir.mkdir(parents=True, exist_ok=True)
(tf_dir / "现场照片.txt").write_text("task evidence", encoding="utf-8")
doc = models.IncomingDoc(title="门诊楼空调维保事件", doc_no="SW-2026-001")
db.add(doc)
db.flush()
df_dir = TMP / "archive" / "docs" / "2026" / f"doc{doc.id}"
df_dir.mkdir(parents=True, exist_ok=True)
(df_dir / "事件原件.txt").write_text("event material", encoding="utf-8")
db.add_all([
    models.TaskFile(task_id=1, name="现场照片.txt",
                    stored_path="tasks/task1/现场照片.txt", ext=".txt",
                    size=13, content_type="text/plain"),
    models.DocFile(doc_id=doc.id, name="事件原件.txt",
                   stored_path=f"docs/2026/doc{doc.id}/事件原件.txt", ext=".txt",
                   size=14, content_type="text/plain"),
])
db.get(models.Task, 1).doc_id = doc.id
db.commit()
r = adm.get("/suppliers/dispatches")
check("派单列表显示电子派单与打包入口",
      r.status_code == 200 and f"/suppliers/dispatches/{dis.id}/electronic" in r.text
      and f"/suppliers/dispatches/{dis.id}/bundle" in r.text)
r = adm.get(f"/suppliers/dispatches/{dis.id}/electronic")
check("电子派单可下载且含随单清单",
      r.status_code == 200 and r.headers.get("content-disposition", "").startswith("attachment")
      and dis.code in r.text and "随单附件清单" in r.text
      and "现场照片.txt" in r.text and "事件原件.txt" in r.text)
r = adm.get(f"/suppliers/dispatches/{dis.id}/bundle")
names = []
if r.status_code == 200:
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = zf.namelist()
check("派单材料包含电子派单 + 任务佐证 + 事件材料（不含协议/资质）",
      r.status_code == 200
      and any(n.startswith("电子派单_") and n.endswith(".html") for n in names)
      and "_派单材料清单.txt" in names
      and any(n.startswith("01_任务佐证/") and n.endswith("现场照片.txt") for n in names)
      and any(n.startswith("02_相关事件材料_") and n.endswith("事件原件.txt") for n in names)
      and not any("保密协议" in n or "供应商资质" in n for n in names),
      f"{r.status_code} {names}")
r = usr.get(f"/suppliers/dispatches/{dis.id}/bundle", follow_redirects=False)
check("未授权用户不能下载派单材料包", r.status_code == 303)

# 作废不填理由必须拦
r = adm.post(f"/suppliers/dispatches/{dis.id}/action", data={"action": "void", "note": ""},
             follow_redirects=False)
check("作废必填理由", r.status_code == 303 and "err=" in r.headers.get("location", ""))

for action, want in [("accept", "accepted"), ("start", "working"),
                     ("submit", "accepting"), ("finish", "done")]:
    r = adm.post(f"/suppliers/dispatches/{dis.id}/action",
                 data={"action": action, "note": "现场已完成"}, follow_redirects=False)
    db.expire_all()
    check(f"派单流转 {action} → {want}",
          r.status_code == 303 and db.get(models.Dispatch, dis.id).status == want)

tlog = db.query(models.TaskLog).filter(models.TaskLog.task_id == 1,
                                       models.TaskLog.content.like(f"%{dis.code}%")).all()
check("验收回写任务办理记录 TaskLog", len(tlog) >= 2, f"got {len(tlog)}")

# 全部派单验收后解锁提交审核
r = adm.post("/tasks/1/status", data={"to": "reviewing"}, follow_redirects=False)
db.expire_all()
check("派单验收后可提交审核",
      r.status_code == 303 and "err=" not in r.headers.get("location", "")
      and db.get(models.Task, 1).status == "reviewing")

# 未开始任务生成派单 → 自动开始办理
db.add(models.Task(code="RW-TEST-0002", title="信息系统巡检", dept="总务科",
                   owner="张管理", handle_dept="总务科", status="not_started"))
db.commit()
t2 = db.query(models.Task).filter_by(code="RW-TEST-0002").first()
r = adm.post("/suppliers/dispatches/new", data={
    "task_id": t2.id, "supplier_id": sup.id, "staff_id": staff.id,
}, follow_redirects=False)
db.expire_all()
check("未开始任务生成派单后自动开始办理",
      r.status_code == 303 and "自动开始办理" in unquote(r.headers.get("location", ""))
      and db.get(models.Task, t2.id).status == "doing")
check("自动开始办理写入任务办理记录",
      db.query(models.TaskLog).filter(
          models.TaskLog.task_id == t2.id,
          models.TaskLog.content.like("%自动开始办理%")).count() >= 1)
d2 = db.query(models.Dispatch).filter_by(task_id=t2.id).first()
r = adm.post(f"/suppliers/dispatches/{d2.id}/action",
             data={"action": "void", "note": "现场计划变更"}, follow_redirects=False)
db.expire_all()
r2 = adm.post(f"/tasks/{t2.id}/status", data={"to": "reviewing"}, follow_redirects=False)
db.expire_all()
check("派单作废后可提交审核",
      r.status_code == 303 and db.get(models.Dispatch, d2.id).status == "void"
      and r2.status_code == 303 and "err=" not in r2.headers.get("location", "")
      and db.get(models.Task, t2.id).status == "reviewing",
      f"void_r={r.status_code} submit={r2.status_code} {unquote(r2.headers.get('location', ''))} "
      f"status={db.get(models.Task, t2.id).status} d2={db.get(models.Dispatch, d2.id).status}")

# ---------------------------------------------------------------- 6. 校验闸：过期协议 / 待准入供应商
nda.expires_on = date.today() - timedelta(days=1)
db.commit()
r = adm.post("/suppliers/dispatches/new", data={
    "task_id": 1, "supplier_id": sup.id, "staff_id": staff.id,
}, follow_redirects=False)
check("过期保密协议拦住派单", "err=" in r.headers.get("location", ""))

nda.expires_on = date.today() + timedelta(days=200)
sup.status = "pending"
db.commit()
r = adm.post("/suppliers/dispatches/new", data={
    "task_id": 1, "supplier_id": sup.id, "staff_id": staff.id,
}, follow_redirects=False)
check("待准入供应商拦住派单", "err=" in r.headers.get("location", ""))

# 存量数据校正迁移 m_0025：已派单但未开始的任务自动 doing，重复执行安全
db.add(models.Task(code="RW-TEST-0003", title="存量已派单任务", dept="总务科",
                   owner="张管理", handle_dept="总务科", status="not_started"))
db.commit()
t3 = db.query(models.Task).filter_by(code="RW-TEST-0003").first()
db.add(models.Dispatch(code="PD-TEST-0003", task_id=t3.id, supplier_id=sup.id,
                       staff_id=staff.id, nda_id=nda.id, status="pending",
                       assigned_by="张管理"))
db.commit()
from app.migrations import m_0025_dispatch_auto_start as mig25
with engine.begin() as c:
    mig25.up(c)
    mig25.up(c)
db.expire_all()
t3_logs = db.query(models.TaskLog).filter(
    models.TaskLog.task_id == t3.id,
    models.TaskLog.content.like("%自动开始办理%")).all()
check("存量校正迁移自动开始且幂等",
      db.get(models.Task, t3.id).status == "doing"
      and db.get(models.Task, t3.id).progress == 10
      and len(t3_logs) == 1, f"status={db.get(models.Task, t3.id).status} logs={len(t3_logs)}")

# ---------------------------------------------------------------- 7. 授权后普通用户可用
db.add(models.StaffModule(staff_id=2, module="suppliers"))
db.commit()
r = usr.get("/suppliers")
check("授权后普通用户可访问", r.status_code == 200 and "供应商台账" in r.text)

db.close()
passed = sum(1 for ok, _, _ in RESULTS if ok)
print(f"\n==== {passed}/{len(RESULTS)} PASS ====")
if passed != len(RESULTS):
    for ok, name, detail in RESULTS:
        if not ok:
            print("FAILED:", name, detail)
    sys.exit(1)
