"""打印中心回归测试（2026-11-03 大杨定）：先查、先看、再打印。

- 默认年度台账模式：列出任务，任务名可点进 /tasks/{id}，行内有「打印」进 /print/task/{id}。
- 按事件模式：选事件后只列出该事件拆出的任务，打印按钮拼 ?doc_id=。
- 按周期任务模式：选定义后只列出该定义生成的实例，打印按钮拼 ?def_id=。
- 侧栏与页面视觉统一（继承 base.html，page-head + filter-bar 风格）。
"""
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.models import Department, IncomingDoc, Task, TaskDef, User

TMP = Path(tempfile.mkdtemp(prefix="wb_print_"))
DB_FILE = TMP / "test.db"
engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal


def new_session():
    return dbmod.SessionLocal()


def login(c, username, password):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def seed(db):
    if db.query(Department).filter_by(name="信息科").first() is None:
        db.add(Department(name="信息科", sort=0))
    if db.query(User).filter_by(username="admin_user").first() is None:
        db.add(User(username="admin_user", display_name="管理员", role="admin",
                    password_hash=hash_password("test123")))
    db.flush()

    doc = IncomingDoc(doc_no="医保〔2026〕1号", title="关于某专项检查的通知",
                      source_org="市医保局", received_date=date(2026, 3, 1))
    db.add(doc)
    db.flush()

    defn = TaskDef(name="月度自查上报", period="month", active=True)
    db.add(defn)
    db.flush()

    # 事件拆出的任务
    t1 = Task(title="事件任务A", code="RW-2026-0001", dept="医保办", handle_dept="信息科",
              status="doing", doc_id=doc.id, issue_date=date(2026, 3, 2))
    # 周期定义生成的实例
    t2 = Task(title="周期任务B", code="RW-2026-0002", dept="信息科", handle_dept="信息科",
              status="done", def_id=defn.id, issue_date=date(2026, 4, 1))
    # 普通年度台账任务（无事件无定义）
    t3 = Task(title="年度任务C", code="RW-2026-0003", dept="医保办", handle_dept="信息科",
              status="not_started", issue_date=date(2026, 5, 1))
    db.add_all([t1, t2, t3])
    db.commit()
    return doc, defn, t1, t2, t3


def check(name, cond, extra=""):
    print(("  PASS " if cond else "  FAIL ") + name + ((" — " + extra) if extra else ""))
    if not cond:
        raise AssertionError(name + " " + extra)


def test_print_center():
    dbmod.init_db()
    db = new_session()
    doc, defn, t1, t2, t3 = seed(db)
    doc_id, def_id = doc.id, defn.id
    db.close()

    from fastapi.testclient import TestClient
    c = TestClient(main_mod.app)
    assert login(c, "admin_user", "test123").status_code in (302, 303)

    # ---- 默认（年度台账）模式 ----
    r = c.get("/print/center", follow_redirects=False)
    check("年度台账模式返回200", r.status_code == 200, f"code={r.status_code}")
    html = r.text
    check("任务名链接进详情 /tasks/{id}", f'href="/tasks/{t3.id}"' in html)
    check("行内打印链接进 /print/task/{id}", f'href="/print/task/{t3.id}"' in html)
    check("打印按钮拼年度参数", "/print/list?year=" in html)
    check("导出Excel按钮（年度模式）", "/export/tasks.xlsx?year=" in html)

    # ---- 仅点模式按钮、尚未选中具体项：模式必须保持，不能被重置成年度台账 ----
    r_e = c.get("/print/center?mode=event", follow_redirects=False)
    he = r_e.text
    check("点按事件按钮保持event模式", 'class="btn primary" href="/print/center?mode=event"' in he)
    check("按事件未选时显示事件下拉", "请选择事件" in he and "请选择事件后查看清单" in he)
    check("按事件未选时非年度台账", "/print/list?year=" not in he)
    r_d = c.get("/print/center?mode=def", follow_redirects=False)
    hd = r_d.text
    check("点按周期按钮保持def模式", 'class="btn primary" href="/print/center?mode=def"' in hd)
    check("按周期未选时显示周期下拉", "请选择周期任务" in hd and "请选择周期任务后查看清单" in hd)
    check("按周期未选时非年度台账", "/print/list?year=" not in hd)

    # ---- 按事件模式 ----
    r2 = c.get(f"/print/center?mode=event&doc_id={doc_id}", follow_redirects=False)
    check("按事件模式返回200", r2.status_code == 200)
    h2 = r2.text
    check("按事件列出该事件任务", f'href="/tasks/{t1.id}"' in h2)
    check("按事件不列周期/年度任务", f'href="/tasks/{t2.id}"' not in h2 and f'href="/tasks/{t3.id}"' not in h2)
    check("打印按钮拼 doc_id", f"/print/list?doc_id={doc_id}" in h2)
    check("按事件模式不显示导出Excel", "/export/tasks.xlsx" not in h2)
    check("显示当前范围(事件)", "事件：" in h2)

    # ---- 按周期任务模式 ----
    r3 = c.get(f"/print/center?mode=def&def_id={def_id}", follow_redirects=False)
    check("按周期任务模式返回200", r3.status_code == 200)
    h3 = r3.text
    check("按周期列出该定义实例", f'href="/tasks/{t2.id}"' in h3)
    check("按周期不列事件/年度任务", f'href="/tasks/{t1.id}"' not in h3 and f'href="/tasks/{t3.id}"' not in h3)
    check("打印按钮拼 def_id", f"/print/list?def_id={def_id}" in h3)
    check("显示当前范围(周期任务)", "周期任务：" in h3)

    print("\nALL PRINT-CENTER CHECKS PASSED")


if __name__ == "__main__":
    test_print_center()
