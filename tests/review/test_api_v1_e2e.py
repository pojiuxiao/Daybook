"""对外 REST API v1 端到端验证（灵北星开发自测）。

覆盖：
- 鉴权（无头 / 错令牌 / 格式错 / 有效令牌）
- 只读端点（meta/me/stats/tasks/tasks/detail/docs/docs/detail/dicts/depts/staffs）
- 写操作两段式（status/log/urge 默认 dry-run 零写入，confirm 才落库 + 审计）
- 分页 / 空参不 422 / 可见性

安全约定：
- 全程临时数据库，不碰正式库、不碰 8020。
- TestClient 不用 with，不触发 lifespan。
- 正式 data/task.db 首尾指纹比对，确保逐字节未变。

跑法：
    C:/Users/Y/.workbuddy/binaries/python/envs/default/Scripts/python.exe tests/review/test_api_v1_e2e.py
"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    try:
        print(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))
    except UnicodeEncodeError:
        print((("PASS  " if ok else "FAIL  ") + name).encode("gbk", "replace").decode("gbk"))


def section(t: str) -> None:
    print("\n--- " + t + " ---")


# 正式库指纹（首尾比对）
OFFICIAL_DB = ROOT / "data" / "task.db"
fp_before = hashlib.sha256(OFFICIAL_DB.read_bytes()).hexdigest() if OFFICIAL_DB.exists() else "MISSING"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import create_ai_token, hash_password  # noqa: E402
from app.models import (  # noqa: E402
    Department, DeptModule, IncomingDoc, OpLog, Staff, StaffModule,
    Task, TaskLog, TaskType, User,
)
from app.services import admin_service as adm  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="wb_apiv1_test_"))
DB_FILE = TMP / "test.db"
ARCHIVE = TMP / "archive"
(ARCHIVE / "docs").mkdir(parents=True, exist_ok=True)
(ARCHIVE / "tasks").mkdir(parents=True, exist_ok=True)

engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
dbmod.DATA_DIR = TMP
dbmod.DB_PATH = DB_FILE
adm.DATA_DIR = TMP
adm.DB_PATH = DB_FILE
adm.ARCHIVE_DIR = ARCHIVE

dbmod.Base.metadata.create_all(engine)
dbmod.init_db()

# 造数据：admin 用户 + 令牌、事件、任务
sdb = dbmod.SessionLocal()
sdb.add(Department(name="信息科", sort=0, active=True))
sdb.add(Department(name="财务科", sort=1, active=True))
staff = Staff(name="大杨", dept="信息科", role="handler", active=True)
sdb.add(staff)
sdb.flush()
admin = User(username="apiadmin", display_name="接口管理员", password_hash=hash_password("x"),
             role="admin", active=True)
handler = User(username="apiuser", display_name="接口办理人", password_hash=hash_password("x"),
               role="user", active=True, staff_id=staff.id)
sdb.add_all([admin, handler])
# 给信息科开 tasks 模块 + 大杨本人授权（handler 需两层授权才能建任务，A6/A7 用）
sdb.add(DeptModule(dept="信息科", module="tasks"))
sdb.add(StaffModule(staff_id=staff.id, module="tasks"))
sdb.flush()
_, ADMIN_TOKEN = create_ai_token(sdb, admin.id, "api-test-admin")
_, HANDLER_TOKEN = create_ai_token(sdb, handler.id, "api-test-user")
doc = IncomingDoc(doc_no="API〔2026〕1号", title="API 验证用事件", secrecy="内部",
                  urgency="普通", source_org="信息科", received_date=date.today())
sdb.add(doc)
sdb.flush()
task = Task(code="RW-2026-9001", title="API 验证用任务", dept="信息科", owner="大杨",
            status="doing", doc_id=doc.id, issue_date=date.today(),
            due_date=date.today().replace(year=date.today().year + 1))
sdb.add(task)
sdb.commit()
TASK_ID, DOC_ID = task.id, doc.id
sdb.close()

HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
c = TestClient(main_mod.app)


def jget(path: str, headers=None, **kw):
    return c.get(path, headers=headers if headers is not None else HEADERS, **kw)


# ================================================================ 1. 鉴权
section("鉴权")
for name, headers, want in [
    ("无 Authorization → 401", {}, 401),
    ("Bearer 空 → 401", {"Authorization": "Bearer "}, 401),
    ("格式错 token → 401", {"Authorization": "Bearer wrongtoken"}, 401),
    ("错令牌 → 401", {"Authorization": "Bearer tm_nonexistent"}, 401),
    ("有效令牌 → 200", HEADERS, 200),
]:
    r = jget("/api/v1/me", headers=headers)
    check(name, r.status_code == want, f"code={r.status_code}")
    if want == 401:
        try:
            check(name + " 错误信封 ok=false", r.json().get("ok") is False)
        except Exception:
            check(name + " 返回 JSON", False, r.text[:80])

# 鉴权端点未带令牌 → 401 JSON，而不是被网页中间件 303 跳登录页
r = c.get("/api/v1/me", follow_redirects=False)
check("API 未带令牌返回 401 JSON 而非 303", r.status_code == 401 and "json" in r.headers.get("content-type", ""),
      f"code={r.status_code}")
r = c.get("/api/v1/meta", follow_redirects=False)
check("meta 无需令牌（可发现端点）", r.status_code == 200, f"code={r.status_code}")

# ================================================================ 2. 只读端点
section("只读端点")
r = jget("/api/v1/meta")
data = r.json()
check("meta ok=true", data.get("ok") is True)
check("meta 列出写端点", any("/tasks/status" in x for x in data["data"]["endpoints"]))

r = jget("/api/v1/me")
data = r.json()
check("me 返回用户名", data["data"]["username"] == "apiadmin", data["data"].get("username"))
check("me 返回 admin 角色", data["data"]["role"] == "admin")

r = jget("/api/v1/stats")
data = r.json()
check("stats ok=true", data.get("ok") is True)
check("stats 有 total 字段", "total" in data["data"], list(data["data"].keys())[:6])

r = jget("/api/v1/tasks")
data = r.json()
check("tasks 返回测试任务", any(t["code"] == "RW-2026-9001" for t in data["data"]), data.get("total"))
check("tasks 带 total/limit/offset", all(k in data for k in ("total", "limit", "offset")))
check("tasks 摘要含 status_label", "status_label" in data["data"][0])

r = jget(f"/api/v1/tasks/detail?code=RW-2026-9001")
data = r.json()
check("任务详情 ok=true", data.get("ok") is True)
check("任务详情带 content 字段", "content" in data["data"])

r = jget(f"/api/v1/tasks/detail?id={TASK_ID}")
check("任务详情按 id 也可查", r.json().get("ok") is True)

r = jget("/api/v1/tasks/detail?code=NOT-EXIST")
check("任务不存在 → 404", r.status_code == 404, f"code={r.status_code}")

r = jget("/api/v1/docs")
data = r.json()
check("docs 返回测试事件", any(d["doc_no"] == "API〔2026〕1号" for d in data["data"]))

r = jget(f"/api/v1/docs/detail?id={DOC_ID}")
data = r.json()
check("事件详情 ok=true", data.get("ok") is True)
check("事件详情带关联任务", any(t["code"] == "RW-2026-9001" for t in data["data"]["tasks"]))

r = jget("/api/v1/dicts")
check("dicts ok=true", r.json().get("ok") is True)
r = jget("/api/v1/depts")
check("depts 返回信息科", any(d.get("name") == "信息科" for d in r.json()["data"]))
r = jget("/api/v1/staffs")
check("staffs 返回大杨", any(s.get("name") == "大杨" for s in r.json()["data"]))

# 空参不 422
section("空参兼容")
for url in ["/api/v1/tasks?year=&type_id=&doc_id=&def_id=&limit=&offset=",
            "/api/v1/stats?year=", "/api/v1/docs?year=&limit=&offset="]:
    r = jget(url)
    check(f"空参不 422: {url.split('?')[0]}", r.status_code == 200, f"code={r.status_code}")

# 分页
r = jget("/api/v1/tasks?limit=1&offset=0")
data = r.json()
check("分页 limit=1 只返回 1 条", len(data["data"]) == 1, len(data["data"]))
check("分页 total 是全量", data["total"] >= 1)

# ================================================================ 3. 写操作两段式
section("写操作 dry-run 零写入")
sdb = dbmod.SessionLocal()
log_before = sdb.query(TaskLog).filter_by(task_id=TASK_ID).count()
oplog_before = sdb.query(OpLog).count()
status_before = sdb.get(Task, TASK_ID).status
sdb.close()

r = c.post("/api/v1/tasks/status", headers=HEADERS,
           json={"code": "RW-2026-9001", "status": "reviewing"})
data = r.json()
check("status dry-run ok=true", data.get("ok") is True)
check("status dry-run 标记 dry_run=true", data.get("dry_run") is True)
check("status dry-run 有 preview", "preview" in data or "data" in data)

r = c.post("/api/v1/tasks/log", headers=HEADERS,
           json={"code": "RW-2026-9001", "content": "API 测试记录"})
check("log dry-run 标记 dry_run=true", r.json().get("dry_run") is True)

r = c.post("/api/v1/tasks/urge", headers=HEADERS,
           json={"code": "RW-2026-9001", "note": "测试催办"})
check("urge dry-run 有 eligible", "eligible" in r.json()["data"])

sdb = dbmod.SessionLocal()
check("dry-run 后 TaskLog 数量不变", sdb.query(TaskLog).filter_by(task_id=TASK_ID).count() == log_before)
check("dry-run 后 OpLog 数量不变", sdb.query(OpLog).count() == oplog_before)
check("dry-run 后状态未变", sdb.get(Task, TASK_ID).status == "doing")
sdb.close()

section("写操作 confirm 落库 + 审计")
r = c.post("/api/v1/tasks/log", headers={**HEADERS, "X-Confirm": "true"},
           json={"code": "RW-2026-9001", "content": "接口写入的办理记录"})
data = r.json()
check("confirm 日志落库 ok=true", data.get("ok") is True and data.get("dry_run") is False, data)

sdb = dbmod.SessionLocal()
oplog_row = sdb.query(OpLog).order_by(OpLog.id.desc()).first()
check("审计 operator=API:apiadmin", oplog_row and oplog_row.operator == "API:apiadmin",
      getattr(oplog_row, "operator", None))
sdb.close()

# 状态流转：doing → reviewing（合法边）
r = jget(f"/api/v1/tasks/detail?code=RW-2026-9001")
r = c.post("/api/v1/tasks/status", headers=HEADERS,
           json={"code": "RW-2026-9001", "status": "reviewing"})
data = r.json()
check("status dry-run 返回预览内容", data.get("dry_run") is True and "from" in data["data"]
      and "to" in data["data"] and "allowed" in data["data"], list(data.keys()))
check("status dry-run 不落库（仍 doing）", data["data"]["from"] == "doing")

r = c.post("/api/v1/tasks/status", headers=HEADERS,
           json={"code": "RW-2026-9001", "status": "reviewing", "confirm": True})
data = r.json()
check("status confirm 落库 ok=true", data.get("ok") is True and data.get("dry_run") is False, data)
sdb = dbmod.SessionLocal()
check("状态确实变为 reviewing", sdb.get(Task, TASK_ID).status == "reviewing")
check("状态流转写了审计", sdb.query(OpLog).filter(OpLog.operator == "API:apiadmin").count() >= 1)
sdb.close()

# 非法状态边
r = c.post("/api/v1/tasks/status", headers={**HEADERS, "X-Confirm": "true"},
           json={"code": "RW-2026-9001", "status": "archived"})
check("非法流转（reviewing→archived）→ 400", r.status_code == 400, f"code={r.status_code}")

# ================================================================ 3b. 办理记录 confirm 真写入
section("办理记录 confirm 真写入")
before = None
sdb = dbmod.SessionLocal()
before = sdb.query(TaskLog).filter_by(task_id=TASK_ID).count()
sdb.close()
r = c.post("/api/v1/tasks/log", headers={**HEADERS, "X-Confirm": "true"},
           json={"code": "RW-2026-9001", "content": "接口验证办理记录", "action": "remark"})
check("log confirm ok=true", r.json().get("ok") is True and r.json().get("dry_run") is False)
sdb = dbmod.SessionLocal()
check("log confirm 真落库", sdb.query(TaskLog).filter(
      TaskLog.task_id == TASK_ID, TaskLog.content == "接口验证办理记录").count() == 1)
check("TaskLog 数量 +1", sdb.query(TaskLog).filter_by(task_id=TASK_ID).count() == before + 1)
sdb.close()

# ================================================================ 4. 普通用户可见性
section("普通用户可见性")
uh = {"Authorization": f"Bearer {HANDLER_TOKEN}"}
r = jget("/api/v1/tasks", headers=uh)
check("普通用户可调用 API", r.status_code == 200, f"code={r.status_code}")
check("普通用户 me 显示 apiuser", jget("/api/v1/me", headers=uh).json()["data"]["username"] == "apiuser")

# ================================================================ 5. v1.1.0 新端点
section("v1.1.0 GET /types 与 dicts?kind=status")
sdb = dbmod.SessionLocal()
sdb.add(TaskType(name="政策落实流程", active=True, sort=0))
sdb.add(TaskType(name="已停用流程", active=False, sort=1))
sdb.commit()
sdb.close()

r = jget("/api/v1/types")
data = r.json()
check("types ok=true", data.get("ok") is True)
check("types 只返回启用的", any(t["name"] == "政策落实流程" for t in data["data"])
      and not any(t["name"] == "已停用流程" for t in data["data"]), data["data"])
check("types 带 enabled/period", all("enabled" in t and "period" in t for t in data["data"]))

r = jget("/api/v1/dicts?kind=status")
data = r.json()
values = [x["value"] for x in data["data"]]
check("status 字典返回 10 态", len(values) == 10, values)
check("status 含整改出口", all(v in values for v in ("rectifying", "shelved", "rect_denied")), values)
check("status 带 value/label/group", all("value" in x and "label" in x and "group" in x
      for x in data["data"]))

section("v1.1.0 task_brief 补字段 + 增量拉取")
r = jget("/api/v1/tasks?code=")  # 触发列表
data = r.json()
sample = next((t for t in data["data"] if t["code"] == "RW-2026-9001"), None)
check("task_brief 含 doc_id", sample is not None and "doc_id" in sample)
check("task_brief 含 doc_no", sample is not None and "doc_no" in sample)
check("task_brief 含 updated_at", sample is not None and "updated_at" in sample)
if sample:
    import re as _re
    check("updated_at 为 YYYY-MM-DD HH:MM:SS",
          bool(_re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", sample["updated_at"])),
          sample["updated_at"])
    check("doc_no 关联正确", sample["doc_no"] == "API〔2026〕1号", sample["doc_no"])

r = jget("/api/v1/tasks?updated_since=2099-01-01 00:00:00")
check("updated_since 未来时间 → 0 条", r.json().get("total") == 0, r.json().get("total"))
r = jget("/api/v1/tasks?updated_since=bad-date")
check("updated_since 非法 → 400", r.status_code == 400, f"code={r.status_code}")

section("v1.1.0 POST /tasks 两段式 + 幂等 + 权限")
sdb = dbmod.SessionLocal()
count_before = sdb.query(Task).count()
sdb.close()

new_body = {
    "title": "API 新建任务", "dept": "信息科", "owner": "大杨",
    "due_date": (date.today().replace(year=date.today().year + 1)).isoformat(),
    "priority": "中", "external_ref": "workmg:9001", "content": "联调",
}
# dry-run 不落库
r = c.post("/api/v1/tasks", headers=HEADERS, json=new_body)
data = r.json()
check("create dry-run ok=true", data.get("ok") is True, data)
check("create dry-run 标记 dry_run=true", data.get("dry_run") is True)
check("create dry-run 不落库", data.get("idempotent") is False)
sdb = dbmod.SessionLocal()
check("dry-run 后任务数不变", sdb.query(Task).count() == count_before)
sdb.close()

# confirm 落库
r = c.post("/api/v1/tasks", headers={**HEADERS, "X-Confirm": "true"}, json=new_body)
data = r.json()
check("create confirm ok=true", data.get("ok") is True and data.get("dry_run") is False, data)
check("create 返回 code/status", bool(data.get("data", {}).get("code"))
      and data["data"].get("status") == "not_started", data.get("data"))
new_code = data["data"]["code"]
sdb = dbmod.SessionLocal()
created = sdb.query(Task).filter_by(code=new_code).first()
check("任务真落库", created is not None)
check("external_ref 写入", created and created.external_ref == "workmg:9001")
check("priority 中文映射为 mid", created and created.priority == "mid")
check("create 写了审计 create_by_api",
      sdb.query(OpLog).filter_by(action="create_by_api").count() >= 1)
sdb.close()

# 幂等：同 external_ref 再发
r = c.post("/api/v1/tasks", headers={**HEADERS, "X-Confirm": "true"}, json=new_body)
data = r.json()
check("幂等命中 idempotent=true", data.get("idempotent") is True, data)
check("幂等命中返回同一 code", data["data"].get("code") == new_code)
sdb = dbmod.SessionLocal()
check("幂等后任务数只 +1", sdb.query(Task).count() == count_before + 1)
sdb.close()

# 独立任务（方案A：doc_id 留空）
r = c.post("/api/v1/tasks", headers={**HEADERS, "X-Confirm": "true"},
           json={"title": "无事件独立任务", "dept": "信息科",
                 "external_ref": "workmg:9002"})
check("方案A 无 doc_id 建任务成功", r.json().get("ok") is True, r.json())
sdb = dbmod.SessionLocal()
indep = sdb.query(Task).filter_by(external_ref="workmg:9002").first()
check("独立任务 doc_id 为空", indep and indep.doc_id is None)
sdb.close()

# A4：科室不存在 → 400 + problems，整批不落库
sdb = dbmod.SessionLocal()
before_bad = sdb.query(Task).count()
sdb.close()
r = c.post("/api/v1/tasks", headers={**HEADERS, "X-Confirm": "true"},
           json={"title": "坏科室", "dept": "不存在的科室"})
check("科室不存在 → 400", r.status_code == 400, f"code={r.status_code}")
check("400 带 problems 数组", bool(r.json().get("error", {}).get("problems")), r.json())
sdb = dbmod.SessionLocal()
check("校验失败不落库", sdb.query(Task).count() == before_bad)
sdb.close()

# 逐条返回多个问题
r = c.post("/api/v1/tasks", headers=HEADERS,
           json={"title": "", "dept": "不存在", "due_date": "bad"})
err = r.json().get("error", {})
check("多字段错误逐条返回", len(err.get("problems", [])) >= 3, err.get("problems"))

# A6/A7：普通账号本科室 OK、跨科室 403
uh = {"Authorization": f"Bearer {HANDLER_TOKEN}"}
r = c.post("/api/v1/tasks", headers={**uh, "X-Confirm": "true"},
           json={"title": "普通账号本科室", "dept": "信息科",
                 "external_ref": "workmg:9003"})
check("A6 普通账号本科室建任务成功", r.json().get("ok") is True, r.json())
r = c.post("/api/v1/tasks", headers={**uh, "X-Confirm": "true"},
           json={"title": "普通账号跨科室", "dept": "财务科",
                 "external_ref": "workmg:9004"})
check("A7 普通账号跨科室 → 403", r.status_code == 403, f"code={r.status_code} {r.json()}")

# ================================================================ 6. 正式库未动
section("安全")
fp_after = hashlib.sha256(OFFICIAL_DB.read_bytes()).hexdigest() if OFFICIAL_DB.exists() else "MISSING"
check("正式 data/task.db 逐字节未变", fp_before == fp_after, f"{fp_before[:12]}..{fp_after[:12]}")

# ================================================================ 汇总
passed = sum(1 for _, ok, _ in RESULTS if ok)
total = len(RESULTS)
print(f"\n===== {passed}/{total} PASS =====")
if passed != total:
    print("FAILED:")
    for name, ok, extra in RESULTS:
        if not ok:
            print("  -", name, extra)
    sys.exit(1)
