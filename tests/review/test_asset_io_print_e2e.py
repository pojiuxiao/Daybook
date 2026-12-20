# -*- coding: utf-8 -*-
"""资产导入导出入口 + 打印报表端到端测试（临时库，不碰正式数据）。

覆盖：
1. 导入/导出/模板/打印入口的显隐（仓库 vs 普通科室、四个视图）
2. 台账报表：汇总、明细、签字栏、筛选（关键字/科室/状态/分类/质保）
3. 流水报表：scope=flows、direction、可见性
4. 导出 Excel 与页面筛选同口径（openpyxl 解析实际行数）
5. 权限：普通用户报表只含本科室资产，导入入口不可见
"""
from __future__ import annotations

import io
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from openpyxl import load_workbook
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


TMP = Path(tempfile.mkdtemp(prefix="test_asset_io_print_"))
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
db.add(models.User(username="store_hdl", display_name="钱仓管", role="user", active=True,
                   password_hash=hash_password("pw"), staff_id=staff_ids["钱仓管"]))
db.add(models.Setting(key="asset_store_dept", value="总务科", label="资产仓库科室"))
for d in ("信息科", "医保办", "总务科"):
    db.add(models.DeptModule(dept=d, module="assets"))
for s in db.query(models.Staff).all():
    db.add(models.StaffModule(staff_id=s.id, module="assets"))
db.add(models.DictItem(kind="asset_category", code="台式计算机", label="台式计算机", sort=1))
db.add(models.DictItem(kind="asset_category", code="笔记本", label="笔记本", sort=2))
db.commit()


def login(u: str):
    c = TestClient(main_mod.app, raise_server_exceptions=False)
    r = c.post("/login", data={"username": u, "password": "pw"}, follow_redirects=False)
    assert r.status_code == 303, (u, r.status_code)
    return c


adm = login("admin")
usr = login("usr")
store = login("store_hdl")


def create_asset(name, code, dept, category, price, in_stock=True):
    data = {"name": name, "code": code, "category": category, "dept": dept,
            "location": "1F 机房", "purchase_date": "2026-01-10",
            "purchase_price": price, "supplier": "某某科技",
            "warranty_until": "2026-12-20"}
    if in_stock:
        data["in_stock"] = "1"
    r = adm.post("/assets/new", data=data, follow_redirects=False)
    check(f"建档 {code}", r.status_code in (302, 303), str(r.status_code))


create_asset("测试台式机", "ZC-2026-0101", "信息科", "台式计算机", "4500")
create_asset("测试笔记本", "ZC-2026-0102", "医保办", "笔记本", "6800")
create_asset("测试打印机", "ZC-2026-0103", "信息科", "台式计算机", "3000")

# ---------------------------------------------------------------- 1. 入口
home = adm.get("/assets").text
check("总览有导出按钮", 'id="assetExport"' in home)
check("总览有打印按钮", 'id="assetPrint"' in home)
check("总览有导入入口", 'href="/assets/import"' in home)
check("总览有模板下载", 'href="/assets/template.xlsx"' in home)
check("导出链接指向 export.xlsx", 'href="/assets/export.xlsx"' in home)
# 2026-12-13：数据工具从顶部工具条移进「01 资产清单」面板头（标题与搜索框之间）
_p_head = home.find('class="panel-head"')
_p_tools = home.find('class="head-tools"')
_p_search = home.find('id="assetSearch"')
check("工具位于资产清单面板头内", _p_head >= 0 and _p_head < _p_tools < _p_search,
      f"head={_p_head} tools={_p_tools} search={_p_search}")
check("总览顶部工具条已移除", 'class="view-tools"' not in home)

user_home = usr.get("/assets").text
check("普通科室无导入入口", 'href="/assets/import"' not in user_home)
check("普通科室无模板下载", 'href="/assets/template.xlsx"' not in user_home)
check("普通科室仍可导出", 'id="assetExport"' in user_home)
check("普通科室仍可打印", 'id="assetPrint"' in user_home)

flows_page = adm.get("/assets/flows").text
check("出入库页打印链接带 scope=flows", 'id="assetPrint" href="/assets/print?scope=flows"' in flows_page)
check("出入库页不显示导出按钮", 'id="assetExport"' not in flows_page)
check("出入库页不显示导入按钮", 'href="/assets/import"' not in flows_page)
check("出入库页打印仍在顶部工具条", 'class="view-tools"' in flows_page)
for path in ("/assets/repairs", "/assets/scraps"):
    check(f"{path} 不显示打印按钮（避免误导为资产台账）",
          'id="assetPrint"' not in adm.get(path).text)

check("导入页管理员可达", adm.get("/assets/import").status_code == 200)
check("导入页普通科室被拦", usr.get("/assets/import", follow_redirects=False).status_code in (302, 303))
check("模板下载 200", adm.get("/assets/template.xlsx").status_code == 200)

# ---------------------------------------------------------------- 2. 台账报表
r = adm.get("/assets/print")
report = r.text
check("台账报表 200", r.status_code == 200, str(r.status_code))
check("报表标题为资产台账报表", "资产台账报表" in report)
check("报表含三台资产", all(c in report for c in ("ZC-2026-0101", "ZC-2026-0102", "ZC-2026-0103")))
check("报表含合计金额", "14,300.00" in report, report[report.find("购置金额合计") - 60:report.find("购置金额合计") + 120])
check("报表含签字栏", "科室负责人" in report and "制表人" in report)
check("报表含打印人", "张管理" in report)
check("报表含状态分布", "状态分布" in report and "科室分布" in report)
check("报表未残留模板标记", "{{" not in report and "{%" not in report)
# 2026-12-13：签字栏改「每页页脚」——打印时 fixed 逐页重复，屏幕预览仍保留文末签字栏
_pf = report.find('class="rpt-sign-print"')
check("报表含逐页打印页脚", _pf >= 0)
check("页脚含制表人/科室负责人/日期", _pf >= 0 and all(
    x in report[_pf:_pf + 400] for x in ("制表人：", "科室负责人：", "日期：")))
check("打印页脚用 fixed 逐页重复", "position: fixed" in report and ".rpt-sign-print" in report)
check("打印时隐藏文末签字栏", ".rpt-page > .rpt-sign { display: none" in report)
check("屏幕预览仍保留文末签字栏", 'class="rpt-sign"' in report)
check("@page 给页脚留底部空白", "margin: 12mm 13mm 20mm" in report)

r2 = adm.get("/assets/print?kw=0102")
check("关键字筛选只留 0102", "ZC-2026-0102" in r2.text and "ZC-2026-0101" not in r2.text)
r3 = adm.get("/assets/print?dept=" + "医保办")
check("科室筛选只留医保办", "ZC-2026-0102" in r3.text and "ZC-2026-0103" not in r3.text)
r4 = adm.get("/assets/print?status=in_use")
check("状态筛选无匹配时给空提示", "当前筛选条件下没有资产" in r4.text)
r5 = adm.get("/assets/print?category=" + "笔记本")
check("分类筛选只留笔记本", "ZC-2026-0102" in r5.text and "ZC-2026-0101" not in r5.text)
r6 = adm.get("/assets/print?warranty=1")
check("质保筛选含临期资产", "ZC-2026-0101" in r6.text)
check("质保筛选提示写进筛选说明", "质保临期/过期" in r6.text)

# ---------------------------------------------------------------- 3. 流水报表
rf = adm.get("/assets/print?scope=flows")
check("流水报表 200", rf.status_code == 200, str(rf.status_code))
check("流水报表标题", "资产出入库流水报表" in rf.text)
check("流水报表同样带逐页页脚", 'class="rpt-sign-print"' in rf.text)
check("流水报表含入库单号", "RK-" in rf.text)
check("流水报表含资产编号", "ZC-2026-0101" in rf.text)
ri = adm.get("/assets/print?scope=flows&direction=in")
check("方向筛选只留入库", "RK-" in ri.text and "CK-" not in ri.text)
rn = adm.get("/assets/print?scope=flows&kw=不存在")
check("流水无匹配提示", "当前筛选条件下没有流转单据" in rn.text)

# ---------------------------------------------------------------- 4. 导出同口径
resp = adm.get("/assets/export.xlsx")
check("导出 200", resp.status_code == 200)
check("导出是 xlsx", resp.headers.get("content-type", "").endswith("spreadsheetml.sheet"))
wb = load_workbook(io.BytesIO(resp.content))
ws = wb.active
codes = [ws.cell(row=i, column=1).value for i in range(2, ws.max_row + 1)]
check("导出含三台资产", all(c in codes for c in ("ZC-2026-0101", "ZC-2026-0102", "ZC-2026-0103")), str(codes))
resp2 = adm.get("/assets/export.xlsx?kw=0102")
ws2 = load_workbook(io.BytesIO(resp2.content)).active
codes2 = [ws2.cell(row=i, column=1).value for i in range(2, ws2.max_row + 1)]
check("导出关键字筛选与报表同口径", codes2 == ["ZC-2026-0102"], str(codes2))
resp3 = adm.get("/assets/export.xlsx?warranty=1")
ws3 = load_workbook(io.BytesIO(resp3.content)).active
check("导出质保筛选有结果", ws3.max_row >= 2, str(ws3.max_row))

# ---------------------------------------------------------------- 5. 权限
rp = usr.get("/assets/print")
check("普通用户报表 200", rp.status_code == 200)
check("普通用户只见本科室资产", "ZC-2026-0102" in rp.text and "ZC-2026-0101" not in rp.text)
check("普通用户报表不含别科金额", "14,300.00" not in rp.text)
check("普通用户流水报表 200", usr.get("/assets/print?scope=flows").status_code == 200)

# ---------------------------------------------------------------- 汇总
bad = [n for ok, n, _ in RESULTS if not ok]
print(f"\nRESULT {len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
if bad:
    print("FAILED:", " | ".join(bad))
    sys.exit(1)
