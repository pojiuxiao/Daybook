"""首页「需要关注」区块端到端验证（2026-12-07，HAND-20261207-01 + 02）。

安全约定：全程临时库 + 临时档案目录，不碰正式 data/，不碰 8020。

覆盖：
1. 领导视角（admin / privileged）：全院逾期、三日内到期、待审核、暂搁置四个数
2. 科室督办视角（user + staff_role=supervisor）：本科室同四项，只数本科室
3. 办理人视角（user + staff_role=handler）：待我办 + 本科室逾期/临期/暂搁置
4. 「待我办」只认该我动手的状态：办理人自己提交等审的单子**不算**（反例必测）
5. 排序：逾期天数 ↓ → 紧急度 ↓ → 重要度 ↓ → 时限近 → id
6. 已归档不算逾期（口径与统计卡一致）
7. 没有人员归属 / 四项全 0 且无待办 → 整块不渲染（不留空框）
8. 跨科室不串味：办理人看不到别科室任务，也不许出现在待我办里
9. 渲染：卡片链接带 view=all（数字与点进去的条数同口径）、待我办清单有条目

跑法（本机只有这个解释器装了 httpx）：
    C:\\Users\\Y\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe tests/review/test_focus_block_e2e.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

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
from app.services import task_service as svc  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


# ================================================================ 临时环境
TMP = Path(tempfile.mkdtemp(prefix="test_focus_block_"))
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
YEAR = TODAY.year

db = dbmod.SessionLocal()
db.add_all([
    models.Department(name="信息科", sort=1, active=True),
    models.Department(name="医保办", sort=2, active=True),
    models.Department(name="财务科", sort=3, active=True),
])
db.flush()
db.add_all([
    models.Staff(name="张三", dept="信息科", role="handler", active=True),
    models.Staff(name="李四", dept="医保办", role="handler", active=True),
    models.Staff(name="王五", dept="医保办", role="supervisor", active=True),
    models.Staff(name="赵六", dept="财务科", role="handler", active=True),
])
db.flush()
staff = {s.name: s for s in db.query(models.Staff).all()}

db.add_all([
    models.User(username="admin", display_name="管理员", password_hash=hash_password("pw123456"),
                role="admin", active=True),
    models.User(username="zhangsan", display_name="张三", password_hash=hash_password("pw123456"),
                role="user", staff_id=staff["张三"].id, active=True),
    models.User(username="lisi", display_name="李四", password_hash=hash_password("pw123456"),
                role="user", staff_id=staff["李四"].id, active=True),
    models.User(username="wangwu", display_name="王五", password_hash=hash_password("pw123456"),
                role="user", staff_id=staff["王五"].id, active=True),
    models.User(username="zhaoliu", display_name="赵六", password_hash=hash_password("pw123456"),
                role="user", staff_id=staff["赵六"].id, active=True),
])
db.flush()

# 模块授权：三个科室都开 tasks；办理人本人也要被勾到（督办吃科室授权）
for d in ("信息科", "医保办", "财务科"):
    db.add(models.DeptModule(dept=d, module="tasks"))
for n in ("张三", "李四", "赵六"):
    db.add(models.StaffModule(staff_id=staff[n].id, module="tasks"))
db.flush()


def mk_doc(no: str, urgency: str, importance: str) -> models.IncomingDoc:
    d = models.IncomingDoc(
        doc_no=no, title=f"事件 {no}", source_org="市卫健委",
        received_date=TODAY - timedelta(days=30), urgency=urgency, importance=importance,
    )
    db.add(d)
    db.flush()
    return d


def mk_task(code, title, dept, handle_dept, status, due, doc, owner=""):
    t = models.Task(
        code=code, title=title, dept=dept, handle_dept=handle_dept, owner=owner,
        status=status, issue_date=TODAY - timedelta(days=20), due_date=due, doc_id=doc.id,
    )
    db.add(t)
    db.flush()
    return t


d1 = mk_doc("WJ-001", "特急", "紧急")
d2 = mk_doc("WJ-002", "普通", "一般")
d3 = mk_doc("WJ-003", "普通", "一般")
d4 = mk_doc("WJ-004", "普通", "重要")
d5 = mk_doc("WJ-005", "普通", "一般")
d6 = mk_doc("WJ-006", "普通", "一般")
d7 = mk_doc("WJ-007", "普通", "一般")

# T1：医保办在办，逾期 10 天，特急/紧急
T1 = mk_task("F-0001", "医保结算数据核查", "医保办", "医保办", "doing",
             TODAY - timedelta(days=10), d1, "李四")
# T2：医保办在办，逾期 1 天，普通/一般
T2 = mk_task("F-0002", "耗材台账补充", "医保办", "医保办", "not_started",
             TODAY - timedelta(days=1), d2, "李四")
# T8：医保办在办，逾期 1 天，特急/紧急（与 T2 同逾期天数，用来验紧急度排序）
T8 = mk_task("F-0008", "药品加成复核", "医保办", "医保办", "doing",
             TODAY - timedelta(days=1), d1, "李四")
# T3：责任科室医保办、办理科室信息科，待审核（张三提交的，等他审；王五该审）
T3 = mk_task("F-0003", "信息系统权限清理", "医保办", "信息科", "reviewing",
             TODAY + timedelta(days=10), d3, "张三")
# T4：信息科在办，两日内到期
T4 = mk_task("F-0004", "机房巡检记录", "信息科", "信息科", "doing",
             TODAY + timedelta(days=2), d4, "张三")
# T5：信息科被退回，该重新提交
T5 = mk_task("F-0005", "网络设备台账", "信息科", "信息科", "rejected",
             TODAY + timedelta(days=20), d5, "张三")
# T6：医保办暂搁置（无时限，不该算逾期）
T6 = mk_task("F-0006", "违规收费整改挂起", "医保办", "医保办", "shelved", None, d6, "李四")
# T7：医保办已归档，逾期 30 天也不该进逾期数
T7 = mk_task("F-0007", "已归档旧任务", "医保办", "医保办", "archived",
             TODAY - timedelta(days=30), d7, "李四")
db.commit()
db.close()


def user_dict(username: str) -> dict:
    """按中间件口径造一个 user 快照（focus_block 只读这些字段）。"""
    s = dbmod.SessionLocal()
    try:
        u = s.query(models.User).filter_by(username=username).first()
        return {
            "id": u.id, "username": u.username, "role": u.role,
            "staff_id": u.staff_id, "staff_name": u.staff_name, "dept": u.dept,
            "staff_role": (u.staff.role if u.staff else ""),
        }
    finally:
        s.close()


def focus_of(username: str, limit: int = 8):
    s = dbmod.SessionLocal()
    try:
        return svc.focus_block(s, user_dict(username), YEAR, limit=limit)
    finally:
        s.close()


def titles(block) -> list[str]:
    return [t.title for t in (block or {}).get("mine", [])]


def card(block, label: str) -> int:
    for c in (block or {}).get("cards", []):
        if c["label"] == label:
            return c["value"]
    return -1


# ================================================================ 1. 领导视角
lead = focus_of("admin")
check("管理员有焦点区块", lead is not None)
check("管理员视角标注「全院」", (lead or {}).get("scope_label") == "全院",
      str((lead or {}).get("scope_label")))
check("管理员 kind=leader", (lead or {}).get("kind") == "leader")
check("全院已逾期=3（T1/T2/T8）", card(lead, "已逾期") == 3, str(card(lead, "已逾期")))
check("全院三日内到期=1（T4）", card(lead, "三日内到期") == 1, str(card(lead, "三日内到期")))
check("全院待审核=1（T3）", card(lead, "待审核") == 1, str(card(lead, "待审核")))
check("全院暂搁置=1（T6）", card(lead, "暂搁置") == 1, str(card(lead, "暂搁置")))
check("已归档不进制逾期数（T7 逾期 30 天也没算）", card(lead, "已逾期") == 3)
check("领导待办清单=待审核那一批", titles(lead) == ["信息系统权限清理"], str(titles(lead)))

# ================================================================ 2. 办理人（信息科）
zh = focus_of("zhangsan")
check("张三 kind=handler", (zh or {}).get("kind") == "handler")
check("张三视角标注本科室", (zh or {}).get("scope_label") == "信息科",
      str((zh or {}).get("scope_label")))
check("张三待我办=2（T4 在办 + T5 被退回）", card(zh, "待我办") == 2, str(card(zh, "待我办")))
check("张三待我办清单不含自己提交等审的 T3", "信息系统权限清理" not in titles(zh), str(titles(zh)))
check("张三待我办清单含 T4", "机房巡检记录" in titles(zh), str(titles(zh)))
check("张三待我办清单含 T5（被退回该重新提交）", "网络设备台账" in titles(zh), str(titles(zh)))
check("信息科本科室逾期=0", card(zh, "本科室逾期") == 0, str(card(zh, "本科室逾期")))
check("信息科三日内到期=1（T4）", card(zh, "本科室三日内到期") == 1,
      str(card(zh, "本科室三日内到期")))
check("信息科暂搁置=0", card(zh, "本科室暂搁置") == 0, str(card(zh, "本科室暂搁置")))
check("张三看不到医保办任务（不串味）",
      not any(x in titles(zh) for x in ("医保结算数据核查", "耗材台账补充", "药品加成复核")),
      str(titles(zh)))

# ================================================================ 3. 办理人（医保办）+ 排序
li = focus_of("lisi")
check("李四待我办=3（T1/T2/T8）", card(li, "待我办") == 3, str(card(li, "待我办")))
check("医保办本科室逾期=3", card(li, "本科室逾期") == 3, str(card(li, "本科室逾期")))
check("医保办暂搁置=1（T6）", card(li, "本科室暂搁置") == 1, str(card(li, "本科室暂搁置")))
check("李四待我办不含已归档 T7", "已归档旧任务" not in titles(li), str(titles(li)))
check("李四待我办不含暂搁置 T6（挂起有自己的卡）", "违规收费整改挂起" not in titles(li),
      str(titles(li)))
check("排序：逾期 10 天的排第一", titles(li)[:1] == ["医保结算数据核查"], str(titles(li)))
check("排序：同逾期 1 天时特急排前面（T8 在 T2 前）",
      titles(li).index("药品加成复核") < titles(li).index("耗材台账补充"), str(titles(li)))

# 截断：limit=2 只给 2 条，但总数仍报 3
li2 = focus_of("lisi", limit=2)
check("limit=2 时清单只给 2 条", len(titles(li2)) == 2, str(titles(li2)))
check("limit 截断后总数仍是 3", (li2 or {}).get("mine_total") == 3,
      str((li2 or {}).get("mine_total")))

# ================================================================ 4. 科室督办
ww = focus_of("wangwu")
check("王五 kind=supervisor", (ww or {}).get("kind") == "supervisor")
check("王五清单标题为「本科室待审」", (ww or {}).get("mine_label") == "本科室待审",
      str((ww or {}).get("mine_label")))
check("王五待审清单含 T3", titles(ww) == ["信息系统权限清理"], str(titles(ww)))
check("医保办督办看到本科室逾期=3", card(ww, "已逾期") == 3, str(card(ww, "已逾期")))
check("医保办督办看到待审核=1", card(ww, "待审核") == 1, str(card(ww, "待审核")))
check("医保办督办看到暂搁置=1", card(ww, "暂搁置") == 1, str(card(ww, "暂搁置")))

# ================================================================ 5. 全零不渲染
zl = focus_of("zhaoliu")
check("赵六（财务科，无任务）焦点区块为 None", zl is None, str(zl))

# ================================================================ 6. 页面渲染
client = TestClient(main_mod.app)


def login(username: str) -> None:
    r = client.post("/login", data={"username": username, "password": "pw123456"},
                    follow_redirects=False)
    check(f"{username} 登录", r.status_code == 303, str(r.status_code))


login("admin")
r = client.get("/")
html = r.text
check("管理员首页 200", r.status_code == 200, str(r.status_code))
check("页面出现「需要关注」", "需要关注" in html)
check("页面出现「全院」范围标", ">全院<" in html, "未找到 scope 标签")
check("卡片链接带 view=all（数字与列表同口径）", "status=overdue" in html and "view=all" in html)
check("待我办/待审清单有锚点", 'id="focus-mine"' in html)
check("清单里能看到 T3 标题", "信息系统权限清理" in html)

login("zhangsan")
r = client.get("/")
html = r.text
check("张三首页 200", r.status_code == 200, str(r.status_code))
check("张三页面出现「待我办」", "待我办" in html)
check("张三页面出现本科室范围标", ">信息科<" in html)
check("张三页面看得到 T4", "机房巡检记录" in html)
check("张三页面看不到医保办任务", "医保结算数据核查" not in html)

login("zhaoliu")
r = client.get("/")
html = r.text
check("赵六首页 200", r.status_code == 200, str(r.status_code))
check("赵六页面不渲染关注区（全零不留空框）", "需要关注" not in html)
check("赵六页面仍是台账（有统计卡）", "总任务" in html)

# 未登录访问首页应跳登录，不该 500
anon = TestClient(main_mod.app)
r = anon.get("/", follow_redirects=False)
check("未登录访问首页 303 跳登录", r.status_code == 303, str(r.status_code))

# ================================================================ 汇总
ok = sum(1 for p, _, _ in RESULTS if p)
print(f"\n{ok}/{len(RESULTS)} 通过")
sys.exit(0 if ok == len(RESULTS) else 1)
