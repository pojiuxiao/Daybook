"""「来文」→「事件」全站改文案 端到端验证（灵北星审查用）。

安全约定：
- 全程使用**临时数据库与临时目录**，不碰正式库 data/task.db、不碰 data/archive、不碰 8020。
- TestClient 故意**不用** `with` 上下文，不触发 lifespan，不会在正式库上建表。
- 只发 GET 请求，不写任何业务数据。

跑法：
    python tests/review/test_rename_label_e2e.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_report_lines: list[str] = []


def log(line: str = "") -> None:
    _report_lines.append(line)
    try:
        print(line)
    except UnicodeEncodeError:
        print(line.encode("gbk", "replace").decode("gbk"))


from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import Department, IncomingDoc, Staff, Task, User  # noqa: E402
from app.services import admin_service as adm  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


# ================================================================ 临时环境

TMP = Path(tempfile.mkdtemp(prefix="wb_rename_test_"))
DB_FILE = TMP / "test.db"
ARCHIVE = TMP / "archive"
(ARCHIVE / "docs").mkdir(parents=True)
(ARCHIVE / "tasks").mkdir(parents=True)

engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal

# 服务层的路径常量也切到临时目录，守住「不碰正式 data/」
adm.DATA_DIR = TMP
adm.DB_PATH = DB_FILE
adm.ARCHIVE_DIR = ARCHIVE

dbmod.Base.metadata.create_all(engine)
dbmod.init_db()

sdb = dbmod.SessionLocal()
sdb.add(Department(name="信息科", sort=0, active=True))
sdb.add(Staff(name="大杨", dept="信息科", role="handler", active=True))
sdb.add(User(username="rev", display_name="审查", password_hash=hash_password("rev123"),
             role="admin", active=True))
doc = IncomingDoc(doc_no="测〔2026〕9号", title="改名验证用事件", secrecy="内部", urgency="普通",
                  source_org="信息科", received_date=date.today())
sdb.add(doc)
sdb.flush()
task = Task(code="RW-2026-9009", title="改名验证用任务", dept="信息科", owner="大杨",
            status="doing", doc_id=doc.id, issue_date=date.today())
sdb.add(task)
sdb.commit()
DOC_ID, TASK_ID = doc.id, task.id
sdb.close()

OLD = "来文"
NEW = "事件"

c = TestClient(main_mod.app)
r = c.post("/login", data={"username": "rev", "password": "rev123", "next": ""},
           follow_redirects=False)
check("登录成功（便于访问受保护页面）",
      r.status_code == 303 and "err=" not in str(r.headers.get("location", "")),
      r.headers.get("location"))

# ================================================================ 1. 页面渲染

section("页面渲染与文案")
PAGES = {
    "/docs": "事件登记页",
    "/": "任务台账",
    "/archive": "档案库",
    "/admin": "后台首页",
    "/admin/dicts": "后台字典页",
    "/admin/system": "后台系统页",
    "/admin/types": "后台任务类型页",
    f"/docs/{DOC_ID}": "事件详情页",
    f"/tasks/{TASK_ID}": "任务详情页",
    "/defs": "周期定义页",
    "/print/list": "打印中心",
    "/docs/new": "新增事件表单页",
}

html_cache: dict[str, str] = {}
for path, label in PAGES.items():
    resp = c.get(path, follow_redirects=False)
    html_cache[path] = resp.text if resp.status_code == 200 else ""
    check(f"{label} 正常渲染（{path}）", resp.status_code == 200, f"status={resp.status_code}")

# /admin/system 例外：这一页会渲染 _VERSION.txt 里的**历史更新说明**（发布过哪版、改了什么），
# 那是发布记录不是界面文案，历史版本里写过的「来文」不回溯改，所以这页不参与零残留断言。
SKIP_RESIDUE = {"/admin/system"}
for path, label in PAGES.items():
    if path in SKIP_RESIDUE:
        continue
    check(f"{label} 已无「{OLD}」字样", OLD not in html_cache.get(path, ""), path)

# 这些页面本来就该出现「事件登记」这个词
SHOW_NEW = {"/docs", "/", "/archive", "/admin", "/admin/dicts", "/admin/system"}
for path in SHOW_NEW:
    check(f"{PAGES[path]} 出现「{NEW}登记」", f"{NEW}登记" in html_cache.get(path, ""), path)

# ================================================================ 2. 静态残留检查

section("全站静态残留")

def scan(paths, exts):
    hits = []
    for root in paths:
        for f in root.rglob("*") if root.is_dir() else [root]:
            if not f.is_file() or f.suffix not in exts:
                continue
            if "__pycache__" in f.parts:
                continue
            try:
                txt = f.read_text(encoding="utf-8")
            except Exception:
                continue
            for i, line in enumerate(txt.splitlines(), 1):
                if OLD in line:
                    hits.append(f"{f.relative_to(ROOT)}:{i}")
    return hits

ui_hits = scan([ROOT / "templates", ROOT / "static"], {".html", ".js", ".css"})
check("模板 / 前端资源零残留", not ui_hits, "; ".join(ui_hits[:8]))

readme_hits = scan([ROOT / "README.md"], {".md"})
check("README 零残留", not readme_hits, "; ".join(readme_hits[:8]))

app_hits = scan([ROOT / "app"], {".py"})
# 唯一允许保留的：archive.py 里清理旧索引文件的兼容分支（固定旧文件名，必须原样写死）
allowed = [h for h in app_hits if h.startswith("app\\services\\archive.py") or h.startswith("app/services/archive.py")]
check("app/ 仅保留一段旧文件名兼容分支", len(app_hits) == len(allowed) and len(app_hits) <= 3,
      f"hits={app_hits}")

# ================================================================ 3. 档案目录索引改名

section("档案目录索引文件")

from app.services import archive as arc  # noqa: E402

# 存档服务的路径常量同样切到临时目录（doc_dir 读的是模块级 ARCHIVE_DIR）
arc.ARCHIVE_DIR = ARCHIVE
arc.DOC_ARCHIVE_SUBDIR = "docs"
arc.TASK_ARCHIVE_SUBDIR = "tasks"

s2 = dbmod.SessionLocal()
doc2 = s2.get(IncomingDoc, DOC_ID)
d = arc.doc_dir(doc2)
d.mkdir(parents=True, exist_ok=True)
old_index = d / "_来文档案目录.txt"          # 模拟改名前留下的旧索引
old_index.write_text("旧版索引", encoding="utf-8")

arc.write_doc_index(s2, doc2)
new_index = d / "_事件档案目录.txt"
check("索引文件改为 _事件档案目录.txt", new_index.is_file(), str(new_index))
check("同名目录里的旧索引已被清理", not old_index.exists(), str(old_index))
body = new_index.read_text(encoding="utf-8")
check("索引正文已改成「事件」措辞", "事件标题" in body and "事件单位" in body and OLD not in body,
      body.splitlines()[3] if body else "")
check("索引仍写在临时目录里（没碰正式 data/archive）",
      str(new_index).startswith(str(TMP)), str(new_index))
s2.close()

# ================================================================ 汇总

ok_n = sum(1 for _, ok, _ in RESULTS if ok)
fail = [n for n, ok, _ in RESULTS if not ok]
log("\n" + "=" * 60)
log(f"合计 {len(RESULTS)} 项断言，通过 {ok_n}，失败 {len(RESULTS) - ok_n}")
if fail:
    log("失败项：" + "; ".join(fail))
log("=" * 60)

import shutil  # noqa: E402

shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if fail else 0)
