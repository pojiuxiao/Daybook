"""按真实业务流程生成测试数据的端到端脚本（v0.11.0）。

流程：登记事件 -> 拆解任务 -> 开始办理 -> 阶段/材料/记录 -> 提交审核 -> 会签办结
      -> 归档；另覆盖拒收/重新提交/退回/整改派生/催办/周期定义/私密事件/打印页。

安全约定：
  * 绝不碰正式库。先把整个项目 copytree 到临时沙箱，再在沙箱里 import app，
    这样 DATA_DIR、模板、静态资源、上传目录全部指向沙箱。
  * 用 TestClient 打真实 HTTP 路由（含登录会话），不直接往表里塞业务数据。
  * 默认跑完即清理沙箱；用 --out <目录> 可把生成的 task.db 快照拷出来。

用法：
  python tests/review/gen_flow_testdata.py
  python tests/review/gen_flow_testdata.py --out D:/tmp/testdata --keep
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import sys
import tempfile
import traceback
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[2]
TODAY = date.today()
D = lambda n: (TODAY + timedelta(days=n)).isoformat()

# ---------------------------------------------------------------- 沙箱
PARSER = argparse.ArgumentParser()
PARSER.add_argument("--out", default="", help="把生成的 task.db 快照拷到该目录")
PARSER.add_argument("--keep", action="store_true", help="保留临时沙箱目录")
ARGS = PARSER.parse_args()

SANDBOX = Path(tempfile.mkdtemp(prefix="gen_flow_"))
PROJ = SANDBOX / "proj"
IGNORE = shutil.ignore_patterns(
    ".venv", ".git", ".workbuddy", "data", "dist", "__pycache__",
    "*.pyc", "*.pyo", "*.db", "*.log", "_fresh_shots", "_login_shots",
    "_person_shots", "_privacy_shots", "_summary_twocol_shots", "_theme_shots",
)
shutil.copytree(ROOT, PROJ, ignore=IGNORE)
(PROJ / "data").mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(PROJ))
os.chdir(PROJ)

from sqlalchemy import create_engine, func  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import (  # noqa: E402
    Base, Department, DictItem, DocFile, IncomingDoc, Setting, Staff, Task,
    TaskApproval, TaskAttachment, TaskDef, TaskFile, TaskLog, TaskPhase,
    TaskType, User,
)
from fastapi.testclient import TestClient  # noqa: E402

ENGINE = create_engine(
    "sqlite:///" + (PROJ / "data" / "task.db").as_posix(),
    connect_args={"check_same_thread": False},
)
dbmod.engine = ENGINE
dbmod.SessionLocal = sessionmaker(bind=ENGINE, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
Base.metadata.create_all(bind=ENGINE)

# ---------------------------------------------------------------- 记录器
STEPS: list[dict] = []
ISSUES: list[dict] = []
OBSERVATIONS: list[dict] = []
COUNTS: Counter = Counter()


def issue(kind: str, label: str, detail: str) -> None:
    ISSUES.append({"kind": kind, "label": label, "detail": detail})
    print(f"  !! [{kind}] {label} — {detail[:180]}")


def observe(label: str, detail: str) -> None:
    """观察项：不判定为缺陷，但值得让维护者知道的接口行为。"""
    OBSERVATIONS.append({"label": label, "detail": detail})
    print(f"  ·  [观察] {label} — {detail[:150]}")


def db():
    return dbmod.SessionLocal()


def seed_accounts() -> None:
    """只造登录账号这一项基础设施；业务数据一律走接口生成。"""
    s = db()
    s.add(User(username="flow_admin", display_name="流程管理员", role="admin",
               password_hash=hash_password("Flow@12345")))
    s.add(User(username="flow_priv", display_name="督办管理", role="privileged",
               password_hash=hash_password("Flow@12345")))
    s.commit()
    s.close()


def client(username: str = "flow_admin") -> TestClient:
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": username, "password": "Flow@12345"},
               follow_redirects=False)
    if r.status_code not in (302, 303):
        issue("LOGIN", f"登录 {username}", f"HTTP {r.status_code}")
    return c


C = None  # 当前会话（会随场景切换）


def req(method: str, path: str, *, data=None, files=None, label="",
        expect="ok", c=None) -> dict:
    """打一次真实请求，自动识别 5xx / ?err= / 预期外的成功或拒绝。

    expect: ok        —— 期望成功（无 err）
            deny      —— 期望被业务规则拒绝（有 err，且不是 5xx）
            any       —— 不校验
    """
    global C
    cc = c or C
    label = label or f"{method} {path}"
    rec: dict = {"label": label, "method": method, "path": path, "expect": expect}
    try:
        if method == "GET":
            r = cc.get(path, follow_redirects=False)
        else:
            r = cc.post(path, data=data, files=files, follow_redirects=False)
        rec["status"] = r.status_code
        loc = r.headers.get("location", "") or ""
        rec["location"] = loc
        rec["len"] = len(r.content)
        qs = parse_qs(urlparse(loc).query)
        rec["err"] = unquote(qs.get("err", [""])[0])
        rec["okmsg"] = unquote(qs.get("ok", [""])[0])
        rec["created"] = qs.get("created", [""])[0]
        body = ""
        if r.status_code >= 400 and r.headers.get("content-type", "").startswith("text"):
            body = r.text[:400]
        rec["body"] = body

        if r.status_code >= 500:
            issue("HTTP5xx", label, f"HTTP {r.status_code} {path} :: {body[:200]}")
        elif r.status_code == 422:
            issue("HTTP422", label, f"表单校验失败 {path} :: {r.text[:200]}")
        elif "err=" in loc and expect == "ok":
            issue("UNEXPECTED_DENY", label, f"预期成功却被拒：{rec['err']}")
        elif "err=" not in loc and expect == "deny":
            issue("GUARD_MISSING", label, f"预期被拦却放行：{loc}")
        elif r.status_code not in (200, 302, 303, 304) and expect != "any":
            issue("HTTP_ODD", label, f"HTTP {r.status_code} {path}")

        COUNTS["requests"] += 1
        if "err=" in loc:
            COUNTS["denied"] += 1
        if r.status_code >= 500:
            COUNTS["5xx"] += 1
    except Exception as exc:
        rec["status"] = -1
        rec["err"] = str(exc)
        rec["trace"] = traceback.format_exc(limit=6)
        issue("EXCEPTION", label, f"{type(exc).__name__}: {exc}")
    STEPS.append(rec)
    return rec


def post(path, data=None, **kw):
    return req("POST", path, data=data or {}, **kw)


def get(path, **kw):
    return req("GET", path, **kw)


def section(title: str) -> None:
    print("\n" + "=" * 72)
    print("  " + title)
    print("=" * 72)


# ---------------------------------------------------------------- A 基础数据
DEPTS = ["院办", "医保办", "医务科", "信息科", "药剂科", "护理部",
         "院感科", "质控科", "总务科", "财务科", "审计科"]
STAFF_PLAN = [
    ("张院办", "院办", "supervisor"), ("小王", "院办", "handler"),
    ("王主任", "医保办", "supervisor"), ("李医保", "医保办", "handler"),
    ("陈医务", "医务科", "supervisor"), ("林医生", "医务科", "handler"),
    ("大杨", "信息科", "supervisor"), ("杨工", "信息科", "handler"),
    ("刘药师", "药剂科", "supervisor"), ("吴药士", "药剂科", "handler"),
    ("赵护士长", "护理部", "supervisor"), ("孙护士", "护理部", "handler"),
    ("周感控", "院感科", "handler"), ("郑质控", "质控科", "handler"),
    ("钱总务", "总务科", "handler"), ("冯财务", "财务科", "handler"),
]


def step_basics():
    section("A. 基础数据：科室 / 人员 / 账号 / 字典 / 任务类型 / 审核模式")
    for n in DEPTS:
        post("/admin/depts/create", {"name": n}, label=f"新增科室 {n}")
    for name, dept, role in STAFF_PLAN:
        post("/admin/staffs/create", {"name": name, "dept": dept, "role": role,
                                      "phone": "13800000000"},
             label=f"新增人员 {name}({dept}/{role})")
    # 0 人科室停用（有在职人员的不许停用，作为守卫验证）
    post("/admin/depts/create", {"name": "临时协作组"}, label="新增空科室（供停用）")
    s = db()
    empty_dept = s.query(Department).filter_by(name="临时协作组").first()
    audit_dept = s.query(Department).filter_by(name="审计科").first()
    d_ids = {"empty": empty_dept.id if empty_dept else 0,
             "audit": audit_dept.id if audit_dept else 0}
    used_dept = s.query(Department).filter_by(name="信息科").first()
    d_ids["used"] = used_dept.id if used_dept else 0
    s.close()
    post(f"/admin/depts/{d_ids['empty']}/toggle", {}, label="停用 0 人科室（应成功）")
    post(f"/admin/depts/{d_ids['used']}/toggle", {},
         label="停用有在职人员的科室（应被拒）", expect="deny")

    # 停用人员 / 无科室人员
    post("/admin/staffs/create", {"name": "已调离", "dept": "总务科", "role": "handler"},
         label="新增待停用人员")
    s = db()
    left = s.query(Staff).filter_by(name="已调离").first()
    left_id = left.id if left else 0
    s.close()
    post(f"/admin/staffs/{left_id}/toggle", {}, label="停用人员（应成功）")

    # 账号：绑定人员 / 未绑定 / 停用
    s = db()
    def sid(name):
        o = s.query(Staff).filter_by(name=name).first()
        return o.id if o else None
    pairs = [
        ("yiban_handler", "小王", "user", "院办普通办理人"),
        ("yibao_sup", "王主任", "user", "医保办督办人"),
        ("info_handler", "杨工", "user", "信息科办理人"),
        ("info_sup", "大杨", "user", "信息科督办人"),
        ("med_handler", "林医生", "user", "医务科办理人"),
        ("own_admin", None, "admin", "管理方兜底"),
    ]
    for uname, staff_name, role, disp in pairs:
        s.add(User(username=uname, display_name=disp, role=role,
                   password_hash=hash_password("Flow@12345"),
                   staff_id=sid(staff_name) if staff_name else None))
    s.commit()
    inactive = User(username="inactive_one", display_name="停用账号", role="user",
                    active=False, password_hash=hash_password("Flow@12345"))
    s.add(inactive)
    s.commit()
    s.close()
    print("  · 账号 6 个业务账号 + 2 个基础设施账号 + 1 个停用账号")

    # 字典：各分类新增自定义取值
    for kind, label, code in [
        ("secrecy", "工作秘密", "work"), ("secrecy", "内部资料", "inner"),
        ("urgency", "限时办结", "limit"), ("urgency", "常规流转", "normal"),
    ]:
        post("/admin/dicts/create", {"kind": kind, "label": label, "code": code},
             label=f"新增字典 {kind}/{label}")
    # 任务类型 + 固定步骤
    type_ids = []
    for name, remark in [("专项整改流程", "三段式：摸底→整改→复核"),
                         ("数据报送流程", "两段式：取数→报送"),
                         ("停用旧流程", "留作停用展示")]:
        post("/admin/types/create", {"name": name, "remark": remark},
             label=f"新增任务类型 {name}")
    s = db()
    type_ids = [t.id for t in s.query(TaskType).order_by(TaskType.id).all()]
    s.close()
    for tid, steps in [(type_ids[0], [("摸底排查", 3, "信息科", "杨工"),
                                       ("整改落实", 7, "医保办", "李医保"),
                                       ("复核销号", 2, "院办", "小王")]),
                       (type_ids[1], [("提取数据", 2, "信息科", "大杨"),
                                      ("形成报表", 3, "财务科", "冯财务")])]:
        for nm, days, dept, owner in steps:
            post(f"/admin/types/{tid}/steps/create",
                 {"name": nm, "days": str(days), "dept": dept, "owner": owner,
                  "deliverable": nm + "成果", "remark": ""},
                 label=f"类型步骤 {nm}")
    post(f"/admin/types/{type_ids[2]}/toggle", {}, label="停用任务类型")
    print(f"  · 任务类型 3 个（含 1 停用），步骤共 5 条；类型 id={type_ids}")

    # 审核模式：先自审
    post("/admin/system/approval-mode", {"mode": "self"}, label="切到自审模式")
    return {"type_ids": type_ids, "dept_ids": d_ids}


# ---------------------------------------------------------------- B 事件
DOC_CASES = [
    # title, doc_no, source, recv, deadline, secrecy, urgency, importance, private, viewers, summary
    ("2026年度医保基金使用情况自查自纠", "闽医保〔2026〕38号", "市医疗保障局",
     D(-12), D(30), "内部", "加急", "重要", "", [],
     "对2025年10月至2026年9月医保结算数据开展自查自纠，形成问题清单与整改报告。"),
    ("信息系统等级保护测评整改通知", "闽卫信息〔2026〕7号", "市卫健委",
     D(-5), D(18), "秘密", "特急", "紧急", "", [],
     "等保测评发现的高危漏洞须在时限内完成整改并提交复测报告。"),
    ("关于开展季度病历质量抽查的通知", "院医务〔2026〕21号", "医务科",
     D(-3), "", "内部", "普通", "一般", "", [],
     "每季度随机抽取在架病历与终末病历各 30 份，检查书写规范。"),
    ("2025年度财务决算补充报送（已过期）", "财办〔2025〕99号", "市财政局",
     D(-90), D(-20), "内部", "普通", "一般", "", [],
     "补报决算附表，时限已过，用于验证逾期任务的高亮与统计。"),
    ("院领导批示：涉密事项专项办理", "院办密〔2026〕3号", "院办公室",
     D(-2), D(9), "机密", "特急", "紧急", "1",
     ["yibao_sup", "info_handler"],
     "指定人员可见的私密事件，用于验证事件与拆解任务的可见性继承。"),
    ("门诊药房药品追溯码上传情况通报", "闽药监〔2026〕12号", "市药监局",
     D(-8), D(12), "内部", "加急", "重要", "", [],
     "拆零药品追溯码上传率偏低，需逐条核实并补传。"),
    ("特殊字符与转义测试事件 <script>alert(1)</script>", "TEST-ESC-001", "测试来源",
     D(-1), D(7), "内部", "普通", "一般", "", [],
     '含引号 " 单引号 \' 尖括号 <b>粗体</b> 与换行，验证模板转义与导出。'),
    ("护理质量与患者满意度改进", "院护理〔2026〕5号", "护理部",
     D(-6), D(21), "内部", "普通", "一般", "", [],
     "针对满意度调查结果制定改进措施并跟踪落实。"),
    ("院感重点部门环境卫生学监测", "院感〔2026〕9号", "院感科",
     D(-4), D(15), "内部", "普通", "一般", "", [],
     "重点部门采样监测，结果异常需复测并闭环。"),
    ("总务后勤节能改造项目立项", "院总〔2026〕2号", "总务科",
     D(-1), D(45), "内部", "普通", "一般", "", [],
     "空壳事件：暂不拆解，验证事件列表的空任务展示。"),
]


def step_docs():
    section("B. 按流程起点：登记 10 个事件（覆盖密级/紧急/重要/私密/过期/无时限）")
    s = db()
    before = s.query(func.count(IncomingDoc.id)).scalar()
    s.close()
    doc_ids = []
    for i, (title, no, src, recv, dl, sec, urg, imp, priv, viewers, summ) in enumerate(DOC_CASES):
        data = {
            "title": title, "doc_no": no, "source_org": src,
            "received_date": recv, "deadline": dl, "secrecy": sec,
            "urgency": urg, "importance": imp, "supervisor": "院办督办",
            "summary": summ, "remark": f"测试数据第 {i + 1} 号事件",
            "uploader": "", "category": "original", "is_private": priv,
            "allowed_viewers": viewers,
        }
        r = post("/docs/new", data, label=f"登记事件 {i + 1}：{title[:22]}")
        loc = r.get("location", "")
        m = re.search(r"/docs/(\d+)", loc)
        if m:
            doc_ids.append(int(m.group(1)))
        else:
            issue("NO_DOC_ID", f"事件 {i + 1}", f"重定向未给出事件 id：{loc}")
    s = db()
    docs = s.query(IncomingDoc).order_by(IncomingDoc.id).all()
    real_ids = [d.id for d in docs]
    priv = [d for d in docs if d.is_private]
    s.close()
    print(f"  · 事件落库 {len(docs)} 条（新增 {len(docs) - before}），私密 {len(priv)} 条")
    if len(docs) != len(DOC_CASES):
        issue("DATA", "事件数量", f"预期 {len(DOC_CASES)}，实际 {len(docs)}")
    return real_ids


# ---------------------------------------------------------------- C 拆解
def task_rows(doc_id, spec, tids):
    """把场景声明转成拆解表单。多行同名字段用 list 值（httpx 会展开成重复键）。"""
    keys = ("title", "dept", "handle_dept", "owner", "due", "priority",
            "deliverable", "content", "type_id")
    return {k: [str(row.get(k, "")) for row in spec] for k in keys}


def step_split(doc_ids, type_ids):
    section("C. 事件拆解任务：多行 / 空行 / 各类科室与责任人 / 任务类型铺阶段")
    T1, T2 = type_ids[0], type_ids[1]
    plans = {
        0: [  # 医保自查：5 行，不同科室/优先级/时限/类型
            dict(title="导出医保结算明细数据", dept="医保办", handle_dept="信息科",
                 owner="李医保", due=D(-3), priority="high", type_id=T1,
                 deliverable="结算明细表 + 口径说明", content="导出近 12 个月医保结算明细"),
            dict(title="收费项目与物价标准比对", dept="医保办", handle_dept="医保办",
                 owner="李医保", due=D(20), priority="high", type_id=T2,
                 deliverable="比对问题清单", content="逐项比对并说明原因"),
            dict(title="住院病种分组数据核查", dept="医保办", handle_dept="医务科",
                 owner="王主任", due=D(25), priority="mid", type_id="",
                 deliverable="DRG 核查表", content="抽查 200 份病案"),
            dict(title="形成自查报告并上报", dept="院办", handle_dept="院办",
                 owner="小王", due=D(29), priority="mid", type_id="",
                 deliverable="自查报告正式文", content="汇总各科室结果"),
            dict(title="", dept="", handle_dept="", owner=""),  # 空行应被跳过
            dict(title="追溯码上传率补传", dept="药剂科", handle_dept="药剂科",
                 owner="吴药士", due="", priority="low", type_id="",
                 deliverable="补传记录", content="沿用事件时限"),
        ],
        1: [  # 等保整改
            dict(title="高危漏洞修补与验证", dept="信息科", handle_dept="信息科",
                 owner="杨工", due=D(10), priority="high", type_id=T1,
                 deliverable="修补记录 + 复测截图", content="按测评报告逐项整改"),
            dict(title="等保整改报告编制", dept="信息科", handle_dept="院办",
                 owner="大杨", due=D(17), priority="mid", type_id="",
                 deliverable="整改报告", content="汇总整改证据"),
        ],
        2: [  # 病历抽查（事件无时限）
            dict(title="抽取在架病历 30 份", dept="医务科", handle_dept="护理部",
                 owner="陈医务", due=D(10), priority="mid", type_id="",
                 deliverable="抽查清单", content="随机抽样"),
            dict(title="病历书写规范评分", dept="质控科", handle_dept="质控科",
                 owner="郑质控", due=D(14), priority="low", type_id="",
                 deliverable="评分表", content="按规范逐项打分"),
        ],
        3: [  # 已过期
            dict(title="补报决算附表", dept="财务科", handle_dept="财务科",
                 owner="冯财务", due=D(-20), priority="high", type_id="",
                 deliverable="决算附表", content="时限已过，验证逾期统计"),
        ],
        4: [  # 私密事件
            dict(title="涉密事项资料归集", dept="院办", handle_dept="院办",
                 owner="小王", due=D(5), priority="high", type_id="",
                 deliverable="归集清单", content="仅指定人员可见"),
            dict(title="涉密事项复核", dept="医保办", handle_dept="信息科",
                 owner="王主任", due=D(8), priority="mid", type_id="",
                 deliverable="复核意见", content="跨科室协办"),
        ],
        5: [
            dict(title="追溯码缺失数据补录", dept="药剂科", handle_dept="信息科",
                 owner="刘药师", due=D(6), priority="high", type_id=T2,
                 deliverable="补录台账", content="按批次补录"),
            dict(title="拆零库导入流程核对", dept="药剂科", handle_dept="药剂科",
                 owner="吴药士", due=D(11), priority="mid", type_id="",
                 deliverable="流程核对表", content="核对 isclk 标记"),
        ],
        6: [
            dict(title="特殊字符任务 <b>&\"'", dept="信息科", handle_dept="信息科",
                 owner="杨工", due=D(6), priority="mid", type_id="",
                 deliverable='含 "引号" 的交付物', content="<script>alert(1)</script>"),
        ],
        7: [
            dict(title="满意度问卷统计", dept="护理部", handle_dept="护理部",
                 owner="孙护士", due=D(12), priority="mid", type_id="",
                 deliverable="统计表", content="分科室统计"),
            dict(title="护理改进措施落实", dept="护理部", handle_dept="护理部",
                 owner="赵护士长", due=D(20), priority="low", type_id="",
                 deliverable="改进台账", content="逐条落实"),
        ],
        8: [
            dict(title="重点部门采样监测", dept="院感科", handle_dept="院感科",
                 owner="周感控", due=D(7), priority="mid", type_id="",
                 deliverable="监测报告", content="采样 40 个点位"),
        ],
        # 9 号事件故意不拆解（空壳事件）
    }
    for idx, spec in plans.items():
        did = doc_ids[idx]
        r = post(f"/docs/{did}/tasks", task_rows(did, spec, type_ids),
                 label=f"事件 {idx + 1} 拆解 {len([x for x in spec if x.get('title')])} 行")
        created = r.get("created", "")
        expect_n = len([x for x in spec if x.get("title")])
        if created and created.isdigit() and int(created) != expect_n:
            issue("DATA", f"拆解数量 事件{idx + 1}",
                  f"预期 {expect_n} 条，接口报 {created} 条")
        # 反向守卫：故意提交一个不在册责任人，应整批退回
    bad_spec = [dict(title="非法责任人任务", dept="信息科", handle_dept="信息科",
                     owner="查无此人", due=D(5), priority="mid")]
    post(f"/docs/{doc_ids[0]}/tasks", task_rows(doc_ids[0], bad_spec, type_ids),
         label="拆解：责任人不在册（应整批退回）", expect="deny")

    s = db()
    tasks = s.query(Task).order_by(Task.id).all()
    priv_tasks = [t for t in tasks if t.is_private]
    phased = [t for t in tasks if s.query(TaskPhase).filter_by(task_id=t.id).count() > 0]
    s.close()
    print(f"  · 任务落库 {len(tasks)} 条；私密继承 {len(priv_tasks)} 条；带阶段 {len(phased)} 条")
    return [t.id for t in tasks]


def pick_task(title_prefix: str) -> dict | None:
    s = db()
    t = s.query(Task).filter(Task.title.like(title_prefix + "%")).first()
    out = None
    if t:
        out = {"id": t.id, "doc_id": t.doc_id, "title": t.title,
               "dept": t.dept, "handle_dept": t.handle_dept, "status": t.status}
    s.close()
    return out


def phases_of(tid: int) -> list[int]:
    s = db()
    ids = [p.id for p in s.query(TaskPhase).filter_by(task_id=tid).order_by(TaskPhase.id).all()]
    s.close()
    return ids


def attachments_of(tid: int) -> list[int]:
    s = db()
    ids = [a.id for a in s.query(TaskAttachment).filter_by(task_id=tid).order_by(TaskAttachment.id).all()]
    s.close()
    return ids


def files_of_doc(did: int) -> list[int]:
    s = db()
    ids = [f.id for f in s.query(DocFile).filter_by(doc_id=did).all()]
    s.close()
    return ids


def txt_file(name: str, content: bytes = b"test data\n") -> tuple:
    return ("files", (name, io.BytesIO(content), "text/plain"))


def step_flow(doc_ids, task_ids):
    section("D. 任务办理全流程（自审模式）：开始→进度→阶段→材料→佐证→提交审核→退回→办结→归档")
    main_task = pick_task("导出医保结算明细数据")
    if not main_task:
        issue("SETUP", "主线任务", "找不到导出医保结算明细数据，跳过 D 段")
        return
    tid = main_task["id"]
    C = globals()["C"]

    get(f"/tasks/{tid}", label="任务详情页 200")
    post(f"/tasks/{tid}/status", {"to": "doing", "operator": "杨工", "note": "接单开始办理"},
         label="开始办理 not_started→doing")
    post(f"/tasks/{tid}/progress", {"progress": "35", "operator": "杨工", "note": "已完成数据抽取"},
         label="办理进度 35%")
    post(f"/tasks/{tid}/log", {"content": "与医保办确认统计口径，按结算日期取整月", "operator": "杨工"},
         label="写一条办理记录")

    pids = phases_of(tid)
    print(f"  · 类型铺开阶段 {len(pids)} 个")
    for i, pid in enumerate(pids):
        post(f"/tasks/{tid}/phase/{pid}",
             {"status": "done", "result": f"第{i + 1}阶段完成，材料已归档", "operator": "杨工"},
             label=f"阶段 {i + 1} 标记完成（填办理结果）")
    post(f"/tasks/{tid}/attachment",
         {"names": "医保结算明细表（2025.10-2026.09）\n统计口径说明\n复核签字页"},
         label="添加材料清单 3 项")
    aids = attachments_of(tid)
    if aids:
        post(f"/tasks/{tid}/files",
             {"attachment_id": str(aids[0]), "uploader": "杨工", "note": "结算明细原始导出"},
             files=[txt_file("结算明细表.csv", b"code,amount\nA001,12.5\n")],
             label="上传佐证文件并归入材料项")
        post(f"/tasks/{tid}/attachment/{aids[1]}/toggle", {},
             label="切换材料项状态")
    post(f"/tasks/{tid}/urge", {"note": "请于本周五前提交口径说明"}, label="责任科室催办")

    post(f"/tasks/{tid}/status", {"to": "reviewing", "operator": "杨工", "note": "提交审核"},
         label="提交审核 doing→reviewing")
    post(f"/tasks/{tid}/status", {"to": "doing", "operator": "杨工", "note": "想裸退回"},
         label="审核态裸 to=doing 绕过（应被拦）", expect="deny")
    post(f"/tasks/{tid}/status",
         {"to": "return", "return_reason": "口径说明缺少取数范围，退回补充", "return_step": str(pids[1]) if len(pids) > 1 else ""},
         label="审核退回（写明原因+退回到的阶段）")
    post(f"/tasks/{tid}/status", {"to": "reviewing", "operator": "杨工", "note": "补充后再次提交"},
         label="补充后重新提交审核")
    post(f"/tasks/{tid}/status", {"to": "done", "operator": "王主任", "note": "审核通过，同意办结"},
         label="审核通过 reviewing→done")
    post(f"/tasks/{tid}/status", {"to": "archived", "operator": "院办"},
         label="归档（未补齐/未过冷却，应被闸拦）", expect="deny")
    post(f"/tasks/{tid}/status", {"to": "archived", "operator": "院办", "force": "1"},
         label="强制归档（留下强行痕迹）")

    # ---- 整改派生：办结 -> 整改中 -> 归档
    rect = pick_task("收费项目与物价标准比对")
    if rect:
        rid = rect["id"]
        post(f"/tasks/{rid}/status", {"to": "doing", "operator": "李医保", "note": "开始比对"},
             label="整改母任务：开始办理")
        post(f"/tasks/{rid}/status", {"to": "reviewing", "operator": "李医保", "note": "提交审核"},
             label="整改母任务：提交审核")
        post(f"/tasks/{rid}/status", {"to": "done", "operator": "王主任", "note": "自审办结"},
             label="整改母任务：办结")
        post(f"/tasks/{rid}/derive",
             {"title": "比对发现问题逐条整改", "dept": "医保办", "owner": "李医保",
              "due": D(9), "content": "对 12 条差异逐条说明并整改", "deliverable": "整改台账",
              "operator": "王主任"},
             label="从办结任务派生整改子任务")
        post(f"/tasks/{rid}/status", {"to": "rectifying", "operator": "院办", "note": "转入整改"},
             label="办结→整改中")
        post(f"/tasks/{rid}/status", {"to": "archived", "operator": "院办", "force": "1"},
             label="整改复查通过→归档")

    # ---- 拒收 / 重新提交
    rej = pick_task("住院病种分组数据核查")
    if rej:
        jid = rej["id"]
        post(f"/tasks/{jid}/reject", {"reason": "抽查病案清单尚未提供，无法开展核查"},
             label="办理科室拒收（写明理由）")
        post(f"/tasks/{jid}/status", {"to": "resubmit", "operator": "王主任", "note": "资料已补齐"},
             label="责任科室重新提交 rejected→not_started")
        post(f"/tasks/{jid}/status", {"to": "doing", "operator": "林医生", "note": "接单"},
             label="重新提交后开始办理")

    # ---- 阶段增删改移 + 应用任务类型
    ph = pick_task("高危漏洞修补与验证")
    if ph:
        pid0 = ph["id"]
        post(f"/tasks/{pid0}/status", {"to": "doing", "operator": "杨工", "note": "启动整改"},
             label="阶段样例任务：开始办理")
        post(f"/tasks/{pid0}/phases/add",
             {"name": "补充阶段：复测取证", "due": D(9), "dept": "信息科", "owner": "杨工",
              "deliverable": "复测报告", "operator": "杨工"},
             label="追加办理阶段")
        pids2 = phases_of(pid0)
        if len(pids2) >= 2:
            post(f"/tasks/{pid0}/phases/{pids2[-1]}/update",
                 {"name": "补充阶段：复测取证（改名）", "due": D(8), "dept": "信息科",
                  "owner": "大杨", "deliverable": "复测报告+截图", "operator": "杨工"},
                 label="编辑阶段（改名留痕）")
            post(f"/tasks/{pid0}/phases/{pids2[-1]}/move", {"dir": "up"},
                 label="阶段上移", expect="any")
            post(f"/tasks/{pid0}/phases/{pids2[-1]}/delete", {}, label="删除追加阶段")
        post(f"/tasks/{pid0}/phases/apply-type", {"type_id": str(TYPE_IDS[1]), "operator": "杨工"},
             label="应用另一任务类型的固定步骤")

    # ---- 任务编辑 / 删除（额外造一条再删）
    edit = pick_task("病历书写规范评分")
    if edit:
        post(f"/docs/{edit['doc_id']}/tasks/{edit['id']}/update",
             {"title": "病历书写规范评分（已修订）", "dept": "质控科",
              "handle_dept": "质控科", "owner": "郑质控", "due": D(16),
              "priority": "high", "deliverable": "评分表+问题清单",
              "content": "按最新规范逐项打分", "operator": "院办"},
             label="编辑拆解任务项（改动留痕）")
    extra_doc = doc_ids[9]
    post(f"/docs/{extra_doc}/tasks", task_rows(extra_doc, [
        dict(title="待删除的临时任务", dept="总务科", handle_dept="总务科",
             owner="钱总务", due=D(10), priority="low", deliverable="无", content="造完即删"),
    ], TYPE_IDS), label="空壳事件补拆 1 行（供删除）")
    tmp_task = pick_task("待删除的临时任务")
    if tmp_task:
        post(f"/docs/{extra_doc}/tasks/{tmp_task['id']}/delete", {},
             label="删除拆解任务项")

    # ---- 事件：编辑 / 附件上传下载删 / 删除
    esc_doc = doc_ids[6]
    post(f"/docs/{esc_doc}/edit",
         {"title": "特殊字符与转义测试事件（已编辑）", "doc_no": "TEST-ESC-001-R1",
          "source_org": "测试来源", "received_date": D(-1), "deadline": D(7),
          "secrecy": "内部", "urgency": "加急", "importance": "重要",
          "supervisor": "院办督办", "summary": "编辑后的摘要，含 <b>标签</b> 与 \"引号\"",
          "remark": "二次编辑", "is_private": "", "allowed_viewers": []},
         label="编辑事件（改标题/紧急/重要）")
    up_doc = doc_ids[1]
    post(f"/docs/{up_doc}/files", {"category": "original", "uploader": "院办"},
         files=[txt_file("等保测评报告.txt", b"level 3 findings\n"),
                txt_file("整改清单.csv", b"id,item\n1,patch\n")],
         label="事件原件上传 2 个文件")
    fids = files_of_doc(up_doc)
    if fids:
        get(f"/docs/{up_doc}/files/{fids[0]}", label="下载事件附件")
        post(f"/docs/{up_doc}/files/{fids[-1]}/delete", {}, label="删除事件附件")
    get(f"/docs/{up_doc}/files.zip", label="事件附件打包下载")
    # 造一个用完即删的事件（不拆任务，安全）
    r = post("/docs/new", {"title": "临时事件：造完即删", "doc_no": "TMP-DEL-01",
                            "source_org": "测试", "received_date": D(0), "deadline": "",
                            "secrecy": "内部", "urgency": "普通", "importance": "一般",
                            "summary": "用于验证事件删除", "remark": "", "is_private": "",
                            "allowed_viewers": []},
             label="新建临时事件（供删除）")
    m = re.search(r"/docs/(\d+)", r.get("location", ""))
    if m:
        post(f"/docs/{m.group(1)}/delete", {}, label="删除临时事件")
    print(f"  · 主线任务 {tid} 全链路走完；累计请求 {COUNTS['requests']} 次")


def step_strict(doc_ids):
    section("E. 严审模式：提交人自审拦截 / 多科室会签 / 管理员兜底")
    post("/admin/system/approval-mode", {"mode": "strict"}, label="切到严审模式")
    r = post("/docs/new", {
        "title": "严审模式会签验证事件", "doc_no": "STRICT-2026-01", "source_org": "院办",
        "received_date": D(-2), "deadline": D(14), "secrecy": "内部", "urgency": "普通",
        "importance": "一般", "supervisor": "院办督办", "summary": "验证多科室会签链路",
        "remark": "", "is_private": "", "allowed_viewers": [],
    }, label="登记严审专用事件")
    m = re.search(r"/docs/(\d+)", r.get("location", ""))
    if not m:
        issue("SETUP", "严审事件", "未取得事件 id，跳过 E 段")
        return
    sdid = int(m.group(1))
    post(f"/docs/{sdid}/tasks", task_rows(sdid, [
        dict(title="严审单科室任务", dept="医保办", handle_dept="信息科", owner="李医保",
             due=D(10), priority="mid", deliverable="会签材料", content="单科室会签"),
        dict(title="严审多科室会签任务", dept="医保办", handle_dept="信息科", owner="李医保",
             due=D(12), priority="high", deliverable="双科室会签意见", content="多科室会签"),
    ], TYPE_IDS), label="严审事件拆解 2 行")
    one = pick_task("严审单科室任务")
    multi = pick_task("严审多科室会签任务")
    if multi:
        # co_depts 当前版本没有界面写入入口，为覆盖数据可能性直接补字段（报告里说明）
        s = db()
        t = s.get(Task, multi["id"])
        t.co_depts = "信息科"
        s.commit()
        s.close()

    c_info = client("info_handler")
    c_yb = client("yibao_sup")
    c_isup = client("info_sup")
    if one:
        oid = one["id"]
        post(f"/tasks/{oid}/status", {"to": "doing", "operator": "杨工", "note": "办理完成"},
             label="严审：办理科室开始办理", c=c_info)
        post(f"/tasks/{oid}/status", {"to": "reviewing", "operator": "杨工", "note": "提交审核"},
             label="严审：办理科室提交审核", c=c_info)
        post(f"/tasks/{oid}/status", {"to": "done", "operator": "杨工", "note": "想自审"},
             label="严审：提交人自审（应被拒）", c=c_info, expect="deny")
        post(f"/tasks/{oid}/status", {"to": "done", "operator": "王主任", "note": "本科室督办人审核通过"},
             label="严审：责任科室督办人审核办结", c=c_yb)
    if multi:
        mid = multi["id"]
        post(f"/tasks/{mid}/status", {"to": "doing", "operator": "杨工", "note": "办理"},
             label="严审多科室：开始办理", c=c_info)
        post(f"/tasks/{mid}/status", {"to": "reviewing", "operator": "杨工", "note": "提交会签"},
             label="严审多科室：提交审核", c=c_info)
        post(f"/tasks/{mid}/status", {"to": "done", "operator": "王主任", "note": "医保办签批"},
             label="严审多科室：第一科室签批（应停待会签）", c=c_yb)
        post(f"/tasks/{mid}/status", {"to": "done", "operator": "大杨", "note": "信息科签批"},
             label="严审多科室：第二科室签批→办结", c=c_isup)
        s = db()
        n = s.query(TaskApproval).filter_by(task_id=mid).count()
        t = s.get(Task, mid)
        print(f"  · 会签记录 {n} 条，任务最终状态 {t.status if t else '?'}")
        s.close()
    post("/admin/system/approval-mode", {"mode": "self"}, label="恢复自审模式（留默认配置）")


def html_of(c, path, label=""):
    """取页面正文用于内容级校验（转义 / 越权泄露），顺带记录 5xx。"""
    rec = {"label": label or path, "method": "GET", "path": path, "expect": "any"}
    try:
        r = c.get(path, follow_redirects=False)
        rec["status"] = r.status_code
        rec["len"] = len(r.content)
        rec["location"] = r.headers.get("location", "")
        if r.status_code >= 500:
            issue("HTTP5xx", label or path, f"HTTP {r.status_code} {path} :: {r.text[:200]}")
        COUNTS["requests"] += 1
        STEPS.append(rec)
        return r.text if r.status_code == 200 else ""
    except Exception as exc:
        issue("EXCEPTION", label or path, f"{type(exc).__name__}: {exc}")
        STEPS.append(rec)
        return ""


def step_states():
    section("D2. 补足状态多样性：reviewing / rejected / rectifying / done / archived / 各档进度")
    s = db()
    cands = (s.query(Task).filter(Task.status == "not_started",
                                  Task.doc_id.isnot(None))
             .order_by(Task.id).all())
    picks = [{"id": t.id, "title": t.title, "doc_id": t.doc_id} for t in cands]
    s.close()
    print(f"  · 可用于补状态的未开始任务 {len(picks)} 条")

    def drive(i, label, steps):
        if i >= len(picks):
            issue("SETUP", label, "候选任务不足")
            return
        t = picks[i]
        for desc, path, data, expect in steps:
            post(path(t["id"]), data(data) if callable(data) else data,
                 label=f"{label}｜{desc}", expect=expect)

    # 待审核停留
    drive(0, "待审核停留", [
        ("开始办理", lambda i: f"/tasks/{i}/status", {"to": "doing", "note": "在办"}, "ok"),
        ("提交审核后不审", lambda i: f"/tasks/{i}/status", {"to": "reviewing", "note": "待审核停留"}, "ok"),
    ])
    # 已退回停留（拒收后不重新提交）
    if len(picks) > 1:
        t = picks[1]
        post(f"/tasks/{t['id']}/reject", {"reason": "职责范围不符，退回责任科室重新分派"},
             label="已退回停留｜拒收")
    # 整改中停留
    drive(2, "整改中停留", [
        ("开始办理", lambda i: f"/tasks/{i}/status", {"to": "doing", "note": "在办"}, "ok"),
        ("提交审核", lambda i: f"/tasks/{i}/status", {"to": "reviewing", "note": "提交"}, "ok"),
        ("审核办结", lambda i: f"/tasks/{i}/status", {"to": "done", "note": "先办结"}, "ok"),
        ("转整改中", lambda i: f"/tasks/{i}/status", {"to": "rectifying", "note": "发现问题转整改"}, "ok"),
    ])
    # 已办结（未归档）停留
    drive(3, "已办结未归档", [
        ("开始办理", lambda i: f"/tasks/{i}/status", {"to": "doing", "note": "在办"}, "ok"),
        ("提交审核", lambda i: f"/tasks/{i}/status", {"to": "reviewing", "note": "提交"}, "ok"),
        ("审核办结", lambda i: f"/tasks/{i}/status", {"to": "done", "note": "办结不归档"}, "ok"),
    ])
    # 归档停留（走强制，绕开冷却）
    drive(4, "归档停留", [
        ("开始办理", lambda i: f"/tasks/{i}/status", {"to": "doing", "note": "在办"}, "ok"),
        ("提交审核", lambda i: f"/tasks/{i}/status", {"to": "reviewing", "note": "提交"}, "ok"),
        ("审核办结", lambda i: f"/tasks/{i}/status", {"to": "done", "note": "办结"}, "ok"),
        ("强制归档", lambda i: f"/tasks/{i}/status", {"to": "archived", "force": "1"}, "ok"),
    ])
    # 各档进度（10 / 50 / 100）与已归档任务不可再改的守卫
    for idx, pct in zip(range(5, 8), (10, 50, 100)):
        if idx >= len(picks):
            break
        t = picks[idx]
        post(f"/tasks/{t['id']}/status", {"to": "doing", "note": "在办"},
             label=f"进度档 {pct}%｜开始办理")
        post(f"/tasks/{t['id']}/progress", {"progress": str(pct), "note": f"进度 {pct}%"},
             label=f"进度档 {pct}%｜填报进度")
    if len(picks) > 4:
        t = picks[4]
        post(f"/tasks/{t['id']}/files", {"uploader": "院办"},
             files=[txt_file("归档后补传.txt")],
             label="已归档任务再传佐证（应被拒）", expect="deny")
        post(f"/tasks/{t['id']}/phases/add", {"name": "归档后追加阶段"},
             label="已归档任务追加阶段（应被拒）", expect="deny")


def step_visibility(doc_ids):
    section("D3. 权限与转义硬校验：科室可见性 / 私密事件 / 打印越权 / XSS 转义")
    c_med = client("med_handler")
    c_info = client("info_handler")
    c_admin = globals()["C"]

    # 私密事件标题
    s = db()
    priv = s.query(IncomingDoc).filter(IncomingDoc.is_private.is_(True)).first()
    priv_title = priv.title if priv else "院领导批示：涉密事项专项办理"
    priv_viewers = priv.allowed_viewers if priv else ""
    s.close()
    h_med = html_of(c_med, "/docs", "医务科账号看事件列表")
    if h_med:
        leaked = priv_title in h_med
        if leaked:
            issue("PRIVACY", "私密事件泄露给未授权账号",
                  f"med_handler 不在 allowed_viewers({priv_viewers}) 却在 /docs 看到「{priv_title[:20]}」")
        else:
            print("  · 私密事件对未授权账号不可见：PASS")

    # 跨科室任务：挑一条与信息科毫无关系的任务（护理部自办自审）
    s = db()
    cross = s.query(Task).filter_by(title="满意度问卷统计").first()
    cross_title = cross.title if cross else "满意度问卷统计"
    s.close()
    for who, cc, path, tag in [
        ("info_handler(信息科)", c_info, "/", "首页任务台账"),
        ("info_handler(信息科)", c_info, "/print/list", "打印-任务清单"),
    ]:
        body = html_of(cc, path, f"{tag}｜{who}")
        if body and cross_title in body:
            issue("VISIBILITY", f"{tag} 跨科室泄露",
                  f"{who} 在 {path} 看到医保办任务「{cross_title}」")
        elif body:
            print(f"  · {tag} 科室过滤：PASS")
    # XSS 转义：特殊字符事件标题/内容不得原样出现在 HTML
    h = html_of(c_admin, f"/docs/{doc_ids[6]}", "特殊字符事件详情")
    if h:
        for bad in ["<b>标签</b>", "<b>粗体</b>", "<script>alert(1)</script>"]:
            if bad in h:
                issue("XSS", "特殊字符未转义", f"事件详情页出现原始片段 {bad}")
        if "&lt;b&gt;" not in h:
            issue("XSS", "转义检查不确定", "页面里未见 &lt;b&gt; 转义，需人工确认")
        else:
            print("  · 特殊字符已转义：PASS")


def step_assertions(doc_ids):
    section("D4. 数据一致性断言：私密继承 / 类型铺阶段 / 强制归档留痕 / 外键完整")
    s = db()
    # 私密事件拆出的任务必须整套继承可见性
    priv = s.query(IncomingDoc).filter(IncomingDoc.is_private.is_(True)).first()
    if priv:
        kids = s.query(Task).filter(Task.doc_id == priv.id).all()
        bad = [t.id for t in kids if not t.is_private or t.allowed_viewers != priv.allowed_viewers]
        if bad:
            issue("DATA", "私密可见性继承不一致", f"任务 {bad} 与事件({priv.allowed_viewers})不符")
        else:
            print(f"  · 私密事件 {priv.id} 的 {len(kids)} 条任务完整继承可见性：PASS")
    # 按类型铺阶段：至少要有该类型的固定步骤。
    # 之后 apply-type 会按名追加、周期实例还会叠加 phases_tpl，阶段数大于步骤数是设计行为。
    types = {t.id: t for t in s.query(TaskType).all()}
    under = []
    for t in s.query(Task).filter(Task.type_id.isnot(None)).all():
        tt = types.get(t.type_id)
        if not tt:
            continue
        nstep = len(tt.steps)
        nphase = s.query(TaskPhase).filter_by(task_id=t.id).count()
        if nphase < nstep:
            under.append((t.id, t.title[:12], nstep, nphase))
    if under:
        issue("DATA", "类型固定步骤未铺齐", str(under[:5]))
    else:
        print("  · 类型固定步骤均已铺开（允许后续追加叠加）：PASS")
    # 强制归档必须留痕
    forced = s.query(Task).filter(Task.status == "archived").all()
    no_trace = [t.id for t in forced
                if not s.query(TaskLog).filter(TaskLog.task_id == t.id,
                                               TaskLog.content.like("%强制归档%")).first()]
    if no_trace:
        issue("DATA", "强制归档未留痕", f"任务 {no_trace} 归档但办理记录里找不到「强制归档」")
    else:
        print(f"  · {len(forced)} 条归档任务均有强制归档留痕：PASS")
    # 外键完整性
    orphans = {
        "phase": s.query(TaskPhase).filter(~TaskPhase.task_id.in_(s.query(Task.id))).count(),
        "log": s.query(TaskLog).filter(~TaskLog.task_id.in_(s.query(Task.id))).count(),
        "file": s.query(TaskFile).filter(~TaskFile.task_id.in_(s.query(Task.id))).count(),
        "doc_file": s.query(DocFile).filter(~DocFile.doc_id.in_(s.query(IncomingDoc.id))).count(),
    }
    if any(orphans.values()):
        issue("DATA", "孤儿记录", str(orphans))
    else:
        print(f"  · 阶段/记录/佐证/事件附件外键完整：PASS {orphans}")
    # 严审多科室会签记录
    multi = s.query(Task).filter_by(title="严审多科室会签任务").first()
    if multi:
        n = s.query(TaskApproval).filter_by(task_id=multi.id).count()
        print(f"  · 多科室会签记录 {n} 条（相关科室 2 个），最终状态 {multi.status}")
        if n != 2 or multi.status != "done":
            issue("DATA", "会签结果异常", f"记录 {n} 条，状态 {multi.status}")
    s.close()


def step_period_defs():
    section("F. 周期任务定义：周/月/季 + 手动补生成 + 停用")
    defs = [
        ("每周信息安全巡检", "week", 1, 5, 2, D(-40), D(60)),
        ("每月医保数据质量报送", "month", 5, 20, 3, D(-120), D(180)),
        ("每季度病历质量抽查", "quarter", 10, 30, 5, D(-200), D(200)),
    ]
    for name, period, gen, dur, lead, start, end in defs:
        post("/defs/new", {
            "name": name, "source": "常规工作", "dept": "信息科", "owner": "大杨",
            "type_id": str(TYPE_IDS[1]), "period": period, "gen_day": str(gen),
            "duration_days": str(dur), "lead_days": str(lead),
            "deliverable": f"{name}成果表", "content_tpl": "按模板完成本期工作并留痕",
            "phases_tpl": "准备\n执行\n复核", "start_date": start, "end_date": end,
            "skip_periods": "", "need_supervise": "", "remark": "测试数据",
        }, label=f"新增周期定义 {name}")
    post("/defs/materialize", {}, label="手动补生成到期实例")
    post("/defs/materialize", {}, label="再次补生成（应幂等，不重复建）")
    s = db()
    d = s.query(TaskDef).filter_by(name="每季度病历质量抽查").first()
    did = d.id if d else 0
    s.close()
    if did:
        post(f"/defs/{did}/toggle", {}, label="停用一条周期定义")
    s = db()
    print(f"  · 周期定义 {s.query(TaskDef).count()} 条；由定义派生任务 "
          f"{s.query(Task).filter(Task.def_id.isnot(None)).count()} 条")
    s.close()


def step_edges(doc_ids):
    section("I. 边界输入探测：空标题/非法日期/非法状态/极端进度/路径穿越/级联删除")
    # ---- 空标题与非法日期
    post("/docs/new", {
        "title": "   ", "doc_no": "EDGE-BLANK-01", "source_org": "边界测试",
        "received_date": D(0), "deadline": "不是日期", "secrecy": "内部",
        "urgency": "普通", "importance": "一般", "summary": "空标题+非法日期",
        "remark": "", "is_private": "", "allowed_viewers": [],
    }, label="空标题 + 非法日期事件", expect="any")
    s = db()
    blank = s.query(func.count(IncomingDoc.id)).filter(func.trim(IncomingDoc.title) == "").scalar()
    bad_date = s.query(IncomingDoc).filter_by(doc_no="EDGE-BLANK-01").first()
    s.close()
    if blank:
        observe("空标题事件被接受", f"登记接口未拦空白标题，已产生 {blank} 条空标题事件，列表会出现空白行")
    if bad_date and bad_date.deadline is None:
        observe("非法日期被静默吞掉", "deadline='不是日期' 解析失败后回落为空，页面没有任何提示")

    # ---- 超长标题
    long_title = "边界测试超长标题" * 40
    post("/docs/new", {
        "title": long_title, "doc_no": "EDGE-LONG-01", "source_org": "边界测试",
        "received_date": D(0), "deadline": "", "secrecy": "内部", "urgency": "普通",
        "importance": "一般", "summary": "超长", "remark": "", "is_private": "",
        "allowed_viewers": [],
    }, label="超长标题事件（440 字）", expect="any")
    s = db()
    lt = s.query(IncomingDoc).filter_by(doc_no="EDGE-LONG-01").first()
    if lt and len(lt.title) > 300:
        observe("超长标题未截断", f"模型声明 String(300)，实际存了 {len(lt.title)} 字（SQLite 不强制长度）")
    s.close()

    # ---- 非法状态值 / 极端进度
    s = db()
    ns = s.query(Task).filter_by(status="not_started").order_by(Task.id).first()
    doing = s.query(Task).filter_by(status="doing").order_by(Task.id).first()
    archived = s.query(Task).filter_by(status="archived").order_by(Task.id).first()
    ids = {"ns": ns.id if ns else 0, "doing": doing.id if doing else 0,
           "archived": archived.id if archived else 0}
    s.close()
    if ids["ns"]:
        post(f"/tasks/{ids['ns']}/status", {"to": "__hack__"},
             label="非法状态值（应被状态机拒绝）", expect="deny")
        post(f"/tasks/{ids['ns']}/status", {"to": "archived"},
             label="未开始直接归档（应被拒绝）", expect="deny")
    if ids["doing"]:
        for val, want in (("999", 100), ("-5", 0)):
            post(f"/tasks/{ids['doing']}/progress", {"progress": val, "note": "边界进度"},
                 label=f"进度边界 {val}", expect="any")
            s = db()
            t = s.get(Task, ids["doing"])
            got = t.progress if t else None
            s.close()
            if got != want:
                issue("DATA", f"进度未收敛 {val}", f"期望 {want}，实际 {got}")
            else:
                print(f"  · 进度 {val} → {got}：PASS")
    if ids["archived"]:
        post(f"/tasks/{ids['archived']}/status", {"to": "doing"},
             label="已归档任务改回办理中（应被拒）", expect="deny")

    # ---- 路径穿越文件名上传
    up_doc = doc_ids[1]
    post(f"/docs/{up_doc}/files", {"category": "original", "uploader": "边界测试"},
         files=[("files", ("..\\..\\evil.txt", io.BytesIO(b"hack\n"), "text/plain"))],
         label="上传带 ..\\ 穿越的文件名", expect="any")
    s = db()
    evil = s.query(DocFile).filter(DocFile.name.like("%evil%")).first()
    s.close()
    if evil:
        if ".." in (evil.name or "") or "\\" in (evil.name or ""):
            issue("PATH", "上传文件名未清洗", f"库里存的是 {evil.name!r}")
        else:
            print(f"  · 穿越文件名已清洗为 {evil.name!r}：PASS")
        # 落盘文件必须还在 archive 目录内
        try:
            from app.services import archive as arc
            p = arc.ARCHIVE_DIR / evil.stored_path
            real = arc.ARCHIVE_DIR.resolve()
            if not str(p.resolve()).startswith(str(real)):
                issue("PATH", "上传文件落盘越界", f"{p} 不在 {real} 内")
            else:
                print("  · 落盘路径仍在档案目录内：PASS")
        except Exception as exc:
            observe("落盘路径校验跳过", f"导入 archive 模块失败：{exc}")

    # ---- 级联删除：带阶段 / 材料 / 记录的事件删除后不许留孤儿
    r = post("/docs/new", {
        "title": "级联删除验证事件", "doc_no": "EDGE-CASCADE-01", "source_org": "边界测试",
        "received_date": D(0), "deadline": D(10), "secrecy": "内部", "urgency": "普通",
        "importance": "一般", "summary": "造完即删，验证级联", "remark": "",
        "is_private": "", "allowed_viewers": [],
    }, label="新建级联验证事件")
    m = re.search(r"/docs/(\d+)", r.get("location", ""))
    if not m:
        observe("级联删除跳过", "未取得事件 id")
        return
    cdid = int(m.group(1))
    post(f"/docs/{cdid}/tasks", task_rows(cdid, [
        dict(title="级联验证任务（带类型铺阶段）", dept="信息科", handle_dept="信息科",
             owner="杨工", due=D(5), priority="mid", type_id=TYPE_IDS[0],
             deliverable="无", content="造完即删"),
    ], TYPE_IDS), label="级联验证事件拆 1 行（带类型）")
    ct = pick_task("级联验证任务（带类型铺阶段）")
    before = {}
    if ct:
        post(f"/tasks/{ct['id']}/attachment", {"names": "材料甲\n材料乙"},
             label="级联验证：加材料项")
        post(f"/tasks/{ct['id']}/log", {"content": "级联验证办理记录", "operator": "院办"},
             label="级联验证：加办理记录")
        s = db()
        before = {
            "phase": s.query(TaskPhase).filter_by(task_id=ct["id"]).count(),
            "att": s.query(TaskAttachment).filter_by(task_id=ct["id"]).count(),
            "log": s.query(TaskLog).filter_by(task_id=ct["id"]).count(),
        }
        s.close()
    post(f"/docs/{cdid}/delete", {}, label="删除级联验证事件")
    s = db()
    gone = s.get(IncomingDoc, cdid) is None
    leftover_tasks = s.query(func.count(Task.id)).filter(Task.doc_id == cdid).scalar()
    leftover = {
        "phase": s.query(TaskPhase).filter_by(task_id=ct["id"]).count() if ct else 0,
        "att": s.query(TaskAttachment).filter_by(task_id=ct["id"]).count() if ct else 0,
        "log": s.query(TaskLog).filter_by(task_id=ct["id"]).count() if ct else 0,
    }
    s.close()
    if not gone or leftover_tasks:
        issue("DATA", "事件删除未级联", f"事件还在={not gone}，残留任务={leftover_tasks}")
    elif any(leftover.values()):
        issue("DATA", "事件删除留下孤儿子记录",
              f"删除前 {before}，删除后仍残留 {leftover}")
    else:
        print(f"  · 级联删除干净（删除前 {before} → 全 0）：PASS")


def step_pages(doc_ids, task_ids):
    section("G. 页面与导出冒烟：列表 / 打印 / 导出 / 后台 / 归档")
    tid = task_ids[0] if task_ids else 1
    did = doc_ids[0] if doc_ids else 1
    for label, path in [
        ("事件列表", "/docs"), ("任务台账", "/"), ("任务详情", f"/tasks/{tid}"),
        ("事件详情", f"/docs/{did}"), ("周期定义", "/defs"), ("归档库", "/archive"),
        ("打印中心", "/print/center"), ("打印-任务清单", "/print/list"),
        ("打印-统计汇总", "/print/summary"),
        ("打印-单任务", f"/print/task/{tid}"), ("打印-事件登记", f"/print/doc/{did}"),
        ("导出-任务 Excel", "/export/tasks.xlsx"), ("导出-统计 Excel", "/export/summary.xlsx"),
        ("后台-系统运维", "/admin/system"), ("后台-档案体检", "/admin/system?check=1"),
        ("后台-审计日志", "/admin/oplogs"), ("后台-用户", "/admin/users"),
        ("后台-人员科室", "/admin/staffs"), ("后台-字典", "/admin/dicts"),
        ("后台-任务类型", "/admin/types"), ("后台-数据概览", "/admin"),
    ]:
        get(path, label=label, expect="any")
    # 带筛选参数的组合，覆盖空串 query 的兼容分支
    for label, path in [
        ("任务列表-状态筛选", "/?status=doing"),
        ("任务列表-空状态", "/?status="),
        ("任务列表-科室筛选", "/?dept=信息科"),
        ("任务列表-空类型", "/?type_id="),
        ("事件列表-关键词", "/docs?kw=医保"),
        ("打印-按事件模式", "/print/list?mode=doc"),
        ("打印-日期范围", f"/print/list?start={D(-30)}&end={D(30)}"),
    ]:
        get(path, label=label, expect="any")


def report():
    section("H. 数据落库统计与问题汇总")
    s = db()
    tables = {
        "事件 IncomingDoc": IncomingDoc, "任务 Task": Task, "阶段 TaskPhase": TaskPhase,
        "办理记录 TaskLog": TaskLog, "材料项 TaskAttachment": TaskAttachment,
        "任务佐证 TaskFile": TaskFile, "事件附件 DocFile": DocFile,
        "字典 DictItem": DictItem, "科室 Department": Department, "人员 Staff": Staff,
        "账号 User": User, "任务类型 TaskType": TaskType, "周期定义 TaskDef": TaskDef,
        "会签 TaskApproval": TaskApproval,
    }
    for label, model in tables.items():
        print(f"  {label:22s} {s.query(func.count(model.id)).scalar():>5d}")
    statuses = dict(s.query(Task.status, func.count(Task.id)).group_by(Task.status).all())
    print(f"  {'任务状态分布':22s} {statuses}")
    private = s.query(func.count(Task.id)).filter(Task.is_private.is_(True)).scalar()
    overdue = s.query(func.count(Task.id)).filter(Task.due_date < TODAY,
                                                  Task.status.notin_(["done", "archived"])).scalar()
    print(f"  {'私密任务':22s} {private:>5d}")
    print(f"  {'逾期未办结':22s} {overdue:>5d}")
    docs_no_task = s.query(func.count(IncomingDoc.id)).filter(
        ~IncomingDoc.id.in_(s.query(Task.doc_id).filter(Task.doc_id.isnot(None)))).scalar()
    print(f"  {'未拆解事件':22s} {docs_no_task:>5d}")
    s.close()

    print(f"\n  请求总数 {COUNTS['requests']}，业务拒绝 {COUNTS['denied']}，5xx {COUNTS['5xx']}")
    kinds = Counter(i["kind"] for i in ISSUES)
    print(f"  问题 {len(ISSUES)} 项：" + (str(dict(kinds)) if kinds else "无"))
    for i in ISSUES:
        print(f"    - [{i['kind']}] {i['label']} :: {i['detail'][:160]}")
    print(f"  观察项 {len(OBSERVATIONS)} 条（不判定为缺陷）：")
    for o in OBSERVATIONS:
        print(f"    - {o['label']} :: {o['detail'][:160]}")


def main():
    global TYPE_IDS
    seed_accounts()
    global C
    C = client("flow_admin")

    basics = step_basics()
    TYPE_IDS = basics["type_ids"]
    doc_ids = step_docs()
    task_ids = step_split(doc_ids, basics["type_ids"])
    step_flow(doc_ids, task_ids)
    step_states()
    step_strict(doc_ids)
    step_period_defs()
    step_visibility(doc_ids)
    step_assertions(doc_ids)
    step_edges(doc_ids)
    step_pages(doc_ids, task_ids)
    report()

    if ARGS.out:
        outdir = Path(ARGS.out)
        outdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PROJ / "data" / "task.db", outdir / "task_testdata.db")
        (outdir / "生成记录.json").write_text(
            json.dumps({"steps": STEPS, "issues": ISSUES,
                        "observations": OBSERVATIONS, "counts": dict(COUNTS)},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n  快照已输出：{outdir / 'task_testdata.db'}")
    if ARGS.keep:
        print(f"  沙箱保留：{PROJ}")
    else:
        shutil.rmtree(SANDBOX, ignore_errors=True)
    return 1 if any(i["kind"] in ("HTTP5xx", "EXCEPTION", "UNEXPECTED_DENY") for i in ISSUES) else 0


if __name__ == "__main__":
    sys.exit(main())
