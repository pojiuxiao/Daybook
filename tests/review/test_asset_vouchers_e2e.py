# -*- coding: utf-8 -*-
"""资产单据（申领 / 报修 / 报废）可查可打印端到端测试（临时库，不碰正式数据）。

覆盖：
1. 导航「单据」入口 + /assets/vouchers 单据列表（申领单 / 出入库单 / 报修单 / 报废单）
2. 每类单据打印页 /assets/doc/{flow|repair|scrap}/{id}：内容与手签栏齐全
3. 各列表页 / 抽屉上的打印入口
4. 权限：单据查询与打印只给资产仓库科室（管理员兜底），其它科室一律 404 且无入口；匿名跳登录
5. 空数据 / 驳回单据也能正常打印
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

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
import app.services.asset_service as asvc
from app.auth import hash_password

RESULTS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_asset_vouchers_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
cfg.ARCHIVE_DIR = TMP / "archive"
arch.ARCHIVE_DIR = TMP / "archive"
asvc.ARCHIVE_DIR = TMP / "archive"
db = dbmod.SessionLocal()

db.add(models.User(username="admin", display_name="张管理", role="admin", active=True,
                   password_hash=hash_password("pw")))
db.add_all([
    models.Staff(name="张管理", dept="信息科", role="admin", active=True),
    models.Staff(name="王办理", dept="医保办", role="handler", active=True),
    models.Staff(name="赵保管", dept="总务科", role="handler", active=True),
])
db.add_all([
    models.Department(name="信息科", active=True),
    models.Department(name="医保办", active=True),
    models.Department(name="总务科", active=True),
])
db.commit()
staff_ids = {s.name: s.id for s in db.query(models.Staff).all()}
db.add(models.User(username="usr", display_name="王办理", role="user", active=True,
                   password_hash=hash_password("pw"), staff_id=staff_ids["王办理"]))
db.add(models.User(username="store", display_name="赵保管", role="user", active=True,
                   password_hash=hash_password("pw"), staff_id=staff_ids["赵保管"]))
db.add(models.Setting(key="asset_store_dept", value="总务科", label="资产仓库科室"))
for d in ("信息科", "医保办", "总务科"):
    db.add(models.DeptModule(dept=d, module="assets"))
for s in db.query(models.Staff).all():
    db.add(models.StaffModule(staff_id=s.id, module="assets"))
db.add(models.DictItem(kind="asset_category", code="台式计算机", label="台式计算机", sort=1))
db.commit()


def login(u: str):
    c = TestClient(main_mod.app, raise_server_exceptions=False)
    r = c.post("/login", data={"username": u, "password": "pw"}, follow_redirects=False)
    assert r.status_code == 303, (u, r.status_code)
    return c


adm = login("admin")
usr = login("usr")
st = login("store")


def create_asset(name, code, dept, price, in_stock=True):
    data = {"name": name, "code": code, "category": "台式计算机", "dept": dept,
            "location": "1F 机房", "purchase_date": "2026-01-10",
            "purchase_price": price, "supplier": "某某科技",
            "warranty_until": "2027-12-20"}
    if in_stock:
        data["in_stock"] = "1"
    r = adm.post("/assets/new", data=data, follow_redirects=False)
    assert r.status_code in (302, 303), r.status_code
    db.expire_all()
    return db.query(models.Asset).filter(models.Asset.code == code).one()


a1 = create_asset("申领测试台式机", "ZC-2026-0301", "信息科", "4500")
a2 = create_asset("医保办笔记本", "ZC-2026-0302", "医保办", "6800")
a3 = create_asset("待报废旧主机", "ZC-2026-0303", "信息科", "1200")
a4 = create_asset("驳回单测试机", "ZC-2026-0304", "信息科", "1500")

# ---------------------------------------------------------------- 完整业务链
# 1) 申领（领用出库）：提交 → 确认
adm.post("/assets/flows/new", data={
    "kind": "issue", "asset_id": a1.id, "qty": 1, "party": "赵医生",
    "to_dept": "信息科", "location": "2F 诊室", "handler": "张管理",
    "remark": "新入职配发", "move_date": date.today().isoformat(),
}, follow_redirects=False)
issue = (db.query(models.AssetMove).filter(models.AssetMove.kind == "issue")
         .order_by(models.AssetMove.id.desc()).first())
adm.post(f"/assets/flows/{issue.id}/confirm", follow_redirects=False)

# 2) 借用出库（待确认态，打印也要能出）
adm.post("/assets/flows/new", data={
    "kind": "borrow", "asset_id": a3.id, "qty": 1, "party": "李护士",
    "to_dept": "信息科", "location": "3F 病区", "handler": "张管理",
    "expected_return": (date.today() + timedelta(days=7)).isoformat(),
}, follow_redirects=False)
borrow = (db.query(models.AssetMove).filter(models.AssetMove.kind == "borrow")
          .order_by(models.AssetMove.id.desc()).first())

# 3) 被驳回的申领单
adm.post("/assets/flows/new", data={
    "kind": "issue", "asset_id": a4.id, "qty": 1, "party": "孙护士", "handler": "张管理",
}, follow_redirects=False)
rej = (db.query(models.AssetMove).filter(models.AssetMove.kind == "issue")
       .order_by(models.AssetMove.id.desc()).first())
adm.post(f"/assets/flows/{rej.id}/reject", data={"reason": "名额已满"}, follow_redirects=False)

# 4) 报修 → 完成 → 验收
adm.post("/assets/repairs/new", data={
    "asset_id": a1.id, "fault": "屏幕不亮，开机黑屏", "vendor": "某某维修",
    "cost": "120", "report_date": date.today().isoformat(),
}, follow_redirects=False)
rep = (db.query(models.AssetRepair).filter(models.AssetRepair.asset_id == a1.id)
       .order_by(models.AssetRepair.id.desc()).first())
adm.post(f"/assets/repairs/{rep.id}/finish", data={"result": "更换电源板"}, follow_redirects=False)
adm.post(f"/assets/repairs/{rep.id}/accept", data={"location": "2F 诊室"}, follow_redirects=False)
# 医保办资产的报修（用户可见对照）
adm.post("/assets/repairs/new", data={
    "asset_id": a2.id, "fault": "键盘失灵", "vendor": "待定",
    "cost": "0", "report_date": date.today().isoformat(),
}, follow_redirects=False)
rep2 = (db.query(models.AssetRepair).filter(models.AssetRepair.asset_id == a2.id)
        .order_by(models.AssetRepair.id.desc()).first())

# 5) 报废：申请 → 审批 → 处置
adm.post("/assets/scraps/new", data={"asset_id": a3.id, "reason": "主板烧毁无法修复", "applicant": "张管理"},
         follow_redirects=False)
sc = (db.query(models.AssetScrap).filter(models.AssetScrap.asset_id == a3.id)
      .order_by(models.AssetScrap.id.desc()).first())

db.expire_all()
purchase = (db.query(models.AssetMove).join(models.AssetMoveItem, models.AssetMoveItem.move_id == models.AssetMove.id)
            .filter(models.AssetMove.kind == "purchase", models.AssetMoveItem.asset_id == a1.id)
            .order_by(models.AssetMove.id.asc()).first())
check("资产建档自动生成采购入库单", purchase is not None)

# ---------------------------------------------------------------- 1. 单据列表
r = adm.get("/assets/vouchers")
page = r.text
check("单据列表 200", r.status_code == 200, str(r.status_code))
check("单据列表含导航入口", 'href="/assets/vouchers"' in page and "单据" in page)
check("无模板残留", "{{" not in page and "{%" not in page)
check("列表含申领单号", issue.code in page and "申领单" in page)
check("列表含借用单号", borrow.code in page and "申领单" in page)
check("列表含采购入库单号", purchase.code in page and "出入库单" in page)
check("列表含报修单号", f"WX-{rep.report_date.year}-{rep.id:03d}" in page and "报修单" in page)
check("列表含报废单号", f"BF-{sc.apply_date.year}-{sc.id:03d}" in page and "报废单" in page)
check("列表含打印链接(flow)", f'href="/assets/doc/flow/{issue.id}"' in page)
check("列表含打印链接(repair)", f'href="/assets/doc/repair/{rep.id}"' in page)
check("列表含打印链接(scrap)", f'href="/assets/doc/scrap/{sc.id}"' in page)
check("列表含筛选项", all(s in page for s in ('data-filter="issue"', 'data-filter="flow"',
                                                'data-filter="repair"', 'data-filter="scrap"')))
check("列表打印链接新窗口", 'target="_blank"' in page)
check("列表含搜索框", 'id="voucherSearch"' in page)

# ---------------------------------------------------------------- 2. 申领单打印
r = adm.get(f"/assets/doc/flow/{issue.id}")
p = r.text
check("申领单打印 200", r.status_code == 200, str(r.status_code))
check("申领单标题", "资产申领（领用）单" in p)
check("申领单单号/日期", issue.code in p and date.today().strftime("%Y-%m-%d") in p)
check("申领单资产信息", "申领测试台式机" in p and a1.code in p and "信息科" in p)
check("申领单业务信息", all(s in p for s in ("领用出库", "赵医生", "2F 诊室", "新入职配发", "张管理")))
check("申领单状态跃迁", "闲置 → 在用" in p)
check("申领单手签栏齐全", all(s in p for s in (
    "三、签字确认", "申领人（领用人）签字", "领用科室负责人签字", "仓库保管人签字",
    "审批人签字", "资产管理员签字", "日期")))
check("申领单无模板残留", "{{" not in p and "{%" not in p)
check("申领单 A4 纵向", "size: A4 portrait" in p)
check("申领单含打印按钮与返回", "window.print()" in p and 'href="/assets/vouchers"' in p)

# 借用单（待确认态）
r = adm.get(f"/assets/doc/flow/{borrow.id}")
pb = r.text
check("借用单打印 200", r.status_code == 200, str(r.status_code))
check("借用单标题", "资产申领（借用）单" in pb)
check("借用单含预计归还日期", "预计归还日期" in pb and (date.today() + timedelta(days=7)).strftime("%Y-%m-%d") in pb)
check("借用单待确认提示", "尚未确认生效" in pb and "待确认" in pb)

# 采购入库单
r = adm.get(f"/assets/doc/flow/{purchase.id}")
pi = r.text
check("采购入库单打印 200", r.status_code == 200, str(r.status_code))
check("采购入库单标题", "资产采购入库单" in pi)
check("采购入库单手签栏(入库)", "供应商（送货人）签字" in pi and "验收人签字" in pi)

# 驳回单
r = adm.get(f"/assets/doc/flow/{rej.id}")
pr = r.text
check("驳回单打印 200", r.status_code == 200, str(r.status_code))
check("驳回单显示驳回理由", "名额已满" in pr and "已驳回" in pr)
check("驳回单标注未生效", "未生效" in pr)

# ---------------------------------------------------------------- 3. 报修单打印
r = adm.get(f"/assets/doc/repair/{rep.id}")
p = r.text
check("报修单打印 200", r.status_code == 200, str(r.status_code))
check("报修单标题", "资产维修报修单" in p)
check("报修单号", f"WX-{rep.report_date.year}-{rep.id:03d}" in p)
check("报修单业务信息", all(s in p for s in ("屏幕不亮，开机黑屏", "某某维修", "更换电源板", "120.00 元")))
check("报修单关联送修单", "送修出库单" in p and f"CK-{rep.report_date.year}-" in p)
check("报修单手签栏齐全", all(s in p for s in (
    "三、签字确认", "报修人签字", "维修单位（经办人）签字", "验收人签字", "仓库保管人签字", "日期")))
check("报修单无模板残留", "{{" not in p and "{%" not in p)
r2 = adm.get(f"/assets/doc/repair/{rep2.id}")
check("保内报修单显示保内", r2.status_code == 200 and "保内（0 元）" in r2.text)

# ---------------------------------------------------------------- 4. 报废单打印
r = adm.get(f"/assets/doc/scrap/{sc.id}")
p = r.text
check("报废单打印 200", r.status_code == 200, str(r.status_code))
check("报废单标题", "资产报废申请单" in p)
check("报废单号", f"BF-{sc.apply_date.year}-{sc.id:03d}" in p)
check("报废单业务信息", all(s in p for s in ("主板烧毁无法修复", "张管理", "待审批")))
check("报废单手签栏齐全", all(s in p for s in (
    "三、签字确认", "申请人签字", "科室负责人签字", "资产管理员（审批）签字", "处置经办人签字", "日期")))
check("报废单无模板残留", "{{" not in p and "{%" not in p)

# ---------------------------------------------------------------- 5. 列表 / 抽屉入口
fl = adm.get("/assets/flows").text
check("出入库列表有打印入口", f'href="/assets/doc/flow/{issue.id}"' in fl)
rp = adm.get("/assets/repairs").text
check("维修列表有打印入口", f'href="/assets/doc/repair/{rep.id}"' in rp)
sp = adm.get("/assets/scraps").text
check("报废列表有打印入口", f'href="/assets/doc/scrap/{sc.id}"' in sp)
dr = adm.get(f"/assets/repairs/{rep.id}/drawer")
check("报修抽屉有打印单据按钮", f'href="/assets/doc/repair/{rep.id}"' in dr.text and "打印单据" in dr.text)
ds = adm.get(f"/assets/scraps/{sc.id}/drawer")
check("报废抽屉有打印单据按钮", f'href="/assets/doc/scrap/{sc.id}"' in ds.text and "打印单据" in ds.text)
da = adm.get(f"/assets/{a1.id}/drawer")
check("资产抽屉流转行有打印入口", f'href="/assets/doc/flow/{issue.id}"' in da.text)

# ---------------------------------------------------------------- 6. 只给仓库打印
# 普通科室（非仓库）：单据打印与单据查询一律 404，页面上不出现单据入口
for label, url in (
    ("非仓库申领单 404", f"/assets/doc/flow/{issue.id}"),
    ("非仓库本科室报修单 404", f"/assets/doc/repair/{rep2.id}"),
    ("非仓库报废单 404", f"/assets/doc/scrap/{sc.id}"),
    ("非仓库单据列表 404", "/assets/vouchers"),
):
    r = usr.get(url)
    check(label, r.status_code == 404, str(r.status_code))
    check(label + " 不泄露内容", "键盘失灵" not in r.text and "屏幕不亮，开机黑屏" not in r.text)
for view in ("/assets", "/assets/flows", "/assets/repairs", "/assets/scraps"):
    h = usr.get(view).text
    check(f"非仓库 {view} 无单据导航", 'href="/assets/vouchers"' not in h)
    check(f"非仓库 {view} 无单据打印链接", "/assets/doc/" not in h)
for label, url in (
    ("非仓库报修抽屉无打印单据", f"/assets/repairs/{rep2.id}/drawer"),
    ("非仓库报废抽屉无打印单据", f"/assets/scraps/{sc.id}/drawer"),
    ("非仓库资产抽屉无单据打印", f"/assets/{a2.id}/drawer"),
):
    h = usr.get(url).text
    check(label, "/assets/doc/" not in h and "打印单据" not in h)

# 仓库科室（总务科）：可以看到并打印全量单据，各处入口齐全
sv = st.get("/assets/vouchers")
check("仓库单据列表 200", sv.status_code == 200, str(sv.status_code))
check("仓库单据列表含全院单据", issue.code in sv.text and f"WX-{rep.report_date.year}-{rep.id:03d}" in sv.text
      and f"BF-{sc.apply_date.year}-{sc.id:03d}" in sv.text)
check("仓库导航有单据入口", 'href="/assets/vouchers"' in sv.text)
check("仓库可打印申领单", st.get(f"/assets/doc/flow/{issue.id}").status_code == 200)
check("仓库可打印报修单", st.get(f"/assets/doc/repair/{rep.id}").status_code == 200)
check("仓库可打印报废单", st.get(f"/assets/doc/scrap/{sc.id}").status_code == 200)
check("仓库出入库列表有打印入口", f'href="/assets/doc/flow/{issue.id}"' in st.get("/assets/flows").text)
check("仓库维修列表有打印入口", f'href="/assets/doc/repair/{rep.id}"' in st.get("/assets/repairs").text)
check("仓库报废列表有打印入口", f'href="/assets/doc/scrap/{sc.id}"' in st.get("/assets/scraps").text)
check("仓库报修抽屉有打印单据", "打印单据" in st.get(f"/assets/repairs/{rep.id}/drawer").text)
check("仓库报废抽屉有打印单据", "打印单据" in st.get(f"/assets/scraps/{sc.id}/drawer").text)
check("仓库资产抽屉流转行有打印入口", f'href="/assets/doc/flow/{issue.id}"' in st.get(f"/assets/{a1.id}/drawer").text)
check("管理员兜底可打印本科室申领单", adm.get(f"/assets/doc/flow/{borrow.id}").status_code == 200)

check("不存在单据 404", adm.get("/assets/doc/flow/999999").status_code == 404)
check("不存在报修单 404", adm.get("/assets/doc/repair/999999").status_code == 404)
check("不存在报废单 404", adm.get("/assets/doc/scrap/999999").status_code == 404)
check("非法单据类型 404", adm.get("/assets/doc/xxx/1").status_code == 404)

anon = TestClient(main_mod.app, raise_server_exceptions=False)
ra = anon.get(f"/assets/doc/flow/{issue.id}", follow_redirects=False)
check("未登录打印跳登录", ra.status_code in (302, 303), str(ra.status_code))
rv = anon.get("/assets/vouchers", follow_redirects=False)
check("未登录单据列表跳登录", rv.status_code in (302, 303), str(rv.status_code))

# ---------------------------------------------------------------- 汇总
bad = [n for ok, n in RESULTS if not ok]
print(f"\nRESULT {len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
if bad:
    print("FAILED:", " | ".join(bad))
    sys.exit(1)
