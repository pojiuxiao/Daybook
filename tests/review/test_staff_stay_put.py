# -*- coding: utf-8 -*-
"""人员页「改完停在原位置，不弹回全部人员」（2026-10-27 大杨要求）。

临时库，不碰正式 task.db。钉死这些行为：
  1. 在「信息科」里改某人 → 保存后仍在 ?dept=信息科，右表只显示信息科的人
  2. 在「信息科」里停用某人 → 回跳带 back_dept + back_sel，定位不丢
  3. 在「信息科」里删除某人 → 回跳仍 ?dept=信息科
  4. 在「信息科」里新增某人 → 回跳仍 ?dept=信息科（新增表单的 dept 选的是新人的科室，互不影响）
  5. 带搜索 kw 时，保存后 kw 也保留
  6. back_sel 高亮被保留
"""
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, ".")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import Department, Staff, User  # noqa: E402
from app.services import admin_service as adm  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="wb_stay_test_"))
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

results = []


def check(name, ok, extra=""):
    results.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{extra}]"))


db = dbmod.SessionLocal()
db.add(User(username="boss", display_name="管理员", password_hash=hash_password("pw123456"),
            role="admin", active=True))
db.add_all([
    Department(name="信息科", sort=1, active=True),
    Department(name="医保办", sort=2, active=True),
])
db.commit()
s_zhang = Staff(name="张三", dept="信息科", role="handler", phone="139", active=True)
s_li = Staff(name="李四", dept="信息科", role="handler", active=True)
s_wang = Staff(name="王五", dept="医保办", role="handler", active=True)
db.add_all([s_zhang, s_li, s_wang])
db.commit()
ids = {s.name: s.id for s in (s_zhang, s_li, s_wang)}
db.close()

c = TestClient(main_mod.app)
r = c.post("/login", data={"username": "boss", "password": "pw123456"}, follow_redirects=False)
check("登录成功", r.status_code in (302, 303), r.status_code)


def loc_of(resp):
    return resp.headers.get("location", "")


# ---------------------------------------------------------------- 1. 保存保留科室
r = c.post(f"/admin/staffs/{ids['张三']}/update",
           data={"name": "张三改", "dept": "信息科", "role": "handler", "phone": "139",
                 "back_dept": "信息科", "back_kw": "", "back_sel": str(ids['张三'])},
           follow_redirects=False)
loc = loc_of(r)
check("改某人：303 回跳", r.status_code == 303, r.status_code)
check("改某人：回跳带 dept=信息科", ("dept=" + quote("信息科")) in loc, loc)
check("改某人：回跳带 sid 高亮", ("sid=" + str(ids['张三'])) in loc, loc)
check("改某人：回跳不带裸 /admin/staffs（无参数）", loc != "/admin/staffs", loc)

# 顺着回跳再 GET 一次，右表应只含信息科的人
r2 = c.get(loc)
h = r2.text
check("改某人：回跳后只显示信息科（张三改在）", "张三改" in h and "李四" in h and "王五" not in h,
      [x for x in ("张三改", "李四", "王五")])
check("改某人：左树信息科高亮", 'class="tree-row on' in h and "信息科" in h)

# ---------------------------------------------------------------- 2. 停用保留定位
r = c.post(f"/admin/staffs/{ids['李四']}/toggle",
           data={"back_dept": "信息科", "back_kw": "", "back_sel": str(ids['李四'])},
           follow_redirects=False)
loc = loc_of(r)
check("停用：回跳带 dept=信息科", ("dept=" + quote("信息科")) in loc, loc)
check("停用：回跳带 sid 高亮", ("sid=" + str(ids['李四'])) in loc, loc)

# ---------------------------------------------------------------- 3. 删除保留定位
r = c.post(f"/admin/staffs/{ids['王五']}/delete",
           data={"back_dept": "信息科", "back_kw": ""},
           follow_redirects=False)
loc = loc_of(r)
check("删除：回跳带 dept=信息科", ("dept=" + quote("信息科")) in loc, loc)

# ---------------------------------------------------------------- 4. 新增保留定位
r = c.post("/admin/staffs/create",
           data={"name": "新同事", "dept": "医保办", "role": "handler", "phone": "",
                 "back_dept": "信息科", "back_kw": ""},
           follow_redirects=False)
loc = loc_of(r)
check("新增：回跳带 dept=信息科（不是新人自己的科室）", ("dept=" + quote("信息科")) in loc, loc)
check("新增：回跳不带裸 /admin/staffs", loc != "/admin/staffs", loc)

# ---------------------------------------------------------------- 5. kw 保留
r = c.post(f"/admin/staffs/{ids['张三']}/update",
           data={"name": "张三改", "dept": "信息科", "role": "handler", "phone": "139",
                 "back_dept": "信息科", "back_kw": "张三", "back_sel": str(ids['张三'])},
           follow_redirects=False)
loc = loc_of(r)
check("带搜索改：回跳保留 kw=张三", ("kw=" + quote("张三")) in loc, loc)
check("带搜索改：回跳同时保留 dept 与 kw",
      ("dept=" + quote("信息科")) in loc and ("kw=" + quote("张三")) in loc, loc)

# ---------------------------------------------------------------- 6. 全部人员态：dept 为空不残留筛选
r = c.post(f"/admin/staffs/{ids['张三']}/update",
           data={"name": "张三改", "dept": "信息科", "role": "handler", "phone": "139",
                 "back_dept": "", "back_kw": "", "back_sel": ""},
           follow_redirects=False)
loc = loc_of(r)
check("全部人员态：回跳仍是 /admin/staffs 视图", loc.startswith("/admin/staffs"), loc)
check("全部人员态：回跳不含 dept/kw/sid 残留",
      not any(k in loc for k in ("dept=", "kw=", "sid=")), loc)

# ---------------------------------------------------------------- 汇总
nfail = sum(1 for _, ok in results if not ok)
print(f"\n{len(results)-nfail}/{len(results)} passed")
sys.exit(1 if nfail else 0)
