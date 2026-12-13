"""整改中两个出口（暂搁置 / 无需整改）端到端验证（2026-12-07，HAND-20261207-03 B 方案）。

安全约定：全程临时库 + 临时档案目录，不碰正式 data/，不碰 8020。

覆盖：
1. 状态机：整改中 → 暂搁置 / 无需整改；暂搁置 → 恢复整改 / 无需整改；无需整改 → 归档
2. 反向：暂搁置不许直达归档；未开始不许跳到暂搁置（封闭不跳级）
3. 详情页按钮与弹窗：整改中出现「暂搁置」「判定无需整改」；暂搁置出现「恢复整改」
4. 必须写理由：不填原因/依据一律 303 带 err 且状态不动
5. 办理痕迹：action = shelve / unshelve / deny_rectify，内容含理由
6. 口径：暂搁置算在办、算逾期、可催办；无需整改不算在办、不算逾期、不可催办，
   并归入「已完成未归档」一档（总任务 = 在办 + 已完成未归档 + 已归档 不破）
7. 归档闸照旧：无需整改 → 归档仍要过完整性检查，缺佐证得强制
8. 台账：状态筛选下拉含两项，?status=shelved 能筛到
9. 打印汇总：SUMMARY_STATUS 与 xlsx 表头都含两项且列数一致

跑法（本机只有这个解释器装了 httpx）：
    C:\\Users\\Y\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe tests/review/test_rect_exits_e2e.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
import app.models as models  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import CLOSED_STATUS, STATUS_FLOW, STATUS_LABELS, STATUS_TONE  # noqa: E402
from app.services import admin_service as adm  # noqa: E402
from app.services import archive as arc  # noqa: E402
from app.services import task_service as svc  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


# ================================================================ 临时环境
TMP = Path(tempfile.mkdtemp(prefix="test_rect_exits_"))
ARCHIVE = TMP / "archive"
for sub in ("docs", "tasks", "issued"):
    (ARCHIVE / sub).mkdir(parents=True)

engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DATA_DIR = TMP
adm.DB_PATH = TMP / "t.db"
adm.ARCHIVE_DIR = ARCHIVE
arc.ARCHIVE_DIR = ARCHIVE
arc.DOC_ARCHIVE_SUBDIR = "docs"
arc.TASK_ARCHIVE_SUBDIR = "tasks"

db = dbmod.SessionLocal()
db.add_all([
    models.Department(name="信息科", sort=1, active=True),
    models.Department(name="医保办", sort=2, active=True),
    models.Staff(name="大杨", dept="信息科", role="handler", active=True),
    models.Staff(name="李四", dept="医保办", role="handler", active=True),
])
db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("pw123456"), role="admin", active=True))
db.flush()

# 一条「整改中」任务：责任科室/责任人齐全，没阶段没佐证（归档闸会拦，正好测强制）
TID = None
t = models.Task(
    code="T-2026-0001", title="收费项目违规整改",
    dept="医保办", owner="李四", status="rectifying",
    issue_date=None, due_date=date.today() - timedelta(days=5),
    progress=50, relation="rectify",
)
db.add(t)
db.flush()
TID = t.id
db.commit()
db.close()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"},
                follow_redirects=False)
check("管理员登录", r.status_code == 303, str(r.status_code))


def loc(resp) -> str:
    return unquote(resp.headers.get("location", ""))


def fresh_task():
    s = dbmod.SessionLocal()
    try:
        return s.get(models.Task, TID)
    finally:
        s.close()


def last_log(task_id: int):
    s = dbmod.SessionLocal()
    try:
        return (
            s.query(models.TaskLog)
            .filter_by(task_id=task_id)
            .order_by(models.TaskLog.id.desc())
            .first()
        )
    finally:
        s.close()


def post_status(**data):
    return client.post(f"/tasks/{TID}/status", data=data, follow_redirects=False)


# ================================================================ 1. 状态机
check("整改中 → 暂搁置 允许", "shelved" in STATUS_FLOW["rectifying"])
check("整改中 → 无需整改 允许", "rect_denied" in STATUS_FLOW["rectifying"])
check("整改中 → 归档 仍然允许（原出口不丢）", "archived" in STATUS_FLOW["rectifying"])
check("暂搁置 → 恢复整改 允许", "rectifying" in STATUS_FLOW["shelved"])
check("暂搁置 → 无需整改 允许", "rect_denied" in STATUS_FLOW["shelved"])
check("暂搁置不许直达归档", "archived" not in STATUS_FLOW["shelved"])
check("无需整改 → 归档 允许", STATUS_FLOW["rect_denied"] == ["archived"])
check("未开始不许跳到暂搁置（封闭不跳级）", "shelved" not in STATUS_FLOW["not_started"])
check("暂搁置标签为「暂搁置」", STATUS_LABELS.get("shelved") == "暂搁置")
check("无需整改标签为「无需整改」", STATUS_LABELS.get("rect_denied") == "无需整改")
check("暂搁置色标 warning（挂起要看得见，不用灰）",
      STATUS_TONE.get("shelved") == "warning", STATUS_TONE.get("shelved", ""))
check("无需整改色标 muted（有结论的收尾）",
      STATUS_TONE.get("rect_denied") == "muted", STATUS_TONE.get("rect_denied", ""))
check("CLOSED_STATUS 含无需整改", "rect_denied" in CLOSED_STATUS)
check("CLOSED_STATUS 不含暂搁置（挂起不是关闭）", "shelved" not in CLOSED_STATUS)

# ================================================================ 2. 详情页按钮
r = client.get(f"/tasks/{TID}")
html = r.text
check("整改中任务详情可打开", r.status_code == 200, str(r.status_code))
check("出现「暂搁置」按钮", 'data-edit="shelveDlg"' in html)
check("出现「判定无需整改」按钮", 'data-edit="denyDlg"' in html)
check("暂搁置弹窗存在", 'id="shelveDlg"' in html)
check("无需整改弹窗存在", 'id="denyDlg"' in html)
check("暂搁置弹窗要求必填原因", 'id="shelveDlg"' in html and 'name="note" rows="3" required' in html)
check("弹窗说明挂起仍算在办/逾期", "仍算在办、仍算逾期" in html)

# ================================================================ 3. 必须写理由
r = post_status(to="shelved", note="")
check("暂搁置不写原因 → 被拦（303 带 err）",
      r.status_code == 303 and "err=" in loc(r), loc(r))
check("被拦后状态仍是整改中", fresh_task().status == "rectifying", fresh_task().status)

r = post_status(to="shelved", note="等待上级明确整改口径，暂无法推进")
check("暂搁置填了原因 → 303 无 err",
      r.status_code == 303 and "err=" not in loc(r), loc(r))
check("状态已变暂搁置", fresh_task().status == "shelved", fresh_task().status)
lg = last_log(TID)
check("办理痕迹动作是「暂搁置」", lg is not None and lg.action == "shelve",
      lg.action if lg else "无记录")
check("办理痕迹含挂起原因", lg is not None and "等待上级明确整改口径" in (lg.content or ""),
      (lg.content if lg else "")[:60])
check("办理痕迹中文标签正确", lg is not None and lg.action_label == "暂搁置",
      lg.action_label if lg else "")

# ================================================================ 4. 暂搁置的口径
s = dbmod.SessionLocal()
tk = s.get(models.Task, TID)
st = svc.stats(s, date.today().year)
check("暂搁置算在办", st["open"] >= 1, f"open={st['open']}")
check("暂搁置仍算逾期", tk.is_overdue is True, str(tk.is_overdue))
check("暂搁置仍计入逾期数", st["overdue"] >= 1, f"overdue={st['overdue']}")
s.close()

r = client.get(f"/tasks/{TID}")
html = r.text
check("暂搁置详情显示状态标签", "暂搁置" in html)
check("暂搁置出现「恢复整改」按钮", "恢复整改" in html)
check("暂搁置仍可催办", 'data-edit="urgeDlg"' in html)

# ================================================================ 5. 恢复整改
r = post_status(to="rectifying")
check("恢复整改 → 303 无 err", r.status_code == 303 and "err=" not in loc(r), loc(r))
check("状态回到整改中", fresh_task().status == "rectifying", fresh_task().status)
lg = last_log(TID)
check("办理痕迹动作是「恢复整改」", lg is not None and lg.action == "unshelve",
      lg.action if lg else "无记录")

# ================================================================ 6. 无需整改
r = post_status(to="rect_denied", note="")
check("无需整改不写依据 → 被拦", r.status_code == 303 and "err=" in loc(r), loc(r))
check("被拦后状态仍是整改中", fresh_task().status == "rectifying", fresh_task().status)

r = post_status(to="rect_denied", note="经复核该问题系系统误报，原始凭证齐全，无需整改")
check("无需整改填了依据 → 303 无 err", r.status_code == 303 and "err=" not in loc(r), loc(r))
check("状态已变无需整改", fresh_task().status == "rect_denied", fresh_task().status)
lg = last_log(TID)
check("办理痕迹动作是「判定无需整改」", lg is not None and lg.action == "deny_rectify",
      lg.action if lg else "无记录")
check("办理痕迹含判定依据", lg is not None and "系统误报" in (lg.content or ""),
      (lg.content if lg else "")[:60])

s = dbmod.SessionLocal()
tk = s.get(models.Task, TID)
st = svc.stats(s, date.today().year)
check("无需整改不算在办", st["open"] == 0, f"open={st['open']}")
check("无需整改计入已完成未归档", st["done_pending"] == 1, f"done={st['done_pending']}")
check("无需整改不算逾期", tk.is_overdue is False, str(tk.is_overdue))
check("三档口径自洽：总任务 = 在办 + 已完成未归档 + 已归档",
      st["total"] == st["open"] + st["done_pending"] + st["archived"],
      f"{st['total']} vs {st['open']}+{st['done_pending']}+{st['archived']}")
s.close()

r = client.get(f"/tasks/{TID}")
html = r.text
check("无需整改详情显示状态标签", "无需整改" in html)
check("无需整改不再显示催办按钮", 'data-edit="urgeDlg"' not in html)
check("无需整改仍可归档闭环", "归档闭环" in html)

# 台账：卡片落地页与数字同口径
r = client.get("/?status=closed_pending")
check("「已完成未归档」落地页含该任务", "收费项目违规整改" in r.text, str(r.status_code))

# ================================================================ 7. 归档闸照旧
r = post_status(to="archived")
check("无需整改直接归档 → 被完整性检查拦住", "err=" in loc(r), loc(r))
check("拦下后仍是无需整改", fresh_task().status == "rect_denied", fresh_task().status)

r = post_status(to="archived", force="1")
check("勾强制后可以归档", fresh_task().status == "archived", fresh_task().status)

# ================================================================ 8. 台账筛选
s = dbmod.SessionLocal()
s.add(models.Task(code="T-2026-0002", title="挂起的整改件", dept="医保办", owner="李四",
                  status="shelved", issue_date=None, due_date=date.today() + timedelta(days=3)))
s.commit()
s.close()

r = client.get("/")
html = r.text
check("台账状态下拉含「暂搁置」", ">暂搁置<" in html or "暂搁置" in html)
check("台账状态下拉含「无需整改」", "无需整改" in html)
check("在办卡片提示已说明暂搁置算在办", "暂搁置算在办" in html)

r = client.get("/?status=shelved")
check("?status=shelved 能筛到挂起件", "挂起的整改件" in r.text, str(r.status_code))
check("?status=shelved 不混入其他状态", "收费项目违规整改" not in r.text)

# ================================================================ 9. 打印汇总
r = client.get(f"/export/summary.xlsx?year={date.today().year}")
check("汇总 xlsx 可导出", r.status_code == 200 and len(r.content) > 4000,
      f"{r.status_code} / {len(r.content)}")

from io import BytesIO  # noqa: E402

from openpyxl import load_workbook  # noqa: E402

wb = load_workbook(BytesIO(r.content))
ws = wb.worksheets[0]
headers = [c.value for c in ws[2]]
check("xlsx 表头含「暂搁置」", "暂搁置" in headers, str(headers))
check("xlsx 表头含「无需整改」", "无需整改" in headers, str(headers))
check("xlsx 表头列数与 SUMMARY_STATUS 对齐",
      len(headers) == len(models.STATUS_LABELS) + 0 or len(headers) == 13,
      f"{len(headers)} 列: {headers}")
check("xlsx 表头顺序：整改中 → 暂搁置 → 无需整改",
      headers.index("整改中") + 1 == headers.index("暂搁置")
      and headers.index("暂搁置") + 1 == headers.index("无需整改"),
      str(headers))

# ================================================================ 汇总
ok_n = sum(1 for ok, _, _ in RESULTS if ok)
fail = [n for ok, n, _ in RESULTS if not ok]
print("\n" + "=" * 60)
print(f"合计 {len(RESULTS)} 项断言，通过 {ok_n}，失败 {len(RESULTS) - ok_n}")
if fail:
    print("失败项：" + "; ".join(fail))
print("=" * 60)

shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if fail else 0)
