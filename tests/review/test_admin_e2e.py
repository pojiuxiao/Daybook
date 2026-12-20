"""后台管理模块 端到端验证（灵北星审查用）。

安全约定：
- 全程使用**临时数据库与临时目录**，不碰正式库 data/task.db、不碰 data/archive、不碰 8020。
- TestClient 故意**不用** `with` 上下文，这样不会触发 lifespan，也就不会在正式库上建表。
- `reset_demo_data` 只测"确认词错误"这一条路径 —— 它内部会调用 app.seed（走正式库），
  成功路径绝不能在测试里跑。

跑法：
    python tests/review/test_admin_e2e.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import zipfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# 控制台是 GBK，中文直接 print 会乱码 —— 同步写一份 UTF-8 报告文件
_REPORT = os.environ.get("WB_REPORT", "")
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

import app.main as main_mod  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.models import (  # noqa: E402
    DictItem,
    DocFile,
    Department,
    IncomingDoc,
    Staff,
    Task,
    TaskDef,
    TaskPhase,
)
from app.services import admin_service as adm  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


# ================================================================ 准备临时环境

TMP = Path(tempfile.mkdtemp(prefix="wb_admin_test_"))
DB_FILE = TMP / "test.db"
ARCHIVE = TMP / "archive"
BACKUPS = TMP / "backups"
(ARCHIVE / "docs").mkdir(parents=True)
(ARCHIVE / "tasks").mkdir(parents=True)
BACKUPS.mkdir(parents=True)

# 把服务层里的路径常量指向临时目录（这是本测试不污染正式数据的关键）
adm.DATA_DIR = TMP
adm.DB_PATH = DB_FILE
adm.ARCHIVE_DIR = ARCHIVE
adm.DOC_ARCHIVE_SUBDIR = "docs"
adm.TASK_ARCHIVE_SUBDIR = "tasks"
adm.BACKUP_DIR = BACKUPS
adm.BACKUP_KEEP = 3

engine = create_engine("sqlite:///" + DB_FILE.as_posix(), connect_args={"check_same_thread": False})
Base.metadata.create_all(engine)
TestSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

# 新增鉴权后，中间件直接用 app.database.SessionLocal（真实库），与 get_db 覆盖无关。
# 为守住「不碰正式库」约定，把中间件用的 SessionLocal 一并切到临时库（与 test_auth_e2e 同思路）。
import app.database as _appdb  # noqa: E402

_appdb.SessionLocal = TestSession
main_mod.SessionLocal = TestSession

db = TestSession()

# 字典出厂值（不走 ensure_dict_defaults，它连的是正式库）
for kind, items in adm.DICT_DEFAULTS.items():
    for i, (label, is_default) in enumerate(items):
        db.add(DictItem(kind=kind, code=label, label=label, sort=i, is_default=is_default))

# 基础数据
db.add_all(
    [
        Department(name="信息科", sort=0, active=True),
        Department(name="医保办", sort=1, active=True),
        Department(name="已撤并科室", sort=2, active=False),
        Staff(name="大杨", dept="信息科", role="handler", phone="1234", active=True),
        Staff(name="王主任", dept="医保办", role="handler", active=True),
        Staff(name="老李", dept="医保办", role="handler", active=True),
    ]
)
db.flush()

# 业务数据：一条事件 + 一条任务（引用 信息科 / 大杨）
doc = IncomingDoc(doc_no="测〔2026〕1号", title="后台模块测试事件", secrecy="内部", urgency="普通")
db.add(doc)
db.flush()

task = Task(
    code="RW-2026-9001",
    title="测试任务",
    dept="信息科",
    owner="大杨",
    co_depts="医保办",
    status="doing",
    doc_id=doc.id,
    issue_date=date.today(),
)
db.add(task)
db.flush()
db.add(TaskPhase(task_id=task.id, seq=1, name="阶段一", owner="大杨"))
db.add(TaskDef(name="月度自查", dept="信息科", owner="大杨", period="month"))
db.flush()
db.add(
    DocFile(
        doc_id=doc.id,
        name="断链文件.pdf",
        stored_path="docs/2099/doc999/nowhere.pdf",  # 磁盘上没有 → 应被判为断链
        ext=".pdf",
        size=100,
    )
)
db.commit()

TASK_ID = task.id
DOC_ID = doc.id


# ================================================================ 1. 科室管理


def test_depts() -> None:
    section("科室管理")

    rows = adm.list_depts(db)
    names = [r["dept"].name for r in rows]
    check("科室按 sort 列出", names[:3] == ["信息科", "医保办", "已撤并科室"], names)

    info = next(r for r in rows if r["dept"].name == "信息科")
    # 按字段逐个断言（不比对整个 dict）：2026-10-26 加了 phases 计数，全量比对会无谓地挂
    check("引用统计正确（任务1/配合0/周期1/人员1）",
          info["refs"]["tasks"] == 1 and info["refs"]["defs"] == 1
          and info["refs"]["staffs"] == 1 and info["refs"]["co_depts"] == 0,
          info["refs"])

    yibao = next(r for r in rows if r["dept"].name == "医保办")
    check("配合科室被统计到", yibao["refs"]["co_depts"] == 1, yibao["refs"])

    active = adm.dept_names(db)
    check("下拉只列启用科室", active == ["信息科", "医保办"], active)

    # 新增
    d = adm.create_dept(db, "审计科")
    check("新增科室成功", d.id > 0 and d.active)
    try:
        adm.create_dept(db, "审计科")
        check("重名科室被拒绝", False)
    except adm.AdminError as e:
        check("重名科室被拒绝", True, str(e))

    # 有引用 → 不许删
    try:
        adm.delete_dept(db, info["dept"])
        check("有引用的科室禁止删除", False)
    except adm.AdminError as e:
        check("有引用的科室禁止删除", True, str(e)[:48] + "…")

    # 无引用 → 可删
    adm.delete_dept(db, d)
    check("无引用科室可删除", db.query(Department).filter(Department.name == "审计科").count() == 0)

    # 停用/启用
    # 2026-10-26 新规：科室还有在职人员时不许停用（否则人员的科室指向"已停用"的名字）
    try:
        adm.toggle_dept(db, yibao["dept"])
        blocked = False
    except adm.AdminError as e:
        blocked = "在职人员" in str(e)
    check("科室还有在职人员时拒绝停用", blocked)
    db.refresh(yibao["dept"])
    check("被拒后科室仍是启用状态", yibao["dept"].active is True)

    # 把人临时转走 → 可以停用；验完再转回来，不影响后面的人员/改名断言
    movers = db.query(Staff).filter(Staff.dept == "医保办").all()
    for p in movers:
        p.dept = "信息科"
    db.commit()
    adm.toggle_dept(db, yibao["dept"])
    check("人员转走后可停用", yibao["dept"].active is False)
    check("停用后不出现在下拉", "医保办" not in adm.dept_names(db))
    check("停用不删数据", db.query(Department).filter(Department.name == "医保办").count() == 1)
    adm.toggle_dept(db, yibao["dept"])
    check("启用后重新出现", "医保办" in adm.dept_names(db))
    for p in movers:
        p.dept = "医保办"
    db.commit()

    # 改名 + 同步历史
    dept = db.query(Department).filter(Department.name == "信息科").first()
    n = adm.update_dept(db, dept, "信息中心", sync_history=True)
    db.expire_all()
    t = db.get(Task, TASK_ID)
    s = db.query(Staff).filter(Staff.name == "大杨").first()
    check("改名同步历史任务", t.dept == "信息中心", t.dept)
    check("改名同步人员归属", s.dept == "信息中心", s.dept)
    check("返回同步条数", n >= 2, n)
    adm.update_dept(db, dept, "信息科", sync_history=True)  # 还原

    # 排序
    first, second = rows[0]["dept"], rows[1]["dept"]
    adm.move_dept(db, second, -1)
    order = [x.name for x in db.query(Department).order_by(Department.sort, Department.id).all()]
    check("上移改变顺序", order[0] == "医保办", order)
    adm.move_dept(db, second, 1)  # 还原


# ================================================================ 2. 人员管理


def test_staffs() -> None:
    section("人员管理")

    rows = adm.list_staffs(db)
    dy = next(r for r in rows if r["staff"].name == "大杨")
    check("人员引用统计（任务1/阶段1/周期1）",
          dy["refs"]["tasks"] == 1 and dy["refs"]["phases"] == 1 and dy["refs"]["defs"] == 1,
          dy["refs"])

    check("下拉只列在职人员", "老李" in adm.staff_names(db))

    s = adm.create_staff(db, "新同事", "医保办", "handler", "5678")
    check("新增人员成功", s.id > 0 and s.active)

    try:
        adm.delete_staff(db, dy["staff"])
        check("有办理痕迹的人员禁止删除", False)
    except adm.AdminError as e:
        check("有办理痕迹的人员禁止删除", True, str(e)[:48] + "…")

    adm.delete_staff(db, s)
    check("无痕迹人员可删除", db.query(Staff).filter(Staff.name == "新同事").count() == 0)

    # 停用
    laoli = db.query(Staff).filter(Staff.name == "老李").first()
    adm.toggle_staff(db, laoli)
    check("停用后不在下拉", "老李" not in adm.staff_names(db))
    check("停用后记录仍在", db.query(Staff).filter(Staff.name == "老李").count() == 1)
    adm.toggle_staff(db, laoli)

    # 改名同步
    n = adm.update_staff(db, dy["staff"], "杨工", "信息科", "handler", "1234", sync_history=True)
    db.expire_all()
    check("改名同步历史任务", db.get(Task, TASK_ID).owner == "杨工", db.get(Task, TASK_ID).owner)
    check("改名同步阶段", db.query(TaskPhase).filter(TaskPhase.owner == "杨工").count() == 1)
    adm.update_staff(db, dy["staff"], "大杨", "信息科", "handler", "1234", sync_history=True)


# ================================================================ 3. 字典


def test_dicts() -> None:
    section("字典维护")

    sec = adm.list_dict_items(db, "secrecy")
    check("密级出厂值 4 项", len(sec) == 4, [i.label for i in sec])
    check("默认项唯一", sum(1 for i in sec if i.is_default) == 1)
    check("默认项是「内部」", [i.label for i in sec if i.is_default] == ["内部"])

    item = adm.create_dict_item(db, "secrecy", "绝密", remark="测试")
    check("新增字典项成功", item.id > 0 and item.code == "绝密")

    try:
        adm.create_dict_item(db, "secrecy", "绝密")
        check("同分类重码被拒绝", False)
    except adm.AdminError as e:
        check("同分类重码被拒绝", True, str(e))

    adm.set_dict_default(db, item)
    check("设默认后旧默认被取消",
          [i.label for i in adm.list_dict_items(db, "secrecy") if i.is_default] == ["绝密"])
    adm.set_dict_default(db, next(i for i in sec if i.label == "内部"))

    # 引用校验：事件用的值不许删
    neibu = db.query(DictItem).filter(DictItem.kind == "secrecy", DictItem.code == "内部").first()
    check("字典引用计数正确", adm.dict_item_refs(db, neibu) == 1, adm.dict_item_refs(db, neibu))
    try:
        adm.delete_dict_item(db, neibu)
        check("被引用的字典值禁止删除", False)
    except adm.AdminError as e:
        check("被引用的字典值禁止删除", True, str(e)[:48] + "…")

    # 改名 + 同步历史事件
    n = adm.update_dict_item(db, item, "机密级", sync_history=True)
    check("新增项未被引用，同步 0 条", n == 0, n)

    # 改一个被引用的值，验证同步
    n2 = adm.update_dict_item(db, neibu, "内部", code="内部资料", sync_history=True)
    db.expire_all()
    check("改码同步历史事件", db.get(IncomingDoc, DOC_ID).secrecy == "内部资料",
          db.get(IncomingDoc, DOC_ID).secrecy)
    check("同步返回条数", n2 == 1, n2)
    adm.update_dict_item(db, neibu, "内部", code="内部", sync_history=True)

    # 停用 / 删除
    adm.toggle_dict_item(db, item)
    check("停用后不在启用列表", item.label not in [i.label for i in adm.list_dict_items(db, "secrecy", only_active=True)])
    adm.delete_dict_item(db, item)
    check("停用且无引用可删除", db.query(DictItem).filter(DictItem.code == "绝密").count() == 0
          and db.query(DictItem).filter(DictItem.code == "机密级").count() == 0)

    # 最后一个启用项不许删
    urg = adm.list_dict_items(db, "urgency", only_active=True)
    for i in urg[1:]:
        adm.delete_dict_item(db, i)
    try:
        adm.delete_dict_item(db, urg[0])
        check("最后一个启用字典项禁止删除", False)
    except adm.AdminError as e:
        check("最后一个启用字典项禁止删除", True, str(e)[:40] + "…")


# ================================================================ 4. 备份


def test_backup() -> None:
    section("备份")

    (ARCHIVE / "docs" / "2026" / "doc1").mkdir(parents=True, exist_ok=True)
    (ARCHIVE / "docs" / "2026" / "doc1" / "原件.pdf").write_bytes(b"%PDF-1.4 test")
    (ARCHIVE / "tasks" / "task1").mkdir(parents=True, exist_ok=True)
    (ARCHIVE / "tasks" / "task1" / "佐证.png").write_bytes(b"\x89PNG")

    info = adm.create_backup(note="单元测试备份")
    zpath = BACKUPS / info["name"]
    check("备份文件已生成", zpath.exists() and zpath.stat().st_size > 0, info)

    # 文件名要带「备份时的版本号」（2026-12-06 大杨要求），老格式仍要认。
    # 2026-12-16：版本号里的 "." 换 "_"（文件名主体不带点，还原上传才不会被卡）
    import re as _re

    check(
        "备份文件名带版本号",
        bool(_re.match(r"^backup_\d{8}_\d{6}_v[0-9A-Za-z_\-]+\.zip$", info["name"])),
        info["name"],
    )
    check("文件名主体不含点", "." not in info["name"][:-4], info["name"])
    check("新格式备份名能过白名单", bool(adm.BACKUP_NAME_RE.match(info["name"])), info["name"])
    check("文件名里的版本=当前版本", adm.current_version().replace(".", "_") in info["name"], info["name"])
    # 历史生成的带点版本名仍要能解析（列表下载/还原兼容）
    check("兼容带点版本的历史备份名", bool(adm.BACKUP_NAME_RE.match("backup_20261216_105824_v0.15.0.zip")))
    check("兼容老格式备份名", bool(adm.BACKUP_NAME_RE.match("backup_20260101_000000.zip")))
    check("兼容带序号老格式", bool(adm.BACKUP_NAME_RE.match("backup_20260101_000000_2.zip")))
    check("拒绝穿模的版本段", not adm.BACKUP_NAME_RE.match("backup_20260101_000000_v0.13.0/../x.zip"))

    with zipfile.ZipFile(zpath) as zf:
        names = zf.namelist()
    check("zip 内含数据库快照", "task.db" in names)
    check("zip 内含备份说明", "_备份说明.txt" in names)
    check("zip 内含事件档案", any(n.startswith("archive/docs/") for n in names), names[:6])
    check("zip 内含任务佐证", any(n.startswith("archive/tasks/") for n in names))
    check("隐藏临时文件已剔除", not any("/." in n for n in names))

    with zipfile.ZipFile(zpath) as zf:
        note_txt = zf.read("_备份说明.txt").decode("utf-8")
    check("备份说明写了系统版本", "系统版本：" in note_txt, note_txt[:120])

    # 快照里的库是完整可读的
    import sqlite3
    import tempfile as _tf

    with _tf.TemporaryDirectory() as td:
        with zipfile.ZipFile(zpath) as zf:
            zf.extract("task.db", td)
        conn = sqlite3.connect(str(Path(td) / "task.db"))
        cnt = conn.execute("select count(*) from tasks").fetchone()[0]
        conn.close()
        check("快照库可打开且数据在", cnt >= 1, f"tasks={cnt}")

    check("备份列表可读", any(b["name"] == info["name"] for b in adm.list_backups()))

    # 路径穿越必须挡住
    for bad in ["../../task.db", "..\\..\\task.db", "backup_x.zip", "../backup_20260101_000000.zip"]:
        try:
            adm.backup_path(bad)
            check(f"拒绝非法备份名 {bad}", False)
        except adm.AdminError:
            check(f"拒绝非法备份名 {bad}", True)

    # 同一秒内连续备份不应互相覆盖（曾因文件名只精确到秒而静默覆盖）
    a = adm.create_backup(note="同秒A")
    b = adm.create_backup(note="同秒B")
    check("同秒备份不互相覆盖", a["name"] != b["name"], f"{a['name']} / {b['name']}")

    # 保留份数：连续快速备份时，刚生成的那份绝不能被自己的清理逻辑删掉
    for _ in range(4):
        info_n = adm.create_backup(note="轮换测试")
        if not (BACKUPS / info_n["name"]).exists():
            check("连续备份不会把自己删掉", False, f"丢了 {info_n['name']}")
            break
    else:
        check("连续备份不会把自己删掉", True)
    kept = len(adm.list_backups())
    check(f"备份轮换只保留 {adm.BACKUP_KEEP} 份", kept == adm.BACKUP_KEEP, f"实存 {kept}")

    # 删除
    first = adm.list_backups()[0]["name"]
    adm.delete_backup(first)
    check("删除备份成功", not (BACKUPS / first).exists())


# ================================================================ 5. 统计与体检


def test_stats_and_health() -> None:
    section("统计与档案体检")

    ov = adm.data_overview(db)
    check("数据概况计数正确",
          ov["docs"] == 1 and ov["tasks"] == 1 and ov["depts"] == 3 and ov["staffs"] == 3,
          ov)

    st = adm.storage_stats()
    check("存储统计能读到库体积", st["db_size"] > 0, st["db_size_human"])
    check("存储统计能读到档案体积", st["archive"]["files"] >= 2, st["archive"])
    check("磁盘剩余已计算", st["disk_free_human"] not in ("", None), st["disk_free_human"])

    h = adm.archive_health(db)
    check("体检发现断链文件", h["missing_count"] == 1, h["missing"])
    check("体检发现孤儿文件", h["orphan_count"] == 2, h["orphan"])

    # 系统自动生成的目录说明（_ 前缀）不能被当成孤儿 —— 否则"清理孤儿"会删掉用户档案
    (ARCHIVE / "docs" / "2026" / "doc1" / "_事件档案目录.txt").write_text("目录说明", encoding="utf-8")
    (ARCHIVE / "tasks" / "task1" / "_任务佐证目录.txt").write_text("目录说明", encoding="utf-8")
    h_gen = adm.archive_health(db)
    check("系统目录说明不计入孤儿", h_gen["orphan_count"] == 2, h_gen["orphan"])
    check("系统目录说明单独计数", h_gen["generated"] == 2, h_gen["generated"])

    n = adm.clean_orphans(db)
    check("清理孤儿文件", n == 2, n)
    check("清理孤儿不误删目录说明",
          (ARCHIVE / "docs" / "2026" / "doc1" / "_事件档案目录.txt").exists()
          and (ARCHIVE / "tasks" / "task1" / "_任务佐证目录.txt").exists())
    h2 = adm.archive_health(db)
    check("清理后孤儿为 0", h2["orphan_count"] == 0)
    check("清理不影响断链判定", h2["missing_count"] == 1)
    check("清理后磁盘文件也没了", not (ARCHIVE / "docs" / "2026" / "doc1" / "原件.pdf").exists())

    # 保险：清理不会动 archive 之外的路径
    outsider = TMP / "outside.txt"
    outsider.write_text("keep me", encoding="utf-8")
    adm.clean_orphans(db)
    check("清理不会越界删除 archive 外文件", outsider.exists())


# ================================================================ 6. 危险操作


def test_wipe() -> None:
    section("危险操作：清空业务数据")

    c = adm.wipe_business_data(db, remove_files=True)
    check("返回删除计数", c["docs"] == 1 and c["tasks"] == 1, c)
    check("事件已清空", db.query(IncomingDoc).count() == 0)
    check("任务已清空", db.query(Task).count() == 0)
    check("办理记录已清空", db.query(TaskDef).count() == 0)
    check("基础数据保留（科室）", db.query(Department).count() == 3)
    check("基础数据保留（人员）", db.query(Staff).count() == 3)
    check("基础数据保留（字典）", db.query(DictItem).count() > 0)
    check("档案目录已删", not (ARCHIVE / "docs").exists() and not (ARCHIVE / "tasks").exists())


# ================================================================ 7. 路由层（TestClient）


def test_routes() -> None:
    section("路由层（TestClient，不触发 lifespan）")

    def _get_test_db():
        s = TestSession()
        try:
            yield s
        finally:
            s.close()

    def Q(fn):
        """临时查一次库，用完立刻关会话 —— 否则 Windows 上临时库删不掉。"""
        s = TestSession()
        try:
            return fn(s)
        finally:
            s.close()

    main_mod.app.dependency_overrides[get_db] = _get_test_db
    client = TestClient(main_mod.app)  # 故意不用 with：不跑 lifespan，不动正式库

    # 全站登录：新建管理员并登录（临时库，不碰正式库）
    from app.auth import hash_password
    from app.models import User as _User

    _s = TestSession()
    if _s.query(_User).count() == 0:
        _s.add(
            _User(
                username="admin",
                display_name="管理员",
                password_hash=hash_password("admin123"),
                role="admin",
                active=True,
            )
        )
        _s.commit()
    _s.close()
    client.post(
        "/login",
        data={"username": "admin", "password": "admin123"},
        follow_redirects=False,
    )

    for path in ["/admin", "/admin/depts", "/admin/staffs", "/admin/dicts", "/admin/system"]:
        r = client.get(path)
        check(f"GET {path} → 200", r.status_code == 200, r.status_code)

    r = client.get("/admin")
    check("概况页渲染出存储与备份区块", "存储占用" in r.text and "最近备份" in r.text)

    r = client.get("/admin/depts")
    check("科室页渲染出引用与停用按钮", "被引用情况" in r.text and "停用" in r.text)

    r = client.get("/admin/dicts")
    check("字典页渲染出固定码说明", "这些为什么不让改" in r.text and "状态机封闭流转" in r.text)

    # 新增科室 → 303 并带 ok 提示
    r = client.post("/admin/depts/create", data={"name": "路由测试科"}, follow_redirects=False)
    check("POST 新增科室 → 303", r.status_code == 303, r.status_code)
    check("重定向带 ok 参数", "ok=" in r.headers.get("location", ""), r.headers.get("location"))
    check("科室确实落库", Q(lambda s: s.query(Department).filter(Department.name == "路由测试科").count()) == 1)

    # 重名 → 303 + err
    r = client.post("/admin/depts/create", data={"name": "路由测试科"}, follow_redirects=False)
    check("重名返回 err 提示", r.status_code == 303 and "err=" in r.headers.get("location", ""))

    did = Q(lambda s: s.query(Department).filter(Department.name == "路由测试科").first().id)
    r = client.post(f"/admin/depts/{did}/toggle", follow_redirects=False)
    check("停用接口 → 303", r.status_code == 303)
    check("停用状态已翻转", Q(lambda s: s.get(Department, did).active) is False)

    # 有引用科室删除 → err
    target = Q(lambda s: s.query(Department).filter(Department.name == "信息科").first().id)
    r = client.post(f"/admin/depts/{target}/delete", follow_redirects=False)
    check("有引用科室删除被拒", r.status_code == 303 and "err=" in r.headers.get("location", ""))

    # 人员接口
    r = client.post("/admin/staffs/create", data={"name": "路由测试员", "dept": "信息科", "role": "handler", "phone": ""}, follow_redirects=False)
    check("POST 新增人员 → 303", r.status_code == 303)
    sid = Q(lambda s: s.query(Staff).filter(Staff.name == "路由测试员").first().id)
    r = client.post(f"/admin/staffs/{sid}/delete", follow_redirects=False)
    check("无痕迹人员可删", r.status_code == 303 and Q(lambda s: s.get(Staff, sid)) is None)

    # 字典接口
    r = client.post("/admin/dicts/create", data={"kind": "urgency", "label": "路由测试级", "code": "", "remark": ""}, follow_redirects=False)
    check("POST 新增字典 → 303", r.status_code == 303)
    check("字典确实落库", Q(lambda s: s.query(DictItem).filter(DictItem.label == "路由测试级").count()) == 1)

    # 备份接口（路径已被 patch 到临时目录）
    r = client.post("/admin/system/backup", data={"note": "路由层备份"}, follow_redirects=False)
    check("POST 一键备份 → 303", r.status_code == 303, r.headers.get("location"))
    check("备份文件真的生成了", len(list(BACKUPS.glob("backup_*.zip"))) >= 1)

    name = adm.list_backups()[0]["name"]
    r = client.get(f"/admin/backup/{name}")
    check("下载备份 → 200 + zip MIME",
          r.status_code == 200 and "zip" in r.headers.get("content-type", ""), r.headers.get("content-type"))
    r.close()  # 不显式关闭的话 Windows 上临时目录删不掉
    r = client.get("/admin/backup/../../etc/passwd")
    check("非法备份名不返回文件", r.status_code in (303, 404), r.status_code)

    # 危险操作：确认词错误必须拦下
    r = client.post("/admin/system/wipe", data={"confirm": "清", "remove_files": "1"}, follow_redirects=False)
    check("清空：确认词错误被拦", r.status_code == 303 and "err=" in r.headers.get("location", ""))
    check("清空被拦后数据仍在", Q(lambda s: s.query(Department).count()) >= 3)

    r = client.post("/admin/system/reset-demo", data={"confirm": "重置数据"}, follow_redirects=False)
    check("重置：确认词错误被拦（成功路径不测，会动正式库）",
          r.status_code == 303 and "err=" in r.headers.get("location", ""))

    main_mod.app.dependency_overrides.clear()
    client.close()


# ================================================================ 主流程

try:
    test_depts()
    test_staffs()
    test_dicts()
    test_backup()
    test_stats_and_health()
    test_wipe()
    test_routes()
except Exception:  # 出错也要留下可读报告
    import traceback

    tb = traceback.format_exc()
    log("EXCEPTION:\n" + tb)
    RESULTS.append(("测试执行期抛出异常", False, tb.strip().splitlines()[-1] if tb else ""))
finally:
    try:
        db.close()
    except Exception:
        pass
    engine.dispose()
    # Windows 上文件句柄可能延迟释放，重试几次
    for _ in range(4):
        shutil.rmtree(TMP, ignore_errors=True)
        if not TMP.exists():
            break
        time.sleep(0.3)
    _leftover = [str(p.relative_to(TMP)) for p in TMP.rglob("*")][:10] if TMP.exists() else []

passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
log("\n" + "=" * 60)
log(f"RESULT: {passed} passed, {failed} failed, {len(RESULTS)} total")
if failed:
    log("失败项：")
    for name, ok, extra in RESULTS:
        if not ok:
            log(f"  - {name} | {extra}")
log("临时目录已清理：" + str(not TMP.exists()) + ("" if not _leftover else f"（残留 {_leftover}）"))
log("=" * 60)

if _REPORT:
    Path(_REPORT).write_text("\n".join(_report_lines), encoding="utf-8")

sys.exit(1 if failed else 0)
