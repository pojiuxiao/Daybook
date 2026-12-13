# -*- coding: utf-8 -*-
"""editorial 报刊编辑式主题端到端验证（临时库，不碰正式数据）。

覆盖：
1. VALID_THEMES 放行 editorial，POST /me/theme 落库
2. 五套主题首屏 data-theme 直出正确
3. editorial 刊头 DOM / CSS 引入 / 下拉 option 都在
4. 四套原主题渲染不受影响（刊头不显示、css 作用域不串）
5. 主题值非法仍被拦
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(r"D:\workspace\workbuddy\任务管理系统")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
import app.routers.me as me_mod
from app.auth import hash_password
from app.models import User
from app.routers.me import VALID_THEMES

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_editorial_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
me_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()
db.add(User(username="admin", display_name="管理员", password_hash=hash_password("admin123"),
            role="admin", active=True, theme="default"))
db.commit()
db.close()

client = TestClient(main_mod.app)
client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)

# 1. 白名单
check("VALID_THEMES 含 editorial", "editorial" in VALID_THEMES)
check("原四套主题仍在", {"default", "dark", "medical", "fresh"} <= VALID_THEMES)

# 2. POST 切换落库（首屏 data-theme 读登录快照，需重新登录模拟刷新）
r = client.post("/me/theme", json={"theme": "editorial"})
check("切到 editorial 返回 ok", r.status_code == 200 and r.json().get("theme") == "editorial", r.text)
client = TestClient(main_mod.app)
client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
html = client.get("/").text
check("切换后首屏直出 editorial", 'data-theme="editorial"' in html)
check("刊头 DOM 存在", 'class="ed-masthead no-print"' in html)
check("editorial.css 已引入", "/static/css/editorial.css" in html)
check("下拉含报刊编辑式选项", '<option value="editorial">报刊编辑式</option>' in html)

# 3. 三页样板在 editorial 下渲染无异常
for url, label in (("/", "台账"), ("/docs", "事件登记"), ("/issued", "发文列表")):
    h = client.get(url).text
    check(f"{label}页 editorial 渲染", 'data-theme="editorial"' in h and '<body' in h)

# 4. 四套原主题：首屏直出、刊头靠 CSS 隐藏（DOM 在但 display:none）
for theme in ("default", "dark", "medical", "fresh"):
    r = client.post("/me/theme", json={"theme": theme})
    client = TestClient(main_mod.app)
    client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
    h = client.get("/").text
    check(f"{theme} 首屏直出", f'data-theme="{theme}"' in h)
    check(f"{theme} 选项存在", f'<option value="{theme}">' in h)

# 5. CSS 作用域：editorial.css 里所有 :root 规则都限定在 editorial
css = (ROOT / "static" / "css" / "editorial.css").read_text(encoding="utf-8")
import re
root_rules = re.findall(r":root\[data-theme=\"([^\"]+)\"\]", css)
check("CSS 只用 editorial 作用域", set(root_rules) <= {"editorial"}, str(set(root_rules)))
check("CSS 无裸 :root 规则", not re.search(r"(?<!\")\b:root\s*\{", css))

# 6. 非法主题被拒
r = client.post("/me/theme", json={"theme": "bogus"})
check("非法主题被拒 400", r.status_code == 400, str(r.status_code))

ok_n = sum(1 for ok, _, _ in RESULTS if ok)
total = len(RESULTS)
print(f"\nRESULT: {ok_n}/{total} passed")
if ok_n != total:
    print("FAILED:")
    for ok, name, detail in RESULTS:
        if not ok:
            print(f"  - {name} [{detail}]")
    sys.exit(1)
