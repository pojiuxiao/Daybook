"""「从发文导入」并入「新增事件」+ 拆解时限校验恢复 端到端验证（2026-12-06）。

安全约定：全程临时库 + 临时档案目录，不碰正式 data/，不碰 8020。

覆盖：
1. /docs/new 顶部有「从待接收发文带入」选择器，且页面已无「来文」字样
2. 选一条发文 → 表单预填标题/文号/单位/时限/摘要
3. 提交后：生成事件、备注留来源、附件复制、发文记接收回执
4. 已接收的发文不再出现在选择器里
5. 别科室的发文不能带入（页面不预填、提交被退回且不建事件）
6. 旧入口 /docs/new/from-issued 仍可用（合并后可回退的保险）
7. 拆解时限：手填倒挂被拒；沿用事件默认时限（补登历史文）不拦

跑法：
    python tests/review/test_doc_import_merge_e2e.py
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
from datetime import date
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
import app.models as models  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.services import admin_service as adm  # noqa: E402
from app.services import archive as arc  # noqa: E402
from app.services import issued_service as isvc  # noqa: E402

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


# ================================================================ 临时环境
TMP = Path(tempfile.mkdtemp(prefix="test_doc_merge_"))
ARCHIVE = TMP / "archive"
(ARCHIVE / "docs").mkdir(parents=True)
(ARCHIVE / "tasks").mkdir(parents=True)
(ARCHIVE / "issued").mkdir(parents=True)

engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
adm.DATA_DIR = TMP
adm.DB_PATH = TMP / "t.db"
adm.ARCHIVE_DIR = ARCHIVE
arc.ARCHIVE_DIR = ARCHIVE
arc.DOC_ARCHIVE_SUBDIR = "docs"
arc.TASK_ARCHIVE_SUBDIR = "tasks"
isvc.ARCHIVE_DIR = ARCHIVE

db = dbmod.SessionLocal()

# ---- 基础数据：信息科发文，医保办收文
for dname, sort in (("信息科", 1), ("医保办", 2), ("医务科", 3)):
    db.add(models.Department(name=dname, sort=sort, active=True))
db.add(models.Staff(name="大杨", dept="信息科", role="handler", active=True))
db.add(models.Staff(name="李四", dept="医保办", role="handler", active=True))
db.add(models.User(username="admin", display_name="管理员",
                   password_hash=hash_password("pw123456"), role="admin", active=True))
db.add(models.User(username="u_yb", display_name="医保办用户",
                   password_hash=hash_password("pw123456"), role="user", staff_id=2, active=True))
db.flush()

# 模块授权：医保办开通 docs + issued，李四本人也被勾选（非督办不吃科室全量）
db.add_all([
    models.DeptModule(dept="医保办", module="docs"),
    models.DeptModule(dept="医保办", module="issued"),
    models.StaffModule(staff_id=2, module="docs"),
    models.StaffModule(staff_id=2, module="issued"),
])

# ---- 发文：信息科发给医保办，带一个真实附件
content = b"issued-file-content"
fpath = ARCHIVE / "issued" / "2026" / "issued1" / "src_通知.txt"
fpath.parent.mkdir(parents=True, exist_ok=True)
fpath.write_bytes(content)

issued = models.IssuedDoc(
    title="关于开展医保自查的通知", doc_no="闽医保〔2026〕38号",
    issuer_dept="信息科", issue_date=date(2026, 1, 5),
    deadline=date(2026, 1, 20), secrecy="内部", urgency="普通", importance="一般",
    summary="按要求开展自查自纠并上报", receive_depts="医保办",
)
db.add(issued)
db.flush()
db.add(models.IssuedFile(
    issued_id=issued.id, name="src_通知.txt",
    stored_path=fpath.relative_to(ARCHIVE).as_posix(),
    ext="txt", size=len(content), category="original", content_type="text/plain",
    checksum=hashlib.md5(content).hexdigest(),
))
db.commit()
ISSUED_ID = issued.id
db.close()

client = TestClient(main_mod.app)
r = client.post("/login", data={"username": "u_yb", "password": "pw123456"}, follow_redirects=False)
check("医保办普通用户登录", r.status_code == 303, str(r.status_code))


def loc(resp) -> str:
    return unquote(resp.headers.get("location", ""))


def q(sql_model, **kw):
    s = dbmod.SessionLocal()
    try:
        return s.query(sql_model).filter_by(**kw).first()
    finally:
        s.close()


# ================================================================ 1. 选择器
r = client.get("/docs/new")
html = r.text
check("新增事件页可打开", r.status_code == 200, str(r.status_code))
check("页面有「从待接收发文带入」", "从待接收发文带入" in html)
check("下拉里列出待接收发文", "关于开展医保自查的通知" in html)
check("页面已无「来文」字样", "来文" not in html)
check("没有发文时不显示空下拉（另起用户前先确认有选项）", 'name="issued_id"' in html)

# ================================================================ 2. 预填
r = client.get(f"/docs/new?issued_id={ISSUED_ID}")
html = r.text
check("选中发文后页面可打开", r.status_code == 200, str(r.status_code))
check("标题已预填", 'value="关于开展医保自查的通知"' in html)
check("文号已预填", 'value="闽医保〔2026〕38号"' in html)
check("单位取发文科室", 'value="信息科"' in html)
check("时限已预填", 'value="2026-01-20"' in html)
check("摘要已预填", "按要求开展自查自纠并上报" in html)
check("隐藏域带上发文 id", f'name="issued_id" value="{ISSUED_ID}"' in html)
check("提示附件会复制", "会一并复制到本事件" in html)

# ================================================================ 3. 提交导入
r = client.post(
    "/docs/new",
    data={
        "issued_id": str(ISSUED_ID),
        "title": "关于开展医保自查的通知",
        "doc_no": "闽医保〔2026〕38号",
        "source_org": "信息科",
        "received_date": "2026-01-06",
        "deadline": "2026-01-20",
        "secrecy": "内部",
        "urgency": "普通",
        "importance": "一般",
        "summary": "按要求开展自查自纠并上报",
        "remark": "",
    },
    follow_redirects=False,
)
check("导入提交后跳转事件详情", r.status_code == 303, str(r.status_code))
check("跳转带回导入提示", "已从发文带入" in loc(r), loc(r))
new_id = int(loc(r).split("/docs/")[1].split("?")[0])

s = dbmod.SessionLocal()
doc = s.get(models.IncomingDoc, new_id)
files = s.query(models.DocFile).filter_by(doc_id=new_id).all()
row = s.get(models.IssuedDoc, ISSUED_ID)
check("事件已生成", doc is not None)
check("备注记下来源", doc is not None and "自发文「关于开展医保自查的通知」导入" in (doc.remark or ""),
      (doc.remark if doc else ""))
check("附件已复制 1 个", len(files) == 1, str(len(files)))
check("复制出来的文件真的落盘", bool(files) and (ARCHIVE / files[0].stored_path).is_file())
check("附件内容一致", bool(files) and (ARCHIVE / files[0].stored_path).read_bytes() == content)
check("发文记了接收回执（医保办）", "医保办" in (row.received_depts or ""), row.received_depts)
s.close()

# ================================================================ 4. 不再重复出现
r = client.get("/docs/new")
check("已接收的发文不再出现在选择器", "关于开展医保自查的通知" not in r.text)

# ================================================================ 5. 别科室不能带入
s = dbmod.SessionLocal()
other = models.IssuedDoc(
    title="只发医务科的文件", doc_no="X〔2026〕1号", issuer_dept="信息科",
    issue_date=date(2026, 1, 5), deadline=date(2026, 1, 20),
    secrecy="内部", urgency="普通", importance="一般", receive_depts="医务科",
)
s.add(other)
s.commit()
OTHER_ID = other.id
before = s.query(models.IncomingDoc).count()
s.close()

r = client.get(f"/docs/new?issued_id={OTHER_ID}")
check("别科室的发文不预填", "只发医务科的文件" not in r.text)
r = client.post(
    "/docs/new",
    data={"issued_id": str(OTHER_ID), "title": "越权导入", "received_date": "2026-01-06"},
    follow_redirects=False,
)
check("越权导入被退回表单", loc(r).startswith("/docs/new?err="), loc(r))
s = dbmod.SessionLocal()
check("越权导入没有建事件", s.query(models.IncomingDoc).count() == before)
s.close()

# ================================================================ 6. 旧入口保留
r = client.get("/docs/new/from-issued")
check("旧入口仍可访问（可回退保险）", r.status_code == 200, str(r.status_code))
check("旧入口标题已改口径", "从发文导入事件" in r.text)
check("旧入口也无「来文」字样", "来文" not in r.text)

# ================================================================ 7. 拆解时限
r = client.post(
    "/docs/new",
    data={"title": "补登的历史事件", "received_date": "2026-01-05", "deadline": "2026-01-10",
          "secrecy": "内部", "urgency": "普通", "importance": "一般"},
    follow_redirects=False,
)
old_doc = int(loc(r).split("/docs/")[1].split("?")[0])


def task_rows(**over) -> dict:
    base = {
        "title": ["拆解任务"],
        "dept": ["医保办"],
        "owner": ["李四"],
        "due": [""],
        "priority": ["mid"],
        "deliverable": [""],
        "type_id": [""],
    }
    base.update(over)
    return base


r = client.post(f"/docs/{old_doc}/tasks", data=task_rows(due=["2026-01-01"]),
                follow_redirects=False)
check("手填时限早于收文日期 → 拒绝", "早于" in loc(r), loc(r))
s = dbmod.SessionLocal()
check("被拒时一条任务都没建", s.query(models.Task).filter_by(doc_id=old_doc).count() == 0)
s.close()

r = client.post(f"/docs/{old_doc}/tasks", data=task_rows(due=["2026-01-10"]),
                follow_redirects=False)
s = dbmod.SessionLocal()
check("沿用事件默认时限（补登历史文）→ 放行",
      s.query(models.Task).filter_by(doc_id=old_doc).count() == 1)
s.close()

# ================================================================ 汇总
ok_n = sum(1 for ok, _, _ in RESULTS if ok)
fail = [n for ok, n, _ in RESULTS if not ok]
print("\n" + "=" * 60)
print(f"合计 {len(RESULTS)} 项断言，通过 {ok_n}，失败 {len(RESULTS) - ok_n}")
if fail:
    print("失败项：" + "; ".join(fail))
print("=" * 60)

shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if fail else 0)
