# -*- coding: utf-8 -*-
"""发文模块端到端测试（临时库 + 临时档案目录，不碰正式数据）。

覆盖：
1. 科室 can_issue 授权：未授权用户看不到侧栏入口、访问 /issued 被拦
2. 管理员开关授权后，该科室用户可见入口并可新建发文
3. 发文创建（含接收科室多选）+ 附件落盘
4. 接收科室在来文登记页看到发文；非接收科室看不到
5. 一键导入生成事件：文字字段带入 + 附件复制到事件档案
6. 权限拦截：非接收科室无法导入
"""
from __future__ import annotations

import io
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.config as cfg
import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.models import Department, IssuedDoc, Staff, User

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_issued_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal

# 归档目录改到临时目录：三个模块各自 from config import 了 ARCHIVE_DIR，都要改
import app.services.archive as arch
import app.services.issued_service as isvc_mod
arch.ARCHIVE_DIR = TMP / "archive"
cfg.ARCHIVE_DIR = TMP / "archive"
isvc_mod.ARCHIVE_DIR = TMP / "archive"

db = dbmod.SessionLocal()
db.add_all([
    Department(name="医保办", sort=1, active=True, can_issue=False),
    Department(name="信息科", sort=2, active=True, can_issue=True),
    Department(name="财务科", sort=3, active=True, can_issue=False),
])
db.add_all([
    Staff(name="张三", dept="医保办", role="handler", active=True),
    Staff(name="李四", dept="信息科", role="handler", active=True),
    Staff(name="王五", dept="财务科", role="handler", active=True),
])
db.add_all([
    User(username="admin", display_name="管理员", password_hash=hash_password("admin123"), role="admin", active=True),
    User(username="u_yb", display_name="医保办用户", password_hash=hash_password("admin123"), role="user", staff_id=1, active=True),
    User(username="u_xx", display_name="信息科用户", password_hash=hash_password("admin123"), role="user", staff_id=2, active=True),
    User(username="u_cw", display_name="财务科用户", password_hash=hash_password("admin123"), role="user", staff_id=3, active=True),
])
db.commit()

# 业务模块授权（2026-12-05）：发文权限从 departments.can_issue 改成「科室开通 ∩ 人员被授权」。
# 测试库不走迁移，这里手工复刻正式库 m_0019 的初始化口径：只有信息科（原 can_issue=1）开 issued。
from app.models import DeptModule, StaffModule  # noqa: E402

db.add_all([
    DeptModule(dept="信息科", module="issued"),
    StaffModule(staff_id=2, module="issued"),   # 李四（信息科办理人）
    # 财务科也开发文查看权限：用于验证「接收科室能看详情页但不能催收」
    DeptModule(dept="财务科", module="issued"),
    StaffModule(staff_id=3, module="issued"),
])
# 2026-12-06 全站授权：其余五个模块按 m_0020 口径全开（等价升级前「登录即可用」），
# 否则本用例里 /docs 这类页面会被新守卫拦掉，跟发文权限无关的断言会一起红。
for _d in ("医保办", "信息科", "财务科"):
    for _m in ("tasks", "docs", "archive", "defs", "print"):
        db.add(DeptModule(dept=_d, module=_m))
for _sid in (1, 2, 3):
    for _m in ("tasks", "docs", "archive", "defs", "print"):
        db.add(StaffModule(staff_id=_sid, module=_m))
db.commit()
db.close()

client = TestClient(main_mod.app)


def login(u: str) -> TestClient:
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": u, "password": "admin123"}, follow_redirects=False)
    check(f"{u} 登录", r.status_code in (302, 303), str(r.status_code))
    return c


admin = login("admin")
yb = login("u_yb")   # 医保办：默认无发文权限
xx = login("u_xx")   # 信息科：已授权发文
cw = login("u_cw")   # 财务科：无授权

# ---- 1. 侧栏入口按科室授权 ----
r = yb.get("/docs", follow_redirects=False)
check("无授权科室侧栏无发文入口", r.status_code == 200 and "发文登记" not in r.text, str(r.status_code))
r = xx.get("/docs", follow_redirects=False)
check("授权科室侧栏有发文入口", r.status_code == 200 and "发文登记" in r.text, str(r.status_code))

# ---- 2. 无授权访问被拦 ----
r = yb.get("/issued", follow_redirects=False)
check("无授权访问/issued被拦", r.status_code in (302, 303), str(r.status_code))
r = xx.get("/issued", follow_redirects=False)
check("授权访问/issued正常", r.status_code == 200, str(r.status_code))

# ---- 2b. 发文表单：接收科室穿梭栏 + 标题自动填充脚本 ----
r = xx.get("/issued/new", follow_redirects=False)
html_new = r.text if r.status_code == 200 else ""
check("发文表单渲染正常", r.status_code == 200, str(r.status_code))
check("右栏仍是 receive_depts 提交字段", 'name="receive_depts" id="selUsers"' in html_new)
check("待选栏列出科室", 'id="availUsers"' in html_new and "医保办" in html_new)
check("引入现成穿梭组件", "/static/js/shuttle.js" in html_new)
check("引入发文标题自动填充", "/static/js/issued_autofill.js" in html_new)
check("标题旁有自动填入提示位", 'id="autofillTip"' in html_new)
check("文件上传排在接收科室之前（首屏可见）",
      'id="dropZone"' in html_new and html_new.index('id="dropZone"') < html_new.index('id="availUsers"'))

# ---- 3. 授权科室建发文（含附件）----
r = xx.post("/issued/new", data={
    "title": "关于开展医保基金检查的通知",
    "doc_no": "院发〔2026〕15号",
    "issuer_dept": "信息科",
    "receive_depts": ["医保办", "财务科"],
    "issue_date": "2026-11-30",
    "deadline": "2026-12-15",
    "secrecy": "内部", "urgency": "普通", "importance": "重要",
    "summary": "请各科室于12月15日前上报自查报告。",
}, files={"files": ("检查通知.pdf", io.BytesIO(b"%PDF-1.4 fake pdf content"), "application/pdf")},
    follow_redirects=False)
check("建发文返回303", r.status_code in (302, 303), str(r.status_code))

db = dbmod.SessionLocal()
issued = db.query(IssuedDoc).first()
check("发文已入库", issued is not None)
check("发文科室正确", issued and issued.issuer_dept == "信息科", issued.issuer_dept if issued else "")
check("接收科室两个", issued and len(issued.receive_list) == 2, str(issued.receive_list if issued else ""))
check("附件已落盘", issued and issued.file_count == 1, str(issued.file_count if issued else 0))
if issued and issued.files:
    check("附件文件真实存在", (arch.ARCHIVE_DIR / issued.files[0].stored_path).exists())
iid = issued.id
db.close()

# 列表页标题右侧标出未接收科室数（2026-12-12）
r = xx.get("/issued", follow_redirects=False)
check("发文列表标题右侧显示未接收数",
      r.status_code == 200 and "（2未接收）" in r.text and 'class="iss-title-row"' in r.text,
      str(r.status_code))
check("列表未接收提示带说明title", 'title="还有 2 个接收科室未接收"' in r.text)

# ---- 3b. 顶部「未接收来文」消息条：按接收科室分开算 ----
r = yb.get("/", follow_redirects=False)
check("医保办首页提示1条未接收来文",
      r.status_code == 200 and "有 <b>1</b> 份发文待接收" in r.text
      and "关于开展医保基金检查的通知" in r.text, str(r.status_code))
r = cw.get("/", follow_redirects=False)
check("财务科首页同样提示1条", r.status_code == 200 and "有 <b>1</b> 份发文待接收" in r.text, str(r.status_code))
r = xx.get("/", follow_redirects=False)
check("发文科室自己未被列为接收方时不提示", r.status_code == 200 and "份发文待接收" not in r.text, str(r.status_code))
r = admin.get("/", follow_redirects=False)
check("管理员未绑定科室时看到全局待接收", r.status_code == 200 and "有 <b>1</b> 份发文待接收" in r.text, str(r.status_code))
r = yb.get(f"/docs/new/from-issued?issued_id={iid}", follow_redirects=False)
check("来文列表标出未接收且提交带回执科室",
      r.status_code == 200 and "未接收" in r.text and 'name="receive_dept"' in r.text, str(r.status_code))

# 编辑页：已选科室要作为 data-preset 放在待选栏，由穿梭脚本预置到右栏
r = xx.get(f"/issued/{iid}/edit", follow_redirects=False)
check("编辑发文页正常", r.status_code == 200, str(r.status_code))
check("编辑页已选科室带data-preset", "data-preset" in r.text and "医保办" in r.text)

# ---- 4. 来文登记的可见性 ----
r = yb.get("/docs/new/from-issued", follow_redirects=False)
check("医保办收到来文可见", r.status_code == 200 and "关于开展医保基金检查的通知" in r.text, str(r.status_code))
r = cw.get("/docs/new/from-issued", follow_redirects=False)
check("财务科收到来文可见", r.status_code == 200 and "关于开展医保基金检查的通知" in r.text, str(r.status_code))

# 新增一个未授权且非接收科室：审计科
db = dbmod.SessionLocal()
db.add(Department(name="审计科", sort=4, active=True, can_issue=False))
db.add(Staff(name="赵六", dept="审计科", role="handler", active=True))
db.add(User(username="u_sj", display_name="审计科用户", password_hash=hash_password("admin123"), role="user", staff_id=4, active=True))
# 审计科也要能进事件登记（本段测的是「非接收科室看不到来文」，不是模块权限）
db.add_all([
    DeptModule(dept="审计科", module="docs"),
    StaffModule(staff_id=4, module="docs"),
])
db.commit()
db.close()
sj = login("u_sj")
r = sj.get("/docs/new/from-issued", follow_redirects=False)
check("非接收科室看不到来文", r.status_code == 200 and "关于开展医保基金检查的通知" not in r.text, str(r.status_code))

# ---- 5. 一键导入生成事件 + 附件复制 ----
r = yb.post("/docs/new/from-issued", data={
    "issued_id": str(iid),
    "title": "关于开展医保基金检查的通知",
    "doc_no": "院发〔2026〕15号",
    "source_org": "信息科",
    "received_date": "2026-11-30",
    "deadline": "2026-12-15",
    "secrecy": "内部", "urgency": "普通", "importance": "重要",
    "summary": "请各科室于12月15日前上报自查报告。",
}, follow_redirects=False)
check("一键导入返回303", r.status_code in (302, 303), str(r.status_code))

from app.models import IncomingDoc, DocFile
db = dbmod.SessionLocal()
doc = db.query(IncomingDoc).first()
check("事件已生成", doc is not None)
check("事件标题带入", doc and doc.title == "关于开展医保基金检查的通知", doc.title if doc else "")
check("事件摘要带入", doc and "自查报告" in doc.summary, doc.summary if doc else "")
check("事件文号带入", doc and doc.doc_no == "院发〔2026〕15号", doc.doc_no if doc else "")
check("附件已复制到事件", doc and doc.file_count == 1, str(doc.file_count if doc else 0))
if doc and doc.files:
    check("复制的附件真实存在", (arch.ARCHIVE_DIR / doc.files[0].stored_path).exists())
check("导入备注标注来源", doc and "自发文" in doc.remark, doc.remark if doc else "")
issued_after = db.get(IssuedDoc, iid)
check("回执记下医保办", issued_after and "医保办" in issued_after.received_list,
      str(issued_after.received_depts if issued_after else ""))
check("回执不抹掉原接收科室", issued_after and len(issued_after.receive_list) == 2,
      str(issued_after.receive_list if issued_after else ""))
doc_id = doc.id
db.close()

# 导入后：医保办提醒消失，财务科还在；列表里对医保办显示「已接收」
r = yb.get("/", follow_redirects=False)
check("医保办接收后不再提示", r.status_code == 200 and "份发文待接收" not in r.text, str(r.status_code))
r = cw.get("/", follow_redirects=False)
check("财务科未接收仍提示", r.status_code == 200 and "有 <b>1</b> 份发文待接收" in r.text, str(r.status_code))
r = yb.get(f"/docs/new/from-issued?issued_id={iid}", follow_redirects=False)
check("来文列表标出已接收", r.status_code == 200 and "已接收" in r.text, str(r.status_code))
r = xx.get("/issued", follow_redirects=False)
check("医保办接收后列表未接收数减1",
      r.status_code == 200 and "（1未接收）" in r.text and "（2未接收）" not in r.text, str(r.status_code))
r = sj.get("/", follow_redirects=False)
check("非接收科室始终无提示", r.status_code == 200 and "份发文待接收" not in r.text, str(r.status_code))

# ---- 6. 权限拦截：非接收科室不能导入 ----
r = sj.post("/docs/new/from-issued", data={
    "issued_id": str(iid),
    "title": "越权导入测试",
    "received_date": "2026-11-30",
}, follow_redirects=False)
check("非接收科室导入被拦", r.status_code in (302, 303) and "err=" in r.headers.get("location", ""),
      r.headers.get("location", ""))

# ---- 6b. 详情页左右分栏 + 接收状态面板 + 催收（2026-12-09）----
r = xx.get(f"/issued/{iid}", follow_redirects=False)
html_detail = r.text if r.status_code == 200 else ""
check("发文详情页正常", r.status_code == 200, str(r.status_code))
check("详情页左右分栏容器", 'class="issued-detail-grid"' in html_detail)
check("左侧发文信息卡", 'class="card id-info"' in html_detail)
check("右侧接收状态面板", 'class="card id-receipt"' in html_detail)
check("状态面板显示已接收/未接收计数", "1 / 2 已接收" in html_detail)
check("状态面板显示已接收科室", "医保办" in html_detail and "已接收" in html_detail)
check("状态面板显示未接收科室", "财务科" in html_detail and "未接收" in html_detail)
check("未接收科室带催收表单", 'action="/issued/%d/urge"' % iid in html_detail
      and 'value="财务科"' in html_detail)
check("已接收科室不带催收按钮", 'value="医保办"' not in html_detail)
check("催收提示注明只留痕不代为接收", "催收只作提醒留痕" in html_detail)

# 接收科室（财务科有查看权限但非发文方）看不到催收按钮
r = cw.get(f"/issued/{iid}", follow_redirects=False)
check("接收科室看不到催收按钮", r.status_code == 200 and "/urge" not in r.text, str(r.status_code))

# 非发文科室催收被拦
r = cw.post(f"/issued/{iid}/urge", data={"dept": "财务科"}, follow_redirects=False)
check("接收科室无权催收", r.status_code in (302, 303) and "err=" in r.headers.get("location", ""),
      r.headers.get("location", ""))

# 发文科室催收：写日志、不改接收状态
r = xx.post(f"/issued/{iid}/urge", data={"dept": "财务科"}, follow_redirects=False)
check("发文科室催收返回303", r.status_code in (302, 303), str(r.status_code))
check("催收成功提示带次数", "ok=" in r.headers.get("location", ""), r.headers.get("location", ""))
db = dbmod.SessionLocal()
from app.models import OpLog
urge_logs = db.query(OpLog).filter(OpLog.entity == "issued", OpLog.entity_id == iid,
                                   OpLog.action == "urge", OpLog.detail == "财务科").all()
check("催收写入审计日志1条", len(urge_logs) == 1, str(len(urge_logs)))
check("催收日志记下操作人", urge_logs and urge_logs[0].operator == "u_xx",
      urge_logs[0].operator if urge_logs else "")
check("催收不改接收状态", "财务科" not in db.get(IssuedDoc, iid).received_list)
db.close()

# 再催一次：计数 +1，详情页显示「已催 2 次」
r = xx.post(f"/issued/{iid}/urge", data={"dept": "财务科"}, follow_redirects=False)
check("重复催收返回303", r.status_code in (302, 303), str(r.status_code))
r = xx.get(f"/issued/{iid}", follow_redirects=False)
check("详情页显示已催2次", "已催 2 次" in r.text)
check("催收人是信息科用户", "u_xx" in r.text)

# 已接收科室不可催收；不在名单里的科室不可催收
r = xx.post(f"/issued/{iid}/urge", data={"dept": "医保办"}, follow_redirects=False)
check("已接收科室催收被拦", r.status_code in (302, 303) and "err=" in r.headers.get("location", ""),
      r.headers.get("location", ""))
r = xx.post(f"/issued/{iid}/urge", data={"dept": "审计科"}, follow_redirects=False)
check("非名单科室催收被拦", r.status_code in (302, 303) and "err=" in r.headers.get("location", ""),
      r.headers.get("location", ""))

# 后台日志页能读到催收记录（OP_ACTION_LABELS 加了 urges 标签）
r = admin.get("/admin/oplogs", follow_redirects=False)
check("后台日志页正常", r.status_code == 200, str(r.status_code))
check("后台日志显示催收中文标签", r.status_code == 200 and "催收" in r.text)

# ---- 7. 编辑/删除发文：user 是 dict 快照，不能点 .username（2026-12-01 500 修复）----
r = xx.post(f"/issued/{iid}/edit", data={
    "title": "修改后的发文标题",
    "doc_no": "院发〔2026〕15号-改",
    "issuer_dept": "信息科",
    "receive_depts": ["医保办", "财务科"],
    "issue_date": "2026-12-01",
    "deadline": "2026-12-20",
    "secrecy": "内部", "urgency": "普通", "importance": "重要",
    "summary": "修改后的摘要", "remark": "",
}, follow_redirects=False)
check("编辑发文保存不报500", r.status_code in (302, 303), str(r.status_code))
db = dbmod.SessionLocal()
edited = db.get(IssuedDoc, iid)
check("编辑后的标题已写入", edited and edited.title == "修改后的发文标题",
      edited.title if edited else "")
db.close()

r = xx.post(f"/issued/{iid}/delete", follow_redirects=False)
check("删除发文不报500", r.status_code in (302, 303), str(r.status_code))
db = dbmod.SessionLocal()
check("发文已删除", db.get(IssuedDoc, iid) is None)
db.close()

# ---- 汇总 ----
ok_n = sum(1 for ok, _, _ in RESULTS if ok)
total = len(RESULTS)
print(f"\nRESULT: {ok_n}/{total} passed")
if ok_n != total:
    print("FAILED:")
    for ok, name, detail in RESULTS:
        if not ok:
            print(f"  - {name} [{detail}]")
    sys.exit(1)
