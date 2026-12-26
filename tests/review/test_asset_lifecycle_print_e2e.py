# -*- coding: utf-8 -*-
"""单台资产「全流程档案」打印端到端测试（临时库，不碰正式数据）。

覆盖：
1. 抽屉右上角打印入口（指向 /assets/{id}/print，新窗口打开）
2. 打印页六段齐全：基本信息 / 流转记录 / 维修记录 / 报废申请 / 轨迹明细 / 附件清单
3. 一条完整生命周期（建档入库 → 领用 → 报修 → 修好验收 → 报废申请 → 审批 → 处置）
   的数据都真实落到打印页上（单号、状态变化、费用合计、备注、驳回/作废说明）
4. 可见性：只能打印看得到的资产，别科室打印 404；未登录跳登录
5. 空数据资产也能打印（不报错、给「暂无」提示）
"""
from __future__ import annotations

import sys
import tempfile
from datetime import date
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


TMP = Path(tempfile.mkdtemp(prefix="test_asset_lifecycle_"))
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
    models.Staff(name="钱仓管", dept="总务科", role="handler", active=True),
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


def create_asset(name, code, dept, price, in_stock=True):
    data = {"name": name, "code": code, "category": "台式计算机", "dept": dept,
            "location": "1F 机房", "purchase_date": "2026-01-10",
            "purchase_price": price, "supplier": "某某科技",
            "warranty_until": "2026-12-20"}
    if in_stock:
        data["in_stock"] = "1"
    r = adm.post("/assets/new", data=data, follow_redirects=False)
    assert r.status_code in (302, 303), r.status_code
    db.expire_all()
    return db.query(models.Asset).filter(models.Asset.code == code).one()


a1 = create_asset("全流程台式机", "ZC-2026-0201", "信息科", "4500")     # 完整生命周期
a2 = create_asset("医保办笔记本", "ZC-2026-0202", "医保办", "6800")     # 可见性对照
a3 = create_asset("待报废旧主机", "ZC-2026-0203", "信息科", "1200")     # 报废全流程

# ---------------------------------------------------------------- 1. 抽屉入口
dr = adm.get(f"/assets/{a1.id}/drawer")
check("抽屉 200", dr.status_code == 200, str(dr.status_code))
check("抽屉有打印按钮", f'href="/assets/{a1.id}/print"' in dr.text)
check("打印按钮新窗口打开", 'target="_blank"' in dr.text)
check("打印按钮带文字「打印」", "<span>打印</span>" in dr.text)
check("抽屉头部工具区存在", 'class="drawer-head-tools"' in dr.text)
check("打印按钮在关闭按钮之前", dr.text.find("icon-print") < dr.text.find("icon-close") > 0)

# ---------------------------------------------------------------- 2. 完整生命周期
# 领用 → 确认 → 报修 → 修好 → 验收
adm.post("/assets/flows/new", data={
    "kind": "issue", "asset_id": a1.id, "qty": 1, "party": "赵医生",
    "location": "2F 诊室", "handler": "张管理", "move_date": date.today().isoformat(),
}, follow_redirects=False)
issue = (db.query(models.AssetMove).filter(models.AssetMove.kind == "issue")
         .order_by(models.AssetMove.id.desc()).first())
adm.post(f"/assets/flows/{issue.id}/confirm", follow_redirects=False)
adm.post("/assets/repairs/new", data={
    "asset_id": a1.id, "fault": "屏幕不亮，开机黑屏", "vendor": "某某维修",
    "cost": "120", "report_date": date.today().isoformat(),
}, follow_redirects=False)
rep = (db.query(models.AssetRepair).filter(models.AssetRepair.asset_id == a1.id)
       .order_by(models.AssetRepair.id.desc()).first())
adm.post(f"/assets/repairs/{rep.id}/finish", data={"result": "更换电源板"}, follow_redirects=False)
adm.post(f"/assets/repairs/{rep.id}/accept", data={"location": "2F 诊室"}, follow_redirects=False)
# 一笔被驳回的申领：历史账也要留在档案里
adm.post("/assets/flows/new", data={
    "kind": "issue", "asset_id": a1.id, "qty": 1, "party": "李护士", "handler": "张管理",
}, follow_redirects=False)
rej = (db.query(models.AssetMove).filter(models.AssetMove.kind == "issue")
       .order_by(models.AssetMove.id.desc()).first())
adm.post(f"/assets/flows/{rej.id}/reject", data={"reason": "科室名额已满"}, follow_redirects=False)
# 附件
up = adm.post(f"/assets/{a1.id}/files", data={"category": "invoice"},
              files=[("files", ("采购发票.pdf", b"%PDF-1.4 lifecycle test", "application/pdf"))])
check("上传附件成功", up.status_code in (200, 302, 303), str(up.status_code))

# 报废全流程（a3）
adm.post("/assets/scraps/new", data={"asset_id": a3.id, "reason": "主板烧毁无法修复", "applicant": "张管理"},
         follow_redirects=False)
sc = (db.query(models.AssetScrap).filter(models.AssetScrap.asset_id == a3.id)
      .order_by(models.AssetScrap.id.desc()).first())
adm.post(f"/assets/scraps/{sc.id}/approve", follow_redirects=False)
adm.post(f"/assets/scraps/{sc.id}/dispose", data={"method": "交有资质回收公司拆解"}, follow_redirects=False)
db.expire_all()
a1 = db.query(models.Asset).filter(models.Asset.id == a1.id).one()
a3 = db.query(models.Asset).filter(models.Asset.id == a3.id).one()
check("a1 验收后回闲置", a1.status == "in_stock", a1.status)
check("a3 已报废", a3.status == "scrapped", a3.status)

# ---------------------------------------------------------------- 3. 打印页内容
r = adm.get(f"/assets/{a1.id}/print")
page = r.text
check("打印页 200", r.status_code == 200, str(r.status_code))
check("标题为资产全流程档案", "资产全流程档案" in page and f"{a1.code}" in page and "全流程台式机" in page)
check("无模板残留", "{{" not in page and "{%" not in page)
check("六段齐全", all(s in page for s in (
    "一、基本信息", "二、流转记录", "三、维修记录", "四、报废申请", "五、轨迹明细", "六、附件清单")))
check("基本信息含品牌/序列号/原值", all(s in page for s in ("品牌 / 型号", "序列号", "4500.00 元", "保修到期")))
check("含打印人", "张管理" in page)
check("含签字栏", "制表人" in page and "资产保管人" in page)
check("含逐页打印页脚", 'class="rpt-sign-print"' in page and "position: fixed" in page)
check("A4 纵向", "size: A4 portrait" in page)

# 流转记录：采购入库(建档带) + 领用已确认 + 送修 + 维修返回 + 被驳回申领
check("流转含采购入库", "采购入库" in page)
check("流转含领用出库单号", issue.code in page and "领用出库" in page)
check("流转含领用人", "赵医生" in page)
check("流转含状态跃迁", "闲置 → 在用" in page)
check("流转含驳回单与驳回理由", rej.code in page and "科室名额已满" in page)
check("流转含经办/审批", "张管理" in page)
check("流转汇总条数正确", f"{len(db.query(models.AssetMoveItem).filter(models.AssetMoveItem.asset_id == a1.id).all())} 笔" in page)

# 维修记录
check("维修单号 WX-", f"WX-{rep.report_date.year}-{rep.id:03d}" in page)
check("维修故障与结果", "屏幕不亮，开机黑屏" in page and "更换电源板" in page)
check("维修方与费用", "某某维修" in page and "120" in page)
check("维修费用合计", "费用合计 120.00 元" in page)

# 轨迹明细（日志）
check("轨迹含建档", "建档" in page and "批量导入" not in page)
check("轨迹含上传附件", "采购发票.pdf" in page and "发票" in page)
check("轨迹含人员变动", "使用人 → 赵医生" in page)

# 附件清单
check("附件清单含文件名/上传人/大小", "采购发票.pdf" in page and "发票" in page and "KB" in page)

# 报废全流程
r3 = adm.get(f"/assets/{a3.id}/print")
p3 = r3.text
check("报废档案 200", r3.status_code == 200, str(r3.status_code))
check("报废档案含报废单号 BF-", f"BF-{sc.apply_date.year}-{sc.id:03d}" in p3)
check("报废原因/方式/申请人", "主板烧毁无法修复" in p3 and "交有资质回收公司拆解" in p3)
check("报废档案含状态变化", "待报废 → 已报废" in p3, p3[p3.find("报废处置") - 120:p3.find("报废处置") + 160])
check("报废档案当前状态已报废", "已报废" in p3)

# 空数据资产（只有建档、无任何流转）
a_empty = create_asset("纯待入库资产", "ZC-2026-0204", "信息科", "900", in_stock=False)
re = adm.get(f"/assets/{a_empty.id}/print")
check("空流转资产打印页 200", re.status_code == 200, str(re.status_code))
check("空流转给「暂无」提示", "暂无流转单据" in re.text and "暂无维修记录" in re.text and "暂无报废申请" in re.text)

# ---------------------------------------------------------------- 4. 可见性
rp = usr.get(f"/assets/{a2.id}/print")
check("普通科室可打印本科室资产", rp.status_code == 200 and "医保办笔记本" in rp.text)
rq = usr.get(f"/assets/{a1.id}/print")
check("普通科室打印别科室资产 404", rq.status_code == 404, str(rq.status_code))
check("别科室打印页不泄露内容", "全流程台式机" not in rq.text)

anon = TestClient(main_mod.app, raise_server_exceptions=False)
ra = anon.get(f"/assets/{a1.id}/print", follow_redirects=False)
check("未登录访问跳登录", ra.status_code in (302, 303), str(ra.status_code))

# ---------------------------------------------------------------- 汇总
bad = [n for ok, n in RESULTS if not ok]
print(f"\nRESULT {len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
if bad:
    print("FAILED:", " | ".join(bad))
    sys.exit(1)
