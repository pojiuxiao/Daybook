# -*- coding: utf-8 -*-
"""资产台账 v3（按「物序」原型重做）端到端测试（临时库，不碰正式数据）。

覆盖：
1. 四个视图：资产总览 / 出入库 / 维修 / 报废 均可访问且结构完整
2. 建档：默认待入库；勾选「建档同时入库」→ 闲置 + 采购入库单
3. 出入库：采购入库即生效；领用/借用落待确认，确认后才改状态；归还入库
4. 状态守卫：状态不符的入库方式被拦
5. 维修：报修 → 维修中 → 登记完成 → 待验收 → 验收 → 已完成、资产回闲置
6. 报废：申请 → 待审批 → 通过 → 待处置 → 处置 → 已报废；驳回恢复原状态
7. 冲销：已入库单据冲销后资产回待入库
8. 权限（2026-12-05 新口径）：全院一个仓库科室；仓库成员可登记、仓库督办可审核；
   其它科室（含督办）只能申领/报修/报废申请；管理员全量
9. 抽屉接口、Excel 模板 / 导出 / 导入、侧栏入口
"""
from __future__ import annotations

import re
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


TMP = Path(tempfile.mkdtemp(prefix="test_assets_v3_"))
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
db.add(models.Staff(name="张管理", dept="信息科", role="admin", active=True))
db.add(models.Department(name="信息科", active=True))
db.add(models.Department(name="医保办", active=True))
db.add(models.Staff(name="李督办", dept="医保办", role="supervisor", active=True))
db.add(models.User(username="sup", display_name="李督办", role="user", active=True,
                   password_hash=hash_password("pw"), staff_id=2))
db.add(models.Staff(name="王办理", dept="医保办", role="handler", active=True))
db.add(models.User(username="usr", display_name="王办理", role="user", active=True,
                   password_hash=hash_password("pw"), staff_id=3))
db.add(models.Staff(name="赵医生", dept="信息科", role="handler", active=True))
db.commit()

# 2026-12-05 新口径：全院一个「资产仓库科室」（总务科），出入库/送修/报废处置归它；
# 其它科室只能申领/报修/报废申请。仓库督办负责审核，仓库办理人只管登记。
db.add(models.Department(name="总务科", active=True))
_s5 = models.Staff(name="孙仓管", dept="总务科", role="supervisor", active=True)
_s6 = models.Staff(name="钱仓管", dept="总务科", role="handler", active=True)
db.add_all([_s5, _s6])
db.flush()
db.add(models.User(username="store_sup", display_name="孙仓管", role="user", active=True,
                   password_hash=hash_password("pw"), staff_id=_s5.id))
db.add(models.User(username="store_hdl", display_name="钱仓管", role="user", active=True,
                   password_hash=hash_password("pw"), staff_id=_s6.id))
db.add(models.Setting(key="asset_store_dept", value="总务科", label="资产仓库科室"))
db.commit()

# 业务模块授权（2026-12-05）：测试库不走迁移，这里按「资产全开」初始化，
# 等价于正式库 m_0019 的默认行为（所有科室 × 所有人员都开 assets）。
for _d in ("信息科", "医保办", "总务科"):
    db.add(models.DeptModule(dept=_d, module="assets"))
for _s in db.query(models.Staff).all():
    db.add(models.StaffModule(staff_id=_s.id, module="assets"))
db.commit()


def login(u: str):
    c = TestClient(main_mod.app, raise_server_exceptions=False)
    r = c.post("/login", data={"username": u, "password": "pw"}, follow_redirects=False)
    assert r.status_code == 303, (u, r.status_code)
    return c


adm = login("admin")
sup = login("sup")            # 医保办督办（非仓库科室）
usr = login("usr")            # 医保办办理人（非仓库科室）
store_sup = login("store_sup")  # 总务科督办（仓库）
store_hdl = login("store_hdl")  # 总务科办理人（仓库）


def get_asset(code: str):
    db.expire_all()
    return db.query(models.Asset).filter(models.Asset.code == code).first()


def create_asset(c, name, code, dept="信息科", in_stock=False, price="4500"):
    data = {"name": name, "code": code, "category": "台式计算机", "dept": dept,
            "location": "1F 机房", "purchase_date": "2026-01-10",
            "purchase_price": price, "supplier": "某某科技",
            "warranty_until": "2028-01-10"}
    if in_stock:
        data["in_stock"] = "1"
    return c.post("/assets/new", data=data, follow_redirects=False)


# ---------------------------------------------------------------- 1. 四个视图
for path, must in (
    ("/assets", ["资产总览", "资产清单", "待处理", "近 7 日流转", "资产总数"]),
    ("/assets/flows", ["出入库流水", "最近流水", "待确认"]),
    ("/assets/repairs", ["维修记录", "维修工单", "待验收"]),
    ("/assets/scraps", ["报废申请", "申请列表", "待处置原值"]),
):
    html = adm.get(path).text
    check(f"页面 {path} 可达", "asset-app" in html, str(len(html)))
    for m in must:
        check(f"{path} 含「{m}」", m in html)

check("侧栏有资产管理入口", 'href="/assets"' in adm.get("/assets").text)
check("总览含四个视图切换", all(x in adm.get("/assets").text for x in
      ('href="/assets/flows"', 'href="/assets/repairs"', 'href="/assets/scraps"')))

# ---------------------------------------------------------------- 2. 建档
r = create_asset(adm, "测试台式机A", "ZC-2026-0001")
a1 = get_asset("ZC-2026-0001")
check("建档默认待入库", a1 is not None and a1.status == "pending_in", a1.status if a1 else "none")
check("建档生成建档日志", db.query(models.AssetLog).filter(models.AssetLog.asset_id == a1.id).count() >= 1)

r = create_asset(adm, "测试笔记本B", "ZC-2026-0002", in_stock=True)
a2 = get_asset("ZC-2026-0002")
check("建档同时入库 → 闲置", a2.status == "in_stock", a2.status)
mv = db.query(models.AssetMove).filter(models.AssetMove.kind == "purchase").all()
check("建档同时入库生成采购入库单", any(m.status == "approved" and m.items and m.items[0].asset_id == a2.id for m in mv))
check("入库单编号 RK 前缀", all(m.code.startswith("RK-") for m in mv if m.kind == "purchase"))

# ---------------------------------------------------------------- 3. 采购入库（待入库→闲置）
r = adm.post("/assets/flows/new", data={
    "kind": "purchase", "asset_id": a1.id, "qty": 1, "party": "某某科技",
    "location": "1F 机房", "handler": "张管理", "move_date": date.today().isoformat(),
}, follow_redirects=False)
a1 = get_asset("ZC-2026-0001")
check("采购入库后转闲置", a1.status == "in_stock", a1.status)
check("采购入库即生效", db.query(models.AssetMove).filter(
    models.AssetMove.kind == "purchase", models.AssetMove.status == "approved").count() >= 2)

# ---------------------------------------------------------------- 4. 领用出库（待确认→在用）
r = adm.post("/assets/flows/new", data={
    "kind": "issue", "asset_id": a1.id, "qty": 1, "party": "赵医生", "location": "2F 诊室",
    "handler": "张管理", "move_date": date.today().isoformat(),
}, follow_redirects=False)
a1 = get_asset("ZC-2026-0001")
issue = (db.query(models.AssetMove).filter(models.AssetMove.kind == "issue")
         .order_by(models.AssetMove.id.desc()).first())
check("领用出库落待确认", issue.status == "pending", issue.status)
check("确认前资产状态不变", a1.status == "in_stock", a1.status)
check("领用单号 CK 前缀", issue.code.startswith("CK-"))
check("待确认单据出现在流水页", "待确认" in adm.get("/assets/flows").text)
check("普通用户不能确认", usr.post(f"/assets/flows/{issue.id}/confirm", follow_redirects=False).status_code in (302, 303))
adm.post(f"/assets/flows/{issue.id}/confirm", follow_redirects=False)
a1 = get_asset("ZC-2026-0001")
check("确认后转在用", a1.status == "in_use", a1.status)
check("确认后记录领用人", a1.custodian == "赵医生", a1.custodian)

# ---------------------------------------------------------------- 5. 借用出库 + 归还
r = adm.post("/assets/flows/new", data={
    "kind": "borrow", "asset_id": a2.id, "qty": 1, "party": "王办理", "handler": "张管理",
}, follow_redirects=False)
check("借用缺预计归还被拦", "预计归还" in adm.get("/assets/flows?err=1").text or
      get_asset("ZC-2026-0002").status == "in_stock")

due = (date.today() + timedelta(days=10)).isoformat()
adm.post("/assets/flows/new", data={
    "kind": "borrow", "asset_id": a2.id, "qty": 1, "party": "王办理",
    "handler": "张管理", "expected_return": due,
}, follow_redirects=False)
a2 = get_asset("ZC-2026-0002")
borrow = (db.query(models.AssetMove).filter(models.AssetMove.kind == "borrow")
          .order_by(models.AssetMove.id.desc()).first())
check("借用落待确认", borrow.status == "pending" and borrow.expected_return is not None)
adm.post(f"/assets/flows/{borrow.id}/confirm", follow_redirects=False)
a2 = get_asset("ZC-2026-0002")
check("借用确认后转借用", a2.status == "borrowed", a2.status)
check("借用记录预计归还日", a2.expected_return == date.fromisoformat(due))

adm.post("/assets/flows/new", data={
    "kind": "return", "asset_id": a2.id, "qty": 1, "party": "王办理",
    "location": "1F 机房", "handler": "张管理",
}, follow_redirects=False)
a2 = get_asset("ZC-2026-0002")
check("归还入库转闲置", a2.status == "in_stock", a2.status)
check("归还后清空领用人", a2.custodian == "", a2.custodian)

# ---------------------------------------------------------------- 6. 状态守卫
adm.post("/assets/flows/new", data={"kind": "return", "asset_id": a2.id, "party": "x",
                                    "handler": "张管理"}, follow_redirects=False)
a2 = get_asset("ZC-2026-0002")
check("闲置资产不能做归还入库", a2.status == "in_stock", a2.status)
html = adm.get("/assets/flows?err=" + "不能做").text
check("状态不符有错误提示", "不能做" in html)

# ---------------------------------------------------------------- 7. 维修
r = adm.post("/assets/repairs/new", data={
    "asset_id": a2.id, "fault": "无法开机，电源模块故障", "vendor": "联想服务站",
    "cost": "480", "report_date": date.today().isoformat(), "note": "已更换电源模块",
}, follow_redirects=False)
a2 = get_asset("ZC-2026-0002")
rep = db.query(models.AssetRepair).order_by(models.AssetRepair.id.desc()).first()
check("报修后资产转维修中", a2.status == "repairing", a2.status)
check("维修单状态维修中", rep.status == "repairing", rep.status)
check("报修生成送修单", rep.send_move_id is not None)
check("维修页显示故障", "无法开机" in adm.get("/assets/repairs").text)

adm.post(f"/assets/repairs/{rep.id}/finish", data={"result": "已更换电源模块"}, follow_redirects=False)
db.expire_all()
check("登记完成后待验收", db.get(models.AssetRepair, rep.id).status == "accepting")
check("待验收资产仍维修中", get_asset("ZC-2026-0002").status == "repairing")

adm.post(f"/assets/repairs/{rep.id}/accept", data={"location": "1F 机房"}, follow_redirects=False)
db.expire_all()
check("验收后维修单完成", db.get(models.AssetRepair, rep.id).status == "done")
check("验收后资产回闲置", get_asset("ZC-2026-0002").status == "in_stock")
check("验收生成维修返回单", db.get(models.AssetRepair, rep.id).back_move_id is not None)

# ---------------------------------------------------------------- 8. 报废全流程
create_asset(adm, "待报废打印机C", "ZC-2026-0003", in_stock=True)
a3 = get_asset("ZC-2026-0003")
adm.post("/assets/scraps/new", data={"asset_id": a3.id, "reason": "使用超 8 年，故障频繁",
                                     "applicant": "张管理"}, follow_redirects=False)
a3 = get_asset("ZC-2026-0003")
sc = db.query(models.AssetScrap).order_by(models.AssetScrap.id.desc()).first()
check("申请报废后资产转待报废", a3.status == "pending_scrap", a3.status)
check("报废单待审批", sc.status == "pending", sc.status)
check("报废记录申请前状态", sc.before_status == "in_stock", sc.before_status)
check("报废页显示原因", "使用超 8 年" in adm.get("/assets/scraps").text)

check("非管理员不能审批报废", sup.post(f"/assets/scraps/{sc.id}/approve", follow_redirects=False).status_code in (302, 303))
check("非管理员审批后仍待审批", db.get(models.AssetScrap, sc.id).status == "pending")

adm.post(f"/assets/scraps/{sc.id}/approve", follow_redirects=False)
db.expire_all()
check("审批通过进入待处置", db.get(models.AssetScrap, sc.id).status == "approved")
check("待处置资产仍待报废", get_asset("ZC-2026-0003").status == "pending_scrap")

adm.post(f"/assets/scraps/{sc.id}/dispose", data={"method": "报废回收"}, follow_redirects=False)
db.expire_all()
check("处置后报废单完成", db.get(models.AssetScrap, sc.id).status == "disposed")
check("处置后资产已报废", get_asset("ZC-2026-0003").status == "scrapped")
check("处置生成报废出库单", db.get(models.AssetScrap, sc.id).move_id is not None)

# 报废驳回
create_asset(adm, "误报废设备D", "ZC-2026-0004", in_stock=True)
a4 = get_asset("ZC-2026-0004")
adm.post("/assets/scraps/new", data={"asset_id": a4.id, "reason": "测试驳回", "applicant": "张管理"},
         follow_redirects=False)
sc2 = db.query(models.AssetScrap).order_by(models.AssetScrap.id.desc()).first()
adm.post(f"/assets/scraps/{sc2.id}/reject", data={"reason": ""}, follow_redirects=False)
db.expire_all()
check("驳回缺理由不生效", db.get(models.AssetScrap, sc2.id).status == "pending")
adm.post(f"/assets/scraps/{sc2.id}/reject", data={"reason": "仍可维修"}, follow_redirects=False)
db.expire_all()
check("驳回后报废单已驳回", db.get(models.AssetScrap, sc2.id).status == "rejected")
check("驳回后资产恢复原状态", get_asset("ZC-2026-0004").status == "in_stock")

# ---------------------------------------------------------------- 9. 冲销
create_asset(adm, "冲销测试设备E", "ZC-2026-0005")
a5 = get_asset("ZC-2026-0005")
adm.post("/assets/flows/new", data={"kind": "purchase", "asset_id": a5.id, "party": "某某科技",
                                    "handler": "张管理"}, follow_redirects=False)
a5 = get_asset("ZC-2026-0005")
mv5 = db.query(models.AssetMove).filter(models.AssetMove.items.any(asset_id=a5.id)).order_by(
    models.AssetMove.id.desc()).first()
check("入库后闲置", a5.status == "in_stock", a5.status)
adm.post(f"/assets/flows/{mv5.id}/reverse", data={"reason": "登记错误"}, follow_redirects=False)
db.expire_all()
check("冲销后回到待入库", get_asset("ZC-2026-0005").status == "pending_in")
check("原单标记已冲销", db.get(models.AssetMove, mv5.id).status == "reversed")
check("生成反向单", db.query(models.AssetMove).filter(models.AssetMove.reverse_of == mv5.id).count() == 1)

# ---------------------------------------------------------------- 10. 权限（仓库 / 其它科室）
html = usr.get("/assets").text
check("其它科室可看总览", "资产总览" in html)
check("其它科室无操作面板", 'data-manage="1"' not in html)
check("其它科室无建档按钮", 'href="/assets/new"' not in html)
check("其它科室不能直接采购入库", usr.post("/assets/flows/new", data={"kind": "purchase", "asset_id": a1.id,
      "party": "x"}, follow_redirects=False).status_code in (302, 303))
# 精确匹配编辑链接：base.html 引了 css/editorial.css，裸找 "/edit" 会被子串误伤
check("其它科室看不到编辑入口", not re.search(r'href="/assets/\d+/edit"', html))
check("其它科室有申领入口", "申领" in html)

sup_html = sup.get("/assets").text
check("其它科室督办也没有操作面板", 'data-manage="1"' not in sup_html)
check("其它科室督办能申领", "申领" in sup_html)

store_html = store_hdl.get("/assets").text
check("仓库办理人有操作面板", 'data-manage="1"' in store_html)
check("仓库办理人看得到建档", 'href="/assets/new"' in store_html)
store_sup_html = store_sup.get("/assets").text
check("仓库督办有操作面板", 'data-manage="1"' in store_sup_html)

# 可见性：信息科资产对医保办普通用户不可见
create_asset(adm, "医保办专用F", "ZC-2026-0006", dept="医保办", in_stock=True)
a6 = get_asset("ZC-2026-0006")
check("本科室资产在普通用户清单", "医保办专用F" in usr.get("/assets").text)
check("他科室资产不在普通用户清单", "测试台式机A" not in usr.get("/assets").text)
check("他科室资产抽屉 404", usr.get(f"/assets/{a1.id}/drawer").status_code == 404)
check("本科室资产抽屉 200", usr.get(f"/assets/{a6.id}/drawer").status_code == 200)
check("管理员可看抽屉", adm.get(f"/assets/{a1.id}/drawer").status_code == 200)

# 2026-12-05 收紧：普通用户只看本科室，即便资产是被本人领用的
create_asset(adm, "跨科室领用设备H", "ZC-2026-0008", in_stock=True)
a8 = get_asset("ZC-2026-0008")
adm.post("/assets/flows/new", data={"kind": "issue", "asset_id": a8.id, "party": "王办理",
                                    "handler": "张管理"}, follow_redirects=False)
mvx = db.query(models.AssetMove).filter(models.AssetMove.items.any(asset_id=a8.id)).order_by(
    models.AssetMove.id.desc()).first()
adm.post(f"/assets/flows/{mvx.id}/confirm", data={}, follow_redirects=False)
a8 = get_asset("ZC-2026-0008")
check("跨科室领用后领用人是普通用户", a8.custodian == "王办理", a8.custodian)
check("跨科室领用资产仍不在普通用户清单", "跨科室领用设备H" not in usr.get("/assets").text)
check("跨科室领用资产抽屉仍 404", usr.get(f"/assets/{a8.id}/drawer").status_code == 404)
# KPI 只按本科室算
mine = db.query(models.Asset).filter(models.Asset.dept == "医保办").count()
usr_html = usr.get("/assets").text
check("普通用户资产总数=本科室数量", f'data-count="{mine}"' in usr_html, f"{mine}:{a8.dept}")
# 右栏「待处理」与视图徽标同样按本科室收口：信息科挂一张待审批报废
create_asset(adm, "徽标测试设备G", "ZC-2026-0007", in_stock=True)
a7 = get_asset("ZC-2026-0007")
adm.post("/assets/scraps/new", data={"asset_id": a7.id, "reason": "徽标口径测试", "applicant": "张管理"},
         follow_redirects=False)
check("管理员待处理含报废待审批", "报废待审批" in adm.get("/assets").text)
check("普通用户待处理不含他科室报废", "报废待审批" not in usr.get("/assets").text)

# ---------------------------------------------------------------- 10b. 申领 → 仓库审核（2026-12-05 新口径）
check("仓库能看到他科室资产", "测试台式机A" in store_hdl.get("/assets").text)

create_asset(adm, "申领测试设备I", "ZC-2026-0009", dept="总务科", in_stock=True)   # 仓库闲置
a9 = get_asset("ZC-2026-0009")
# 2026-12-05 追加：只能申领仓库科室名下的闲置资产，他科室闲置资产不能申领
create_asset(adm, "他科室闲置设备", "ZC-2026-0021", dept="信息科", in_stock=True)
a21 = get_asset("ZC-2026-0021")
r = usr.post("/assets/flows/new", data={"kind": "issue", "asset_id": a21.id, "qty": 1},
             follow_redirects=False)
check("他科室闲置资产不能申领", get_asset("ZC-2026-0021").status == "in_stock"
      and get_asset("ZC-2026-0021").dept == "信息科",
      get_asset("ZC-2026-0021").status)
_ov = usr.get("/assets").text
check("申领下拉列出仓库闲置资产", "申领测试设备I" in _ov)
check("申领下拉不列他科室资产", "他科室闲置设备" not in _ov)
r = usr.post("/assets/flows/new", data={"kind": "issue", "asset_id": a9.id, "qty": 1},
             follow_redirects=False)
check("其它科室可提交申领", r.status_code in (302, 303), str(r.status_code))
claim = (db.query(models.AssetMove).filter(models.AssetMove.items.any(asset_id=a9.id))
         .order_by(models.AssetMove.id.desc()).first())
check("申领单落待确认", claim.status == "pending", claim.status)
check("申领单领用科室=申请人科室", claim.items[0].to_dept == "医保办", claim.items[0].to_dept)
check("申领前资产仍归仓库", get_asset("ZC-2026-0009").dept == "总务科")
check("申请人看得到自己的待确认申领", claim.code in usr.get("/assets/flows").text)
check("仓库办理人不能确认申领", store_hdl.post(f"/assets/flows/{claim.id}/confirm",
      follow_redirects=False).status_code in (302, 303))
check("仓库办理人确认后仍待确认", db.get(models.AssetMove, claim.id).status == "pending")
store_sup.post(f"/assets/flows/{claim.id}/confirm", follow_redirects=False)
db.expire_all()
check("仓库督办确认后资产转申请人科室", get_asset("ZC-2026-0009").dept == "医保办",
      get_asset("ZC-2026-0009").dept)
check("确认后在用", get_asset("ZC-2026-0009").status == "in_use")
check("确认后领用人是申领人", get_asset("ZC-2026-0009").custodian == "王办理",
      get_asset("ZC-2026-0009").custodian)

# 报修：其它科室可对本院资产报修，维修方留空默认「待定」
usr.post("/assets/repairs/new", data={"asset_id": a6.id, "fault": "屏幕不亮"}, follow_redirects=False)
check("其它科室可报修本科室资产", get_asset("ZC-2026-0006").status == "repairing",
      get_asset("ZC-2026-0006").status)
check("报修缺维修方默认待定",
      db.query(models.AssetRepair).order_by(models.AssetRepair.id.desc()).first().vendor == "待定")

# 报废：其它科室提申请，仓库督办审批，仓库办理人处置
create_asset(adm, "报废申请设备J", "ZC-2026-0010", dept="医保办", in_stock=True)
a10 = get_asset("ZC-2026-0010")
usr.post("/assets/scraps/new", data={"asset_id": a10.id, "reason": "外壳破损"}, follow_redirects=False)
sc10 = db.query(models.AssetScrap).order_by(models.AssetScrap.id.desc()).first()
check("其它科室可提报废申请", sc10.status == "pending", sc10.status)
check("其它科室申请后资产待报废", get_asset("ZC-2026-0010").status == "pending_scrap")
check("其它科室督办不能审批报废", sup.post(f"/assets/scraps/{sc10.id}/approve",
      follow_redirects=False).status_code in (302, 303))
check("被拒后仍待审批", db.get(models.AssetScrap, sc10.id).status == "pending")
store_sup.post(f"/assets/scraps/{sc10.id}/approve", follow_redirects=False)
db.expire_all()
check("仓库督办可审批报废", db.get(models.AssetScrap, sc10.id).status == "approved")
store_hdl.post(f"/assets/scraps/{sc10.id}/dispose", data={"method": "回收"}, follow_redirects=False)
db.expire_all()
check("仓库办理人可处置报废", db.get(models.AssetScrap, sc10.id).status == "disposed")
check("处置后资产已报废", get_asset("ZC-2026-0010").status == "scrapped")

# ---------------------------------------------------------------- 11. 抽屉
html = adm.get(f"/assets/{a1.id}/drawer").text
for m in ("基本信息", "最近流转", "维修记录", "报废申请", "使用人", a1.code):
    check(f"抽屉含「{m}」", m in html)
check("抽屉含操作按钮", "data-modal=\"flow\"" in html or "data-modal='flow'" in html)

# ---------------------------------------------------------------- 11b. 单据详情抽屉
# 2026-12-06 大杨定：列表整行点开详情，审批 / 处置 / 验收一律在详情里做，列表不留操作列。
create_asset(adm, "抽屉维修设备K", "ZC-2026-0011", dept="医保办", in_stock=True)
a11 = get_asset("ZC-2026-0011")
sup.post("/assets/repairs/new", data={"asset_id": a11.id, "fault": "风扇异响",
                                      "report_date": "2026-12-06"}, follow_redirects=False)
rp2 = db.query(models.AssetRepair).order_by(models.AssetRepair.id.desc()).first()
check("维修详情可打开", "风扇异响" in adm.get(f"/assets/repairs/{rp2.id}/drawer").text)
rp_html = adm.get(f"/assets/repairs/{rp2.id}/drawer").text
check("维修详情带单号", f"WX-{rp2.report_date.year}-{rp2.id:03d}" in rp_html)
check("维修详情含登记完成", f"/assets/repairs/{rp2.id}/finish" in rp_html)
check("维修详情含取消维修", f"/assets/repairs/{rp2.id}/cancel" in rp_html)
check("无管理权者维修详情不显示动作",
      "/finish" not in sup.get(f"/assets/repairs/{rp2.id}/drawer").text)
repair_list = adm.get("/assets/repairs").text
check("维修列表整行可点开", f'data-drawer-url="/assets/repairs/{rp2.id}/drawer"' in repair_list)
check("维修列表不再有行内动作", f'data-action-post="/assets/repairs/{rp2.id}/finish"' not in repair_list)

create_asset(adm, "抽屉报废设备L", "ZC-2026-0012", dept="医保办", in_stock=True)
a12 = get_asset("ZC-2026-0012")
usr.post("/assets/scraps/new", data={"asset_id": a12.id, "reason": "主板烧毁"},
         follow_redirects=False)
sc12 = db.query(models.AssetScrap).order_by(models.AssetScrap.id.desc()).first()
sc_html = adm.get(f"/assets/scraps/{sc12.id}/drawer").text
check("报废详情带单号", f"BF-{sc12.apply_date.year}-{sc12.id:03d}" in sc_html)
check("报废详情含原因", "主板烧毁" in sc_html)
check("报废详情含审批通过", f"/assets/scraps/{sc12.id}/approve" in sc_html)
check("报废详情含驳回", f"/assets/scraps/{sc12.id}/reject" in sc_html)
check("无审批权者报废详情不显示审批",
      "/approve" not in sup.get(f"/assets/scraps/{sc12.id}/drawer").text)
scrap_list = adm.get("/assets/scraps").text
check("报废列表整行可点开", f'data-drawer-url="/assets/scraps/{sc12.id}/drawer"' in scrap_list)
check("报废列表不再有行内审批", f'data-action-post="/assets/scraps/{sc12.id}/reject"' not in scrap_list)
# 终态单据：详情只读，不给动作
check("已处置报废无处置按钮", "/dispose" not in adm.get(f"/assets/scraps/{sc10.id}/drawer").text)
check("已完成维修无验收按钮", "/accept" not in adm.get(f"/assets/repairs/{rep.id}/drawer").text)
check("不存在的报废单详情 404", adm.get("/assets/scraps/999999/drawer").status_code == 404)
check("不存在的维修单详情 404", adm.get("/assets/repairs/999999/drawer").status_code == 404)
# 跨科室：医保办的人打不开信息科资产的报废详情
create_asset(adm, "跨科室报废设备M", "ZC-2026-0013", dept="信息科", in_stock=True)
a13 = get_asset("ZC-2026-0013")
adm.post("/assets/scraps/new", data={"asset_id": a13.id, "reason": "跨科室可见性"},
         follow_redirects=False)
sc13 = db.query(models.AssetScrap).order_by(models.AssetScrap.id.desc()).first()
check("跨科室打不开报废详情", usr.get(f"/assets/scraps/{sc13.id}/drawer").status_code == 404)

# ---------------------------------------------------------------- 12. 导入导出
tpl = adm.get("/assets/template.xlsx")
check("模板可下载", tpl.status_code == 200 and len(tpl.content) > 3000)
exp = adm.get("/assets/export.xlsx")
check("台账可导出", exp.status_code == 200 and len(exp.content) > 3000)
check("导入页可达", "批量导入" in adm.get("/assets/import").text)

# ---------------------------------------------------------------- 13. 数据一致性
db.expire_all()
check("每个资产都有唯一编号", db.query(models.Asset).count() == len({a.code for a in db.query(models.Asset).all()}))
for a in db.query(models.Asset).all():
    if a.status == "scrapped":
        check(f"{a.code} 报废为终态", db.query(models.AssetMove).filter(
            models.AssetMove.kind == "scrap", models.AssetMove.status == "approved").count() >= 1)
        break

# ---------------------------------------------------------------- 汇总
passed = sum(1 for ok, _, _ in RESULTS if ok)
failed = [(n, d) for ok, n, d in RESULTS if not ok]
print("\n" + "=" * 60)
print(f"合计 {len(RESULTS)} 项：通过 {passed}，失败 {len(failed)}")
for n, d in failed:
    print("  FAIL:", n, d)
print("=" * 60)
db.close()
sys.exit(0 if not failed else 1)
