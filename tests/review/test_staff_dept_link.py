# -*- coding: utf-8 -*-
"""责任人 → 责任科室 联动（临时库，不碰正式数据）。

覆盖：
 1. 拆解页注入 人员→科室 映射 JSON（staffDeptData）
 2. 映射内容正确：张三→信息科、李四→医保办、未填科室的人不进映射值
 3. 拆解行的 责任人 / 责任科室 下拉都带各自的选项
 4. 提交拆解（owner=张三）后端正常接受，不报错
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.models as models
from app.auth import hash_password

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_staff_dept_link_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

# 张三→信息科，李四→医保办，王五→未填科室（测"无科室不覆盖"）
for name, dept in (("张三", "信息科"), ("李四", "医保办"), ("王五", "")):
    db.add(models.Staff(name=name, dept=dept, role="handler", active=True))
for d in ("信息科", "医保办"):
    db.add(models.Department(name=d, sort=1, active=True))
db.add(
    models.User(
        username="admin", display_name="管理员",
        password_hash=hash_password("pw123456"), role="admin", active=True,
    )
)
db.commit()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "pw123456"}, follow_redirects=False)
check("管理员登录", r.status_code == 303, r.status_code)


def loc(resp) -> str:
    return unquote(resp.headers.get("location", ""))


def new_doc(title: str) -> int:
    r = client.post(
        "/docs/new",
        data={"title": title, "secrecy": "内部", "urgency": "普通", "importance": "一般"},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.status_code
    return int(loc(r).split("/docs/")[1].split("?")[0])


doc_id = new_doc("联动测试事件")
page = client.get(f"/docs/{doc_id}")
html = page.text
check("拆解页 200", page.status_code == 200, page.status_code)

# ---------------------------------------------------------------- 1. 映射 JSON 注入
check("页面含 staffDeptData 脚本", 'id="staffDeptData"' in html)
import re
m = re.search(r'id="staffDeptData"[^>]*>([^<]*)</script>', html)
check("能提取 staffDeptData 内容", bool(m))
data = json.loads(m.group(1)) if m else {}
check("映射含 张三→信息科", data.get("张三") == "信息科", str(data))
check("映射含 李四→医保办", data.get("李四") == "医保办", str(data))
check("未填科室的人映射值为空串", data.get("王五") == "", str(data))

# ---------------------------------------------------------------- 2. 拆解行下拉选项
check("拆解行责任人下拉含 张三", 'value="张三"' in html)
check("拆解行责任人下拉含 李四", 'value="李四"' in html)
check("拆解行责任科室下拉含 信息科", 'value="信息科"' in html)
check("拆解行责任科室下拉含 医保办", 'value="医保办"' in html)
# 拆解为默认行模板（class c-owner / c-dept）
check("拆解行有责任人下拉 c-owner", 'class="c-owner"' in html)
check("拆解行有责任科室下拉 c-dept", 'class="c-dept"' in html)

# ---------------------------------------------------------------- 3. 提交拆解（owner=张三）后端接受
r = client.post(
    f"/docs/{doc_id}/tasks",
    data={
        "title": ["联动任务"],
        "content": [""],
        "dept": ["信息科"],
        "owner": ["张三"],
        "due": [""],
        "priority": ["mid"],
        "deliverable": [""],
        "type_id": [""],
    },
    follow_redirects=False,
)
check("提交拆解 303", r.status_code == 303, r.status_code)
check("提交后回跳拆解页", loc(r).startswith(f"/docs/{doc_id}"), loc(r))
detail = client.get(f"/docs/{doc_id}").text
check("拆解出的任务项责任人=张三", 'value="张三"' in detail or ">张三<" in detail)

# ---------------------------------------------------------------- 汇总
passed = sum(1 for ok, _, _ in RESULTS if ok)
print(f"\n合计 {passed}/{len(RESULTS)} 通过")
sys.exit(0 if passed == len(RESULTS) else 1)
