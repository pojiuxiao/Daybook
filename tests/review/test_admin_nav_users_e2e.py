"""验证「用户与权限」入口已从概览页右侧卡并入顶部标签栏（临时库）。"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database as dbmod
import app.main as main_mod
from app.auth import hash_password
from app.models import User
from app.services import admin_service as adm
from fastapi.testclient import TestClient

TMP = Path(tempfile.mkdtemp(prefix="wb_nav_users_"))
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
s.add(User(username="boss", display_name="管理员", password_hash=hash_password("p123456"), role="admin", active=True))
s.add(User(username="priv", display_name="特权", password_hash=hash_password("p123456"), role="privileged", active=True))
s.commit()
# 给特权用户配全部后台模块权限，确保它能进后台、能看到其它标签
from app.models import UserPerm  # noqa: E402

for code in ["depts", "staffs", "dicts", "types", "system"]:
    s.add(UserPerm(user_id=s.query(User).filter_by(username="priv").one().id, perm=code))
s.commit()
s.close()

results = []


def check(name, ok, extra=""):
    results.append((name, ok, extra))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"))


def nav_labels(html):
    """取出标签栏内的按钮文字，返回 [(text, is_active)]。"""
    i = html.find('class="btn-row no-print"')
    seg = html[i : html.find("</div>", i)]
    out = []
    for chunk in seg.split("<a ")[1:]:
        text = chunk.split(">", 1)[1].split("<")[0].strip()
        out.append((text, "btn small primary" in chunk))
    return out


# ---------- 管理员 ----------
c = TestClient(main_mod.app)
c.post("/login", data={"username": "boss", "password": "p123456", "next": ""})

r = c.get("/admin")
html = r.text
labels = nav_labels(html)
names = [t for t, _ in labels]
check("概览页 200", r.status_code == 200, r.status_code)
check("标签栏含「用户与权限」", "用户与权限" in names, names)
check("标签顺序：用户与权限在末位", names and names[-1] == "用户与权限", names)
check("概览页有「概况」高亮", any(t == "概况" and a for t, a in labels), labels)
check("右侧「系统管理」卡片已移除", "系统管理" not in html)
check("概览页不再有旧的系统管理说明", "建号并关联人员、设角色" not in html)
check("快捷入口卡仍在", "快捷入口" in html)
check("存储占用/最近备份仍在", "存储占用" in html and "最近备份" in html)

r = c.get("/admin/users")
uh = r.text
ulabels = nav_labels(uh)
check("用户页 200", r.status_code == 200, r.status_code)
check("用户页标签栏含「用户与权限」", "用户与权限" in [t for t, _ in ulabels], ulabels)
check("用户页「用户与权限」标签高亮", any(t == "用户与权限" and a for t, a in ulabels), ulabels)
check("用户页其它标签不高亮", sum(1 for _, a in ulabels if a) == 1, ulabels)

# 每个后台页都能切到用户页
for path in ["/admin/depts", "/admin/staffs", "/admin/dicts", "/admin/types", "/admin/system", "/admin/oplogs"]:
    h = c.get(path).text
    check(f"{path} 标签栏有用户入口", 'href="/admin/users"' in h)

# ---------- 特权用户 ----------
c2 = TestClient(main_mod.app)
c2.post("/login", data={"username": "priv", "password": "p123456", "next": ""})
h2 = c2.get("/admin").text
check("特权用户看不到「用户与权限」标签", 'href="/admin/users"' not in h2)
check("特权用户后台仍 200", "后台管理" in h2)

bad = [n for n, ok, _ in results if not ok]
print(f"\n合计 {len(results)} 项，通过 {len(results) - len(bad)}，失败 {len(bad)}")
if bad:
    print("失败项：", bad)
sys.exit(1 if bad else 0)
