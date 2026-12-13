"""事件「专题」改为「先建档、再选择」+ 待接收框浅红 端到端验证（2026-12-09）。

安全约定：全程临时库 + 临时档案目录，不碰正式 data/，不碰 8020。

覆盖：
A. 迁移 m_0022：把老事件用过的专题名回填成字典项；重复执行不重复插入
B. 服务层 ensure_topic / resolve_topic / topic_options 的口径
C. 登记表单与详情编辑弹窗：下拉选择 + 「＋ 新建专题…」现场建档，不再用 datalist
D. 新增/编辑事件走新专题都落库并自动建档
E. 后台「字典维护 → 事件专题」：能新增、能改名并同步历史事件
   （重点回归：改名同步绝不能误改 urgency —— 老代码 else 分支就是当 urgency 改）
F. 待接收框浅红：有待接收时卡片与顶栏都带红色状态类，没有时不渲染

跑法（本机只有这个解释器装了 httpx）：
    C:\\Users\\Y\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe tests/review/test_topic_dict_e2e.py
"""

from __future__ import annotations

import importlib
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
from app.services import admin_service as adm  # noqa: E402
from app.services import doc_service as docsvc  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


# ================================================================ 临时环境
TMP = Path(tempfile.mkdtemp(prefix="test_topicdict_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal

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


def mk_doc(title, topic):
    d = models.IncomingDoc(
        title=title, doc_no="", source_org="市卫健委", topic=topic,
        received_date=TODAY - timedelta(days=5), deadline=TODAY + timedelta(days=20),
        urgency="普通", secrecy="内部", created_by="admin",
    )
    db.add(d)
    db.flush()
    return d


# 模拟「迁移前」的库：事件已经有专题名，但字典里一档都没有
OLD_A = "2026 医保基金自查自纠"
OLD_B = "院感专项督查"
D1 = mk_doc("老事件一", OLD_A)
D2 = mk_doc("老事件二", OLD_A)
D3 = mk_doc("老事件三", OLD_B)
D4 = mk_doc("没填专题的老事件", "")
db.commit()

TOPIC_CODES = lambda: [  # noqa: E731
    r[0] for r in db.query(models.DictItem.code)
    .filter(models.DictItem.kind == "topic").order_by(models.DictItem.sort, models.DictItem.id)
]

# ================================================================ A. 迁移
mig_path = ROOT / "app" / "migrations" / "m_0022_topic_dict.py"
check("迁移文件存在", mig_path.exists())
mig_src = mig_path.read_text(encoding="utf-8")
check("迁移声明的名称正确", 'NAME = "m_0022_topic_dict"' in mig_src)
check("迁移幂等保护用 NOT EXISTS", "NOT EXISTS" in mig_src)
check("迁移不删表不改事件数据",
      "DROP TABLE" not in mig_src.upper() and "UPDATE incoming_docs" not in mig_src)
check("迁移 ORDER 比 m_0021 大", "ORDER = 7" in mig_src)

migmod = importlib.import_module("app.migrations.m_0022_topic_dict")
with engine.begin() as conn:
    migmod.up(conn)
db.expire_all()
codes = TOPIC_CODES()
check("回填：老专题 A 进字典", OLD_A in codes, str(codes))
check("回填：老专题 B 进字典", OLD_B in codes, str(codes))
check("回填：空专题不建档", "" not in codes and len(codes) == 2, str(codes))

before = len(codes)
with engine.begin() as conn:
    migmod.up(conn)
db.expire_all()
check("重复执行不重复插入", len(TOPIC_CODES()) == before, str(TOPIC_CODES()))

# ================================================================ B. 服务层
s = dbmod.SessionLocal()

# 已建档但还没有事件的专题，应出现在候选里（"先建档、后使用"的路径）
s.add(models.DictItem(kind="topic", code="只建档没用过", label="只建档没用过", sort=99))
# 只在老数据里出现、从未建档的专题：必须补在候选末尾，否则编辑老事件会被清空
s.add(models.IncomingDoc(
    title="只在数据里出现的事件", doc_no="", source_org="市卫健委",
    topic="只在数据里出现", received_date=TODAY, urgency="普通", secrecy="内部",
    created_by="admin",
))
s.commit()
opts = docsvc.topic_options(s)
check("候选含已建档专题", OLD_A in opts and "只建档没用过" in opts, str(opts))
check("候选含只在数据里出现的专题", "只在数据里出现" in opts, str(opts))
check("候选不含空串", "" not in opts)
check("候选去重", len(opts) == len(set(opts)), str(opts))
check("已建档的排在只在数据里出现的前面",
      opts.index("只建档没用过") < opts.index("只在数据里出现"), str(opts))

check("ensure_topic 新建返回同名", docsvc.ensure_topic(s, "  新专题甲  ") == "新专题甲")
s.commit()
check("ensure_topic 已落库", "新专题甲" in TOPIC_CODES())
n_before = len(TOPIC_CODES())
docsvc.ensure_topic(s, "新专题甲")
s.commit()
check("ensure_topic 幂等不重复", len(TOPIC_CODES()) == n_before, str(TOPIC_CODES()))
check("ensure_topic 空名返回空串", docsvc.ensure_topic(s, "   ") == "")

# 停用的专题被重新选用 → 自动恢复，否则下拉看不到但数据里还有
item = s.query(models.DictItem).filter_by(kind="topic", code="新专题甲").first()
item.active = False
s.commit()
docsvc.ensure_topic(s, "新专题甲")
s.commit()
check("停用专题被重新选用后自动启用", bool(item.active))

check("resolve_topic：现建名字优先",
      docsvc.resolve_topic(s, OLD_A, "现场新建乙") == "现场新建乙")
check("resolve_topic：只选不建",
      docsvc.resolve_topic(s, OLD_A, "") == OLD_A)
check("resolve_topic：选了新建但没填名字 → 空专题",
      docsvc.resolve_topic(s, docsvc.TOPIC_NEW, "") == "")
check("resolve_topic：全空 → 空专题", docsvc.resolve_topic(s, "", "") == "")
s.commit()
check("resolve_topic 现场新建的名字已建档", "现场新建乙" in TOPIC_CODES())
s.close()

# ================================================================ C/D/E/F. 接口
client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("管理员登录", r.status_code == 303, str(r.status_code))

# C. 表单渲染
r = client.get("/docs/new")
check("登记表单 200", r.status_code == 200, str(r.status_code))
html = r.text
check("专题改成下拉（有 data-topic-new 联动声明）", 'data-topic-new="topicNew"' in html)
check("下拉含「＋ 新建专题…」", "＋ 新建专题…" in html)
check("下拉列出已建档专题", OLD_A in html)
check("新建设题输入框默认隐藏", 'name="new_topic"' in html and 'id="topicNew"' in html)
check("旧的 datalist 方案已撤除", '<datalist id="topicOptions"' not in html)
check("表单引入专题联动脚本", "js/doc_topic.js" in html)
check("联动脚本文件存在",
      (ROOT / "static" / "js" / "doc_topic.js").exists())

# D. 新增事件：选已有专题
r = client.post("/docs/new", data={
    "title": "选已有专题的事件", "doc_no": "", "source_org": "市医保局",
    "received_date": TODAY.isoformat(), "deadline": "", "secrecy": "内部",
    "urgency": "普通", "importance": "一般", "supervisor": "",
    "topic": OLD_A, "new_topic": "", "summary": "", "remark": "",
    "uploader": "", "category": "original",
}, follow_redirects=False)
check("新增（选已有专题）303", r.status_code == 303, str(r.status_code))
nid = int(unquote(r.headers.get("location", "")).split("?")[0].rstrip("/").split("/")[-1])
s = dbmod.SessionLocal()
check("落库为所选专题", s.get(models.IncomingDoc, nid).topic == OLD_A,
      s.get(models.IncomingDoc, nid).topic)
s.close()

# D2. 新增事件：现场新建专题（下拉提交 __new__ + new_topic）
r = client.post("/docs/new", data={
    "title": "现场新建专题的事件", "doc_no": "", "source_org": "市医保局",
    "received_date": TODAY.isoformat(), "deadline": "", "secrecy": "内部",
    "urgency": "普通", "importance": "一般", "supervisor": "",
    "topic": docsvc.TOPIC_NEW, "new_topic": "现场新建的专题", "summary": "", "remark": "",
    "uploader": "", "category": "original",
}, follow_redirects=False)
check("新增（现场建专题）303", r.status_code == 303, str(r.status_code))
nid2 = int(unquote(r.headers.get("location", "")).split("?")[0].rstrip("/").split("/")[-1])
s = dbmod.SessionLocal()
check("落库为现场新建的名字", s.get(models.IncomingDoc, nid2).topic == "现场新建的专题",
      s.get(models.IncomingDoc, nid2).topic)
new_item = s.query(models.DictItem).filter_by(kind="topic", code="现场新建的专题").first()
check("新专题自动建档", new_item is not None)
s.close()

# D3. 选了「新建」却没填名字 → 不把 __new__ 写进库
r = client.post("/docs/new", data={
    "title": "选了新建但没填名字", "doc_no": "", "source_org": "市医保局",
    "received_date": TODAY.isoformat(), "deadline": "", "secrecy": "内部",
    "urgency": "普通", "importance": "一般", "supervisor": "",
    "topic": docsvc.TOPIC_NEW, "new_topic": "", "summary": "", "remark": "",
    "uploader": "", "category": "original",
}, follow_redirects=False)
nid3 = int(unquote(r.headers.get("location", "")).split("?")[0].rstrip("/").split("/")[-1])
s = dbmod.SessionLocal()
check("__new__ 不写进库（按未归专题）", (s.get(models.IncomingDoc, nid3).topic or "") == "",
      repr(s.get(models.IncomingDoc, nid3).topic))
s.close()

# E. 详情编辑弹窗
r = client.get(f"/docs/{nid}")
check("事件详情 200", r.status_code == 200, str(r.status_code))
check("编辑弹窗也是下拉", 'data-topic-new="editTopicNew"' in r.text)
check("编辑弹窗含未建档/新建两项",
      "＋ 新建专题…" in r.text and 'id="editTopicNew"' in r.text)

r = client.post(f"/docs/{nid}/edit", data={
    "title": "选已有专题的事件", "doc_no": "", "source_org": "市医保局",
    "received_date": TODAY.isoformat(), "deadline": "", "secrecy": "内部",
    "urgency": "普通", "importance": "一般", "supervisor": "",
    "topic": docsvc.TOPIC_NEW, "new_topic": "编辑时新建的专题", "summary": "", "remark": "",
}, follow_redirects=False)
check("编辑（现场建专题）303", r.status_code == 303, str(r.status_code))
s = dbmod.SessionLocal()
check("编辑落库新专题", s.get(models.IncomingDoc, nid).topic == "编辑时新建的专题",
      s.get(models.IncomingDoc, nid).topic)
check("编辑时新建的专题也建档",
      s.query(models.DictItem).filter_by(kind="topic", code="编辑时新建的专题").first() is not None)
s.close()

# F. 后台字典维护
r = client.get("/admin/dicts")
check("后台字典页 200", r.status_code == 200, str(r.status_code))
check("字典页出现「事件专题」分类", "事件专题" in r.text)
check("字典页列出已有专题", OLD_A in r.text)
check("字典页有新增入口（kind=topic）", 'name="kind" value="topic"' in r.text)

r = client.post("/admin/dicts/create", data={
    "kind": "topic", "label": "后台新建的专题", "code": "", "remark": "测试",
}, follow_redirects=False)
check("后台新增专题 303", r.status_code == 303, str(r.status_code))
s = dbmod.SessionLocal()
check("后台新增的专题已入库",
      s.query(models.DictItem).filter_by(kind="topic", code="后台新建的专题").first() is not None)

# 引用计数：OLD_A 下有 3 条事件（D1/D2 + 选已有专题那条，后者已被改成编辑时新建的专题）
s.expire_all()
cnt_a = s.query(models.IncomingDoc).filter(models.IncomingDoc.topic == OLD_A).count()
item_a = s.query(models.DictItem).filter_by(kind="topic", code=OLD_A).first()
check("引用计数按事件真实条数", adm.dict_item_refs(s, item_a) == cnt_a,
      f"{adm.dict_item_refs(s, item_a)} != {cnt_a}")

# 改名 + 同步历史：只动 topic，绝不能碰 urgency
r = client.post(f"/admin/dicts/{item_a.id}/update", data={
    "label": "改名后的专题", "code": "改名后的专题", "remark": "", "sync_history": "1",
}, follow_redirects=False)
check("改名 303", r.status_code == 303, str(r.status_code))
s.expire_all()
check("改名同步到事件", s.query(models.IncomingDoc).filter(
    models.IncomingDoc.topic == "改名后的专题").count() == cnt_a)
check("改名后旧名不再有事件",
      s.query(models.IncomingDoc).filter(models.IncomingDoc.topic == OLD_A).count() == 0)
check("改名没有误伤紧急程度（回归：老代码会当 urgency 改）",
      s.query(models.IncomingDoc).filter(models.IncomingDoc.urgency == "改名后的专题").count() == 0
      and s.query(models.IncomingDoc).filter(models.IncomingDoc.urgency == "普通").count() >= 3)
s.close()

# ================================================================ G. 待接收浅红
s = dbmod.SessionLocal()
issued = models.IssuedDoc(doc_no="信息〔2026〕1号", title="待接收测试发文",
                          issuer_dept="院办", receive_depts="信息科", received_depts="",
                          issue_date=TODAY)
s.add(issued)
s.commit()
s.close()

r = client.get("/docs/new")
check("有待接收时表单 200", r.status_code == 200, str(r.status_code))
check("待接收卡片用浅红底色类", 'class="card pending-card"' in r.text,
      "未找到 pending-card")
check("待接收卡片样式定义（danger-bg）",
      ".card.pending-card" in r.text and "var(--danger-bg)" in r.text)
check("顶栏待接收条也转浅红", "incoming-bar is-pending" in r.text)
check("顶栏浅红样式定义存在", ".incoming-bar.is-pending" in r.text)

# 标记已接收后，卡片不该再出现
s = dbmod.SessionLocal()
iss = s.get(models.IssuedDoc, issued.id)
iss.received_depts = "信息科"
s.commit()
s.close()
r = client.get("/docs/new")
check("无待接收时不再渲染浅红卡片", 'class="card pending-card"' not in r.text)
# 注意只查带 is-pending 的标签：样式定义里本来就有 .incoming-bar 字样
check("无待接收时顶栏条也不出现", "incoming-bar is-pending" not in r.text)

# ================================================================ H. 专题册仍可用
r = client.get("/print/center?mode=topic")
check("打印中心按专题 200", r.status_code == 200, str(r.status_code))
check("打印中心列出改名后的专题", "改名后的专题" in r.text)
r = client.get("/print/topic", params={"topic": "改名后的专题"})
check("专题册 200", r.status_code == 200, str(r.status_code))
check("专题册含该专题事件", "老事件一" in r.text and "老事件二" in r.text)

# ================================================================ 汇总
ok = sum(1 for p, _, _ in RESULTS if p)
print(f"\n合计 {len(RESULTS)} 项断言，通过 {ok}，失败 {len(RESULTS) - ok}")
sys.exit(0 if ok == len(RESULTS) else 1)
