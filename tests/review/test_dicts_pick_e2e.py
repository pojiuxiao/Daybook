# -*- coding: utf-8 -*-
"""字典维护「点行选中 → 右栏编辑 / 未选中 → 右栏新增」端到端断言（临时库，不碰正式 task.db）。"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.models import DictItem, User
from app.services import admin_service as adm
from fastapi.testclient import TestClient

TMP = Path(tempfile.mkdtemp(prefix="wb_dictpick_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DATA_DIR = TMP
adm.DB_PATH = TMP / "t.db"
adm.ARCHIVE_DIR = TMP / "archive"
dbmod.Base.metadata.create_all(engine)
dbmod.init_db()

s = dbmod.SessionLocal()
s.add(User(username="rev", display_name="审查", password_hash=hash_password("rev123"), role="admin", active=True))
s.commit()
sec_item = s.query(DictItem).filter(DictItem.kind == "secrecy").order_by(DictItem.sort).first()
SEC_ID = sec_item.id
SEC_LABEL = sec_item.label
urg = s.query(DictItem).filter(DictItem.kind == "urgency").order_by(DictItem.sort).first()
URG_ID = urg.id
s.close()

c = TestClient(main_mod.app)
c.post("/login", data={"username": "rev", "password": "rev123", "next": ""})

results = []


def check(name, ok, extra=""):
    results.append((name, ok, extra))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"))


def card_of(html, kind):
    """截取某个分类的整张卡片片段（从 id="k-kind" 到下一个 id="k-" 或页尾）。"""
    i = html.find(f'id="k-{kind}"')
    if i < 0:
        return ""
    j = html.find('id="k-', i + 10)
    return html[i : j if j > 0 else len(html)]


# ================================================================ 1. 未选中
r = c.get("/admin/dicts")
h = r.text
check("未选中：页面 200", r.status_code == 200, r.status_code)
check("表格操作列已移除", ">操作</th>" not in h)
check("表格里不再有逐行输入框", 'name="label" form="dict-' not in h)
check("隐藏的行内 form 已移除", 'id="dict-' not in h)
check("行可点选中（pick-row + onclick）", 'class="pick-row' in h and "location.href='?sel=" in h)
check("点行链接带分类锚点", f"#k-secrecy" in h)
for kind, label in [("secrecy", "密级"), ("urgency", "紧急程度")]:
    seg = card_of(h, kind)
    check(f"未选中时「{label}」右栏是新增表单", "/admin/dicts/create" in seg and "新增到" in seg)
    check(f"未选中时「{label}」没有编辑表单", "/update" not in seg)
check("密级卡里没有 sel-row 高亮", "sel-row" not in card_of(h, "secrecy"))

# ================================================================ 2. 选中一条
r = c.get(f"/admin/dicts?sel={SEC_ID}")
h = r.text
check("选中：页面 200", r.status_code == 200, r.status_code)
sec = card_of(h, "secrecy")
urgc = card_of(h, "urgency")
check("选中行加了 sel-row 高亮", "sel-row" in sec)
check("编辑表单指向 /update", f"/admin/dicts/{SEC_ID}/update" in sec)
check("编辑表单带出当前显示名", f'value="{SEC_LABEL}"' in sec)
check("编辑面板标题显示正在改哪条", f"编辑「{SEC_LABEL}」" in sec)
check("保存按钮在内容下面", sec.find("保存") > sec.find('name="remark"'))
check("设默认/停用/删除也在内容下面", all(
    sec.find(k) > sec.find('name="remark"') for k in ("设默认", "停用", "删除")
))
check("右栏不再显示新增表单", "新增到「密级」" not in sec)
check("给了「＋ 新增」返回入口", "＋ 新增" in sec)

# 2026-10-26 大杨要求：保存 / 设默认 / 停用 / 删除 挤在同一行，不再分两块
def actions_of(seg):
    """截取 .side-actions 这一块（到其后面的说明文字 <div class="hint" 为止）。"""
    i = seg.find('class="side-actions"')
    if i < 0:
        return ""
    j = seg.find('<div class="hint"', i)
    return seg[i : j if j > 0 else len(seg)]


acts = actions_of(sec)
check("单个 .side-actions 行存在", 'class="side-actions"' in sec)
check("保存/设默认/停用/删除 四个按钮都在同一行块里", all(
    k in acts for k in ("保存", "设默认", "停用", "删除")
), acts[-120:])
check("虚线分隔 .side-sep 已去掉", '<div class="side-sep"' not in sec)
check("保存按钮用 form 属性挂回编辑表单", 'form="f-edit-' in sec)
check("保存按钮的 form 值与编辑表单 id 对得上",
      f'form="f-edit-{SEC_ID}"' in sec and f'id="f-edit-{SEC_ID}"' in sec)
check("另一个分类仍是新增表单（互不影响）", "新增到「紧急程度」" in urgc and "/update" not in urgc)
check("选中态下表格仍无输入框", 'name="label" form="dict-' not in h)

# ================================================================ 3. 参数边界
for q, label in [("?sel=", "空 sel 不 422"), ("?sel=abc", "非数字 sel 不 422"), ("?sel=999999", "不存在的 sel")]:
    rr = c.get("/admin/dicts" + q)
    check(f"{label}", rr.status_code == 200, rr.status_code)
rr = c.get("/admin/dicts?sel=999999")
check("不存在的 sel 回退成新增表单",
      'pick-row sel-row' not in rr.text and "新增到「密级」" in rr.text)

# ================================================================ 4. POST 回跳
def loc(resp):
    return resp.headers.get("location", "")


r = c.post(f"/admin/dicts/{SEC_ID}/update",
           data={"label": SEC_LABEL, "code": "X1", "remark": "", "sync_history": ""},
           follow_redirects=False)
L = loc(r)
check("保存后回到该条（带 sel）", f"sel={SEC_ID}" in L, L)
check("保存后带分类锚点", "#k-secrecy" in L, L)
check("提示参数在锚点之前（不会被吃掉）", L.find("ok=") < L.find("#"), L)

r = c.post(f"/admin/dicts/{SEC_ID}/default", follow_redirects=False)
L = loc(r)
check("设默认后仍停在该条", f"sel={SEC_ID}" in L and "#k-secrecy" in L, L)

r = c.post(f"/admin/dicts/{SEC_ID}/toggle", follow_redirects=False)
L = loc(r)
check("停用后仍停在该条", f"sel={SEC_ID}" in L and "#k-secrecy" in L, L)

r = c.post(f"/admin/dicts/{SEC_ID}/move", data={"delta": "1", "sel": str(SEC_ID)},
           follow_redirects=False)
L = loc(r)
check("调顺序后不丢失选中", f"sel={SEC_ID}" in L and "#k-secrecy" in L, L)

r = c.post("/admin/dicts/create",
           data={"kind": "secrecy", "label": "验证新增项", "code": "", "remark": "", "is_default": ""},
           follow_redirects=False)
L = loc(r)
check("新增后回该分类且不选中", "sel=" not in L and "#k-secrecy" in L, L)

# 删除：先建一个没被引用的，再删
s = dbmod.SessionLocal()
tmp_item = DictItem(kind="secrecy", code="DELME", label="待删项", sort=999, active=True)
s.add(tmp_item)
s.commit()
DEL_ID = tmp_item.id
s.close()
r = c.post(f"/admin/dicts/{DEL_ID}/delete", follow_redirects=False)
L = loc(r)
check("删除后不再指向已删条目", "sel=" not in L and "#k-secrecy" in L, L)

# ================================================================ 5. 收尾
bad = [n for n, ok, _ in results if not ok]
print(f"\n合计 {len(results)} 项，通过 {len(results) - len(bad)}，失败 {len(bad)}")
if bad:
    print("失败项：", bad)
print(f"模板库：{TMP}")
sys.exit(1 if bad else 0)
