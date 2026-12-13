# -*- coding: utf-8 -*-
"""事件重要程度：选项、标题底色、任务继承同色（临时库，不碰正式数据）。

覆盖：
1. 老库 _ensure_columns 补 importance 列（幂等，不动老数据）
2. 新建事件保存重要程度；非法值兜底「一般」
3. 事件登记列表：标题格带对应底色类（重要=imp-important，紧急=imp-urgent，一般=无色）
4. 拆出的任务：台账列表与事件详情页任务表继承同一底色
5. 事件详情页展示重要程度标签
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


TMP = Path(tempfile.mkdtemp(prefix="test_importance_"))

# ---- 1. 老库补列（独立小库，只建一张旧结构表） ----
old_engine = create_engine("sqlite:///" + (TMP / "old.db").as_posix())
with old_engine.begin() as conn:
    conn.exec_driver_sql(
        "CREATE TABLE incoming_docs (id INTEGER PRIMARY KEY, title VARCHAR(300), urgency VARCHAR(20))"
    )
_prev_engine = dbmod.engine
dbmod.engine = old_engine
try:
    dbmod._ensure_columns()
    dbmod._ensure_columns()  # 幂等
finally:
    dbmod.engine = _prev_engine
with old_engine.connect() as conn:
    cols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(incoming_docs)")}
check("老库补出 importance 列", "importance" in cols, str(cols))

# ---- 2. 主测试库 ----
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
db = dbmod.SessionLocal()

db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("admin123"), role="admin", active=True))
db.commit()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "admin", "password": "admin123"}, follow_redirects=False)
check("登录成功", r.status_code == 303, f"status={r.status_code}")

# ---- 3. 新建事件：三档重要程度 ----
def make_doc(title, importance=None):
    data = {"title": title}
    if importance is not None:
        data["importance"] = importance
    r = client.post("/docs/new", data=data, follow_redirects=False)
    assert r.status_code == 303, r.status_code
    return r.headers["location"]

make_doc("紧急事件-测试", "紧急")
make_doc("重要事件-测试", "重要")
make_doc("普通事件-测试")           # 不传 = 默认一般
make_doc("非法值事件-测试", "火星级")  # 非法值兜底一般

def doc_by_title(title):
    db.expire_all()
    return db.query(models.IncomingDoc).filter_by(title=title).first()

d_urgent = doc_by_title("紧急事件-测试")
d_important = doc_by_title("重要事件-测试")
d_normal = doc_by_title("普通事件-测试")
d_bad = doc_by_title("非法值事件-测试")

check("紧急事件已落库且档位正确", d_urgent is not None and d_urgent.importance == "紧急",
      d_urgent.importance if d_urgent else "None")
check("重要事件已落库且档位正确", d_important is not None and d_important.importance == "重要")
check("不传时默认为一般", d_normal is not None and d_normal.importance == "一般")
check("非法值兜底为一般", d_bad is not None and d_bad.importance == "一般")

# ---- 4. 事件登记列表：标题底色类 ----
html = client.get("/docs").text
check("列表：紧急事件标题格带 imp-urgent", "title-cell imp-urgent" in html)
check("列表：重要事件标题格带 imp-important", "title-cell imp-important" in html)
check("列表：一般事件标题格不带底色类", html.count("title-cell imp-") == 2, f"count={html.count('title-cell imp-')}")
check("事件列表：序号格上密级底色（内部=浅蓝）", "#E6F1FB" in html)

# ---- 5. 拆任务：任务继承事件底色 ----
r = client.post(
    f"/docs/{d_urgent.id}/tasks",
    data={"title": ["紧急事件拆出的任务"], "dept": [""], "owner": [""],
          "due": [""], "priority": ["mid"], "deliverable": [""], "type_id": [""]},
    follow_redirects=False,
)
check("拆解任务 303", r.status_code == 303, r.status_code)
db.expire_all()
t = db.query(models.Task).filter_by(title="紧急事件拆出的任务").first()
check("任务已创建且挂在事件下", t is not None and t.doc_id == d_urgent.id)

check("任务继承重要程度", t is not None and t.importance == "紧急", t.importance if t else "None")
check("任务底色类与事件一致", t is not None and t.importance_tone == "imp-urgent",
      t.importance_tone if t else "None")

html_task = client.get("/").text
check("台账列表：任务标题格带 imp-urgent", "title-cell imp-urgent" in html_task)
check("台账：序号格上密级底色（内部=浅蓝）", "#E6F1FB" in html_task)

# 改密级 → 事件列表与台账的序号底色同步跟着变
r = client.post(f"/docs/{d_urgent.id}/edit",
                data={"title": "紧急事件-测试", "secrecy": "秘密", "importance": "紧急"},
                follow_redirects=False)
check("修改密级 303", r.status_code == 303, r.status_code)
html_docs2 = client.get("/docs").text
html_task2 = client.get("/").text
check("改密级后：事件列表序号底色变浅橙", "#FAEEDA" in html_docs2)
check("改密级后：台账序号底色同步", "#FAEEDA" in html_task2)

# ---- 台账图例：三组说明齐全 + 色标对应 ----
check("图例：密级组齐全", "密级：" in html_task and "公开" in html_task and "机密" in html_task)
check("图例：紧急程度组齐全", "紧急程度：" in html_task and "加急" in html_task and "特急" in html_task)
check("图例：重要程度组齐全", "重要程度：" in html_task and "（任务标题底色）" in html_task)
_groups = html_task.count('class="lg-group"')
check("图例：三组都在同一图例条内", _groups == 3, f"count={_groups}")
check("图例：密级「内部」用浅蓝底色方块", "#E6F1FB" in html_task)
check("图例：加急/重要用橙色", html_task.count("#e0a020") >= 2, f"count={html_task.count('#e0a020')}")
check("图例：特急/紧急用红色", html_task.count("#d9534f") >= 2, f"count={html_task.count('#d9534f')}")

# ---- 5b. 自定义字典档位（code）也能取到色标（2026-12-12）----
# 后台字典可改名，表单提交的是 code，颜色查询必须 code/label 两种口径都认，
# 否则图例会变白块、紧急程度变灰点。
_lc = models.level_color
check("图例/台账同口径：密级 code=inner 取浅蓝", _lc("secrecy", "inner", bg=True) == "#E6F1FB")
check("图例/台账同口径：密级 code=work 取浅橙", _lc("secrecy", "work", bg=True) == "#FAEEDA")
check("图例/台账同口径：密级 label=内部资料 同样取浅蓝", _lc("secrecy", "内部资料", bg=True) == "#E6F1FB")
check("图例/台账同口径：紧急 code=limit 取橙", _lc("urgency", "limit") == "#e0a020")
check("图例/台账同口径：紧急 code=normal 取灰", _lc("urgency", "normal") == "#c9c4ba")
check("图例/台账同口径：未知档位回退灰不抛错", _lc("urgency", "unknown") == "#c9c4ba")

html_doc = client.get(f"/docs/{d_urgent.id}").text
check("事件详情：任务表带 imp-urgent", "title-cell imp-urgent" in html_doc)
check("事件详情：显示重要程度标签", ">紧急</span>" in html_doc and "重要程度" in html_doc)

# ---- 6. 无关联事件的周期任务不受影响 ----
t2 = models.Task(code="RW-NODOC-1", title="无事件任务", status="not_started", priority="mid")
db.add(t2)
db.commit()
check("无事件任务无底色类", t2.importance == "" and t2.importance_tone == "", (t2.importance, t2.importance_tone))

# 清理
db.close()
import shutil
shutil.rmtree(TMP, ignore_errors=True)

print()
n_fail = sum(1 for ok, _, _ in RESULTS if not ok)
print("RESULT:", "ALL PASS" if n_fail == 0 else f"{n_fail} FAILED")
sys.exit(1 if n_fail else 0)
