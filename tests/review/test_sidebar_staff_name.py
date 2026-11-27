# -*- coding: utf-8 -*-
"""侧栏「当前登录」显示关联人员姓名（临时库，不碰正式数据）。

覆盖：
 1. 账号关联了人员 → 侧栏显示人员姓名，不显示账号显示名
 2. 头像首字取人员姓名首字
 3. 未关联人员 → 退回显示名
 4. 显示名也为空 → 退回登录账号名
 5. 人员在后台被改名后，侧栏下次请求跟着变（不是登录时缓存的）
 6. 解除关联 → 立刻退回显示名
 7. 鼠标悬停提示里有「登录账号」，改名后账号仍可辨识
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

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


TMP = Path(tempfile.mkdtemp(prefix="test_sidebar_name_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

for name, dept in [("张三", "信息科"), ("李四", "医务科")]:
    db.add(models.Staff(name=name, dept=dept, role="handler", active=True))
db.add(models.Department(name="信息科", sort=1, active=True))
db.commit()

zhang = db.query(models.Staff).filter_by(name="张三").one()
# A：关联了人员，显示名故意写成「账号张三」——侧栏必须优先显示「张三」
# B：未关联
# C：未关联且显示名为空
db.add(models.User(username="acc_a", display_name="账号张三",
                   password_hash=hash_password("pw123456"), role="user", active=True,
                   staff_id=zhang.id))
db.add(models.User(username="acc_b", display_name="李会计",
                   password_hash=hash_password("pw123456"), role="user", active=True))
db.add(models.User(username="acc_c", display_name="",
                   password_hash=hash_password("pw123456"), role="user", active=True))
db.commit()

PW = "pw123456"


def sidebar_html(username: str) -> str:
    """新开客户端登录，取首页侧栏「当前登录」那一段 HTML。"""
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": username, "password": PW}, follow_redirects=False)
    assert r.status_code == 303, (username, r.status_code)
    html = c.get("/").text
    i = html.find('class="user-box"')
    assert i > 0, "侧栏当前登录块没渲染出来"
    return html[i - 200 : i + 900]


def name_line(block: str) -> str:
    """取 .user-name 那个 div 的整行（含 title 属性）。"""
    k = block.find('class="user-name"')
    assert k > 0, "没找到 .user-name"
    start = block.rfind("<div", 0, k)
    end = block.find("</div>", k)
    return block[start:end]


# ================================================================ 1/2. 关联人员优先
a = sidebar_html("acc_a")
line_a = name_line(a)
check("A1 显示关联人员姓名", "张三" in line_a, line_a)
check("A1 不显示账号显示名", "账号张三" not in line_a, line_a)
check("A2 头像首字取人员姓名", 'class="user-avatar">张<' in a, a[a.find("user-avatar") : a.find("user-avatar") + 60])
check("A7 悬停提示带登录账号", "登录账号：acc_a" in line_a, line_a)
check("A7 悬停提示带科室", "信息科" in line_a, line_a)
check("A 角色仍在（管理员/普通用户等）", 'class="user-role"' in a and "普通用户" in a, a[-400:])

# ================================================================ 3. 未关联 → 显示名
b = sidebar_html("acc_b")
line_b = name_line(b)
check("B3 未关联显示显示名", "李会计" in line_b, line_b)
check("B3 未关联时头像取显示名首字", 'class="user-avatar">李<' in b)

# ================================================================ 4. 显示名空 → 账号名
c = sidebar_html("acc_c")
line_c = name_line(c)
check("C4 显示名空时退回账号名", "acc_c" in line_c, line_c)

# ================================================================ 5. 改名即时生效
zhang.name = "张三丰"
db.commit()
a2 = sidebar_html("acc_a")
check("A5 人员改名后侧栏跟着变", "张三丰" in name_line(a2) and "张三" not in name_line(a2).replace("张三丰", ""), name_line(a2))

# ================================================================ 6. 解绑立刻回落
u_a = db.query(models.User).filter_by(username="acc_a").one()
u_a.staff_id = None
db.commit()
a3 = sidebar_html("acc_a")
check("A6 解除关联后退回显示名", "账号张三" in name_line(a3), name_line(a3))

print()
ok_n = sum(1 for ok, _, _ in RESULTS if ok)
print(f"RESULT: {ok_n}/{len(RESULTS)} PASS")
if ok_n != len(RESULTS):
    print("失败项：")
    for ok, name, detail in RESULTS:
        if not ok:
            print("  -", name, "|", detail)
    sys.exit(1)
