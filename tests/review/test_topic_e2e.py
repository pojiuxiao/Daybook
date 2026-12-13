"""事件「专题」+ 打印中心「按专题」端到端验证（2026-12-09）。

安全约定：全程临时库 + 临时档案目录，不碰正式 data/，不碰 8020。

覆盖：
1. 迁移：m_0021 给 incoming_docs 加 topic 列，重复执行不报错；_ensure_columns 兜底同一列
2. 新增事件带专题：落库、详情显示、列表显示标签
3. 编辑事件改专题：落库、审计留痕写「专题」这一项
4. 事件列表关键字能搜到专题名
5. 打印中心 mode=topic：下拉含专题与事件数（与点进去同口径）、选中后列出该专题任务
6. /print/topic 专题册：200、封面含专题名与统计、目录含每个事件、事件节含任务表
7. 私密事件不进别人的专题册，也不计入下拉数量
8. 普通用户只看到本科室任务，事件数按可见事件算
9. 「（未归专题）」分桶可用；老事件（topic 为空）不会消失
10. 空专题访问 /print/topic → 303 回打印中心，不 500

跑法（本机只有这个解释器装了 httpx）：
    C:\\Users\\Y\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe tests/review/test_topic_e2e.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, unquote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
import app.models as models  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.services import admin_service as adm  # noqa: E402
from app.services import archive as arc  # noqa: E402
from app.services import doc_service as docsvc  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


# ================================================================ 临时环境
TMP = Path(tempfile.mkdtemp(prefix="test_topic_"))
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

TODAY = date.today()

db = dbmod.SessionLocal()
db.add_all([
    models.Department(name="信息科", sort=1, active=True),
    models.Department(name="医保办", sort=2, active=True),
])
db.flush()
db.add_all([
    models.Staff(name="张三", dept="信息科", role="handler", active=True),
    models.Staff(name="李四", dept="医保办", role="handler", active=True),
])
db.flush()
staff = {s.name: s for s in db.query(models.Staff).all()}
db.add_all([
    models.User(username="admin", display_name="管理员", password_hash=hash_password("pw123456"),
                role="admin", active=True),
    models.User(username="zhangsan", display_name="张三", password_hash=hash_password("pw123456"),
                role="user", staff_id=staff["张三"].id, active=True),
])
db.flush()
for d in ("信息科", "医保办"):
    for m in ("tasks", "docs", "print"):
        db.add(models.DeptModule(dept=d, module=m))
for n in ("张三", "李四"):
    for m in ("tasks", "docs", "print"):
        db.add(models.StaffModule(staff_id=staff[n].id, module=m))
db.flush()


def mk_doc(title, topic, dept_org="市卫健委", private=False):
    d = models.IncomingDoc(
        title=title, doc_no="", source_org=dept_org, topic=topic,
        received_date=TODAY - timedelta(days=5), deadline=TODAY + timedelta(days=20),
        is_private=private, created_by="admin",
    )
    db.add(d)
    db.flush()
    return d


def mk_task(doc, code, title, dept):
    t = models.Task(
        code=code, title=title, dept=dept, handle_dept=dept, owner="",
        status="doing", issue_date=TODAY - timedelta(days=4), due_date=TODAY + timedelta(days=10),
        doc_id=doc.id,
    )
    db.add(t)
    db.flush()
    return t


TOPIC = "2026 医保基金自查自纠"
D1 = mk_doc("关于开展医保基金自查自纠的通知", TOPIC)
D2 = mk_doc("补充报送自查材料的要求", TOPIC)
D3 = mk_doc("一条没填专题的老事件", "")
D4 = mk_doc("私密专题里的事件", "涉密专题", private=True)
mk_task(D1, "TP-0001", "信息科自查台账", "信息科")
mk_task(D1, "TP-0002", "医保办结算数据核对", "医保办")
mk_task(D2, "TP-0003", "补充材料汇总", "医保办")
db.commit()
db.close()


ADMIN_U = {"username": "admin", "role": "admin", "dept": "", "staff_name": "", "staff_role": ""}


def topics_of(topic: str, user=None) -> dict:
    s = dbmod.SessionLocal()
    try:
        return docsvc.topic_bundle(s, topic, user or ADMIN_U)
    finally:
        s.close()


def overview(user=None) -> list[dict]:
    s = dbmod.SessionLocal()
    try:
        return docsvc.topic_overview(s, user or ADMIN_U)
    finally:
        s.close()


# ================================================================ 1. 迁移
mig = (ROOT / "app" / "migrations" / "m_0021_doc_topic.py").read_text(encoding="utf-8")
check("迁移 m_0021 存在", "m_0021_doc_topic" in mig)
check("迁移只加列、不删不改", "ALTER TABLE" in mig and "DROP" not in mig.upper())
check("迁移写了幂等保护（先查 PRAGMA）", "PRAGMA table_info" in mig)
check("启动兜底 _ensure_columns 也补 topic",
      '"topic": "VARCHAR(80) NOT NULL DEFAULT \'\'"'
      in (ROOT / "app" / "database.py").read_text(encoding="utf-8").replace('""', '"'))

# ================================================================ 2. 服务层分桶
ov = overview()
names = [r["name"] for r in ov]
check("专题下拉含两个真实专题", TOPIC in names and "涉密专题" in names, str(names))
check("未归专题单独成桶", docsvc.TOPIC_NONE in names, str(names))
check("未归专题排在最后", ov[-1]["name"] == docsvc.TOPIC_NONE, str([r["name"] for r in ov]))
check("专题事件数正确（2 件）",
      next(r["count"] for r in ov if r["name"] == TOPIC) == 2,
      str([(r["name"], r["count"]) for r in ov]))

b = topics_of(TOPIC)
check("专题册事件数=2", b["doc_count"] == 2, str(b["doc_count"]))
check("专题册任务数=3", b["task_count"] == 3, str(b["task_count"]))
check("专题册事件按收文日期正序（同日期按 id 升序）",
      [d.title for d in b["docs"]][0].startswith("关于开展"), str([d.title for d in b["docs"]]))

nb = topics_of("")
check("空专题走「未归专题」分桶", nb["doc_count"] == 1 and nb["is_none"], str(nb["doc_count"]))

# 普通用户（信息科）：只看得到本科室任务，事件数不变
zh = {"username": "zhangsan", "role": "user", "dept": "信息科", "staff_name": "张三",
      "staff_role": "handler"}
b_zh = topics_of(TOPIC, zh)
check("普通用户专题册事件数=2（事件本身可见）", b_zh["doc_count"] == 2, str(b_zh["doc_count"]))
check("普通用户任务被科室过滤（只剩 1 项）", b_zh["task_count"] == 1, str(b_zh["task_count"]))
ov_zh = overview(zh)
check("普通用户下拉不含私密专题", "涉密专题" not in [r["name"] for r in ov_zh],
      str([r["name"] for r in ov_zh]))
ov_admin = overview()
check("管理员下拉含私密专题", "涉密专题" in [r["name"] for r in ov_admin],
      str([r["name"] for r in ov_admin]))

# ================================================================ 3. 页面
client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("管理员登录", r.status_code == 303, str(r.status_code))

# 3.1 新增事件带专题
r = client.post("/docs/new", data={
    "title": "新登记的自查事件", "doc_no": "闽医保〔2026〕99号", "source_org": "市医保局",
    "received_date": TODAY.isoformat(), "deadline": "", "secrecy": "内部",
    "urgency": "普通", "importance": "一般", "supervisor": "", "topic": TOPIC,
    "summary": "", "remark": "", "uploader": "", "category": "original",
}, follow_redirects=False)
check("新增事件 303 跳详情", r.status_code == 303, str(r.status_code))
new_id = int(unquote(r.headers.get("location", "")).split("?")[0].rstrip("/").split("/")[-1])
s = dbmod.SessionLocal()
new_doc = s.get(models.IncomingDoc, new_id)
check("新事件专题已落库", (new_doc.topic or "") == TOPIC, repr(new_doc.topic))
s.close()

r = client.get(f"/docs/{new_id}")
check("事件详情 200", r.status_code == 200, str(r.status_code))
check("详情显示专题名", TOPIC in r.text)
check("详情专题链到打印中心按专题页", "/print/center?mode=topic" in r.text)

r = client.get("/docs")
check("事件列表 200", r.status_code == 200, str(r.status_code))
check("列表出现专题标签", "专题 · " + TOPIC in r.text, "未找到专题标签")

r = client.get("/docs?kw=" + quote("2026 医保"))
check("关键字能搜到专题名（标题里没有这个词）",
      "新登记的自查事件" in r.text and "关于开展医保基金自查自纠的通知" in r.text,
      "按专题关键字没搜到事件")

# 3.2 编辑改专题 + 审计留痕
r = client.post(f"/docs/{new_id}/edit", data={
    "title": "新登记的自查事件", "doc_no": "闽医保〔2026〕99号", "source_org": "市医保局",
    "received_date": TODAY.isoformat(), "deadline": "", "secrecy": "内部",
    "urgency": "普通", "importance": "一般", "supervisor": "",
    "topic": "改到另一个专题", "summary": "", "remark": "",
}, follow_redirects=False)
check("编辑事件 303", r.status_code == 303, str(r.status_code))
s = dbmod.SessionLocal()
check("专题改动已落库",
      (s.get(models.IncomingDoc, new_id).topic or "") == "改到另一个专题",
      s.get(models.IncomingDoc, new_id).topic)
last_log = (s.query(models.OpLog).filter_by(entity="doc", entity_id=new_id)
            .order_by(models.OpLog.id.desc()).first())
s.close()
check("审计留痕含「专题」",
      bool(last_log) and "专题" in (last_log.detail or ""),
      (last_log.detail if last_log else "无日志"))

# 3.3 打印中心
r = client.get("/print/center?mode=topic")
check("打印中心按专题 200", r.status_code == 200, str(r.status_code))
check("打印中心有「按专题」入口", "按专题" in r.text)
check("下拉列出专题及事件数", TOPIC in r.text and "个事件" in r.text)
check("未选专题时提示选择", "请选择专题后查看清单" in r.text, "提示文案不符")

r = client.get("/print/center", params={"mode": "topic", "topic": TOPIC})
check("选中专题后 200", r.status_code == 200, str(r.status_code))
check("范围条显示专题与统计", TOPIC in r.text and "个事件 /" in r.text)
check("中心页列出该专题任务", "信息科自查台账" in r.text and "补充材料汇总" in r.text)
check("中心页出现「打印专题册」按钮", "/print/topic?topic=" in r.text)

# 3.4 专题册打印页
r = client.get("/print/topic", params={"topic": TOPIC})
html = r.text
check("专题册 200", r.status_code == 200, str(r.status_code))
check("封面含专题名", html.count(TOPIC) >= 1)
check("封面含统计（事件/任务）", "个事件" in html and "项任务" in html)
check("有目录段", "目录" in html)
check("目录含两个事件标题",
      "关于开展医保基金自查自纠的通知" in html and "补充报送自查材料的要求" in html)
check("事件节含任务表表头", "任务编号" in html and "完成时限" in html)
check("任务行都在", all(x in html for x in ("TP-0001", "TP-0002", "TP-0003")))
check("每事件一节带签字行", html.count("承办人：") == 2, str(html.count("承办人：")))

# 3.5 普通用户看专题册：任务只剩本科室
client2 = TestClient(main_mod.app)
client2.post("/login", data={"username": "zhangsan", "password": "pw123456"}, follow_redirects=False)
r = client2.get("/print/topic", params={"topic": TOPIC})
html2 = r.text
check("普通用户能开专题册", r.status_code == 200, str(r.status_code))
check("普通用户专题册含本科室任务", "信息科自查台账" in html2)
check("普通用户专题册不含别科室任务", "医保办结算数据核对" not in html2)
check("普通用户看不到私密专题", "涉密专题" not in client2.get("/print/center?mode=topic").text)

# 3.6 空专题与未归专题
r = client.get("/print/topic", follow_redirects=False)
check("空专题 303 回打印中心", r.status_code == 303, str(r.status_code))
r = client.get("/print/topic", params={"topic": docsvc.TOPIC_NONE})
check("未归专题也能出册（200）", r.status_code == 200, str(r.status_code))
check("未归专题册含老事件", "一条没填专题的老事件" in r.text)

# 3.7 事件登记表打印稿带专题
r = client.get(f"/print/doc/{new_id}")
check("登记表 200", r.status_code == 200, str(r.status_code))
check("登记表出现「专题」行", "专题" in r.text and "改到另一个专题" in r.text)

# ================================================================ 汇总
ok = sum(1 for p, _, _ in RESULTS if p)
print(f"\n合计 {len(RESULTS)} 项断言，通过 {ok}，失败 {len(RESULTS) - ok}")
sys.exit(0 if ok == len(RESULTS) else 1)
