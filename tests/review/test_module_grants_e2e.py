# -*- coding: utf-8 -*-
"""业务模块授权端到端测试（2026-12-05 建，2026-12-06 扩到全站 7 模块；临时库，不碰正式数据）。

口径：科室开通 ∩ 人员被授权；督办吃本科室已开通的全部模块；管理员/特权直通；
未关联人员的普通账号一个模块都不给。2026-12-06 起 7 个业务入口全部纳管：
tasks / docs / issued / assets / archive / defs / print。
首页 `/` 是例外：**永不 303**，无 tasks 权限时降级成「可用模块」导航页（否则会自己跳自己）。

覆盖：
1. 管理员后台能进 /admin/modules，配置页渲染两张矩阵，弹窗含 7 个模块
2. 管理员/特权账号直通所有业务模块
3. 督办：本科室开通即可进（不需要逐人点）
4. 办理人：科室开 + 本人被勾选才进得去（交集四象限）
5. 未关联人员的普通账号：全部模块禁，但首页仍可进（降级页）
6. 侧栏入口按模块显隐
7. 管理员在后台改授权后立即生效（收权/放权都测）
8. 非管理员进不了 /admin/modules
9. 全站纳管：tasks 收掉后首页降级但 200、不泄露台账；docs/archive/defs/print 均按授权拦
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

import app.config as cfg
import app.database as dbmod
import app.main as main_mod
import app.models as models
import app.services.archive as arch
import app.services.asset_service as asvc
from app.auth import hash_password

RESULTS: list[tuple[bool, str, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_module_grants_"))
engine = create_engine("sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False})
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
cfg.ARCHIVE_DIR = TMP / "archive"
arch.ARCHIVE_DIR = TMP / "archive"
asvc.ARCHIVE_DIR = TMP / "archive"

db = dbmod.SessionLocal()
# 科室
db.add_all([
    models.Department(name="信息科", sort=1, active=True),
    models.Department(name="医保办", sort=2, active=True),
])
# 人员：1 督办(信息科) / 2 办理人A(信息科) / 3 办理人B(信息科) / 4 办理人C(医保办)
db.add_all([
    models.Staff(name="李督办", dept="信息科", role="supervisor", active=True),
    models.Staff(name="王办理", dept="信息科", role="handler", active=True),
    models.Staff(name="赵办理", dept="信息科", role="handler", active=True),
    models.Staff(name="孙办理", dept="医保办", role="handler", active=True),
])
# 账号
db.add_all([
    models.User(username="admin", display_name="管理员", role="admin", active=True,
                password_hash=hash_password("pw")),
    models.User(username="priv", display_name="特权", role="privileged", active=True,
                password_hash=hash_password("pw")),
    models.User(username="sup", display_name="李督办", role="user", staff_id=1, active=True,
                password_hash=hash_password("pw")),
    models.User(username="ua", display_name="王办理", role="user", staff_id=2, active=True,
                password_hash=hash_password("pw")),
    models.User(username="ub", display_name="赵办理", role="user", staff_id=3, active=True,
                password_hash=hash_password("pw")),
    models.User(username="uc", display_name="孙办理", role="user", staff_id=4, active=True,
                password_hash=hash_password("pw")),
    # 未关联人员的普通账号
    models.User(username="unbound", display_name="没绑人员", role="user", active=True,
                password_hash=hash_password("pw")),
])
db.commit()

# 初始授权：信息科开 assets；办理人A(2) 开 assets；办理人C(4) 开 assets 但医保办没开科室
db.add_all([
    models.DeptModule(dept="信息科", module="assets"),
    models.StaffModule(staff_id=2, module="assets"),
    models.StaffModule(staff_id=4, module="assets"),
])
db.commit()
db.close()


def login(u: str) -> TestClient:
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": u, "password": "pw"}, follow_redirects=False)
    check(f"{u} 登录", r.status_code in (302, 303), str(r.status_code))
    return c


admin = login("admin")
priv = login("priv")
sup = login("sup")
ua = login("ua")
ub = login("ub")
uc = login("uc")
unbound = login("unbound")


def code(c: TestClient, path: str) -> int:
    return c.get(path, follow_redirects=False).status_code


# ---------------------------------------------------------------- 1. 后台配置页（2026-12-05 改左右栏 + 弹窗逐项保存）
r = admin.get("/admin/modules", follow_redirects=False)
check("管理员能进模块授权页", r.status_code == 200, str(r.status_code))
html = r.text
import re
check("左栏渲染科室列表", 'class="grant-dept' in html and 'data-dept="信息科"' in html)
check("右栏渲染本科室人员", "grant-staff-row" in html and "李督办" in html)
check("科室行有授权按钮", 'data-scope="dept"' in html)
check("人员行有授权按钮", 'data-scope="staff"' in html)
check("弹窗模块清单含资产/发文", "资产管理" in html and "发文登记" in html)
# 2026-12-23：侧栏第 8 项改名「外派任务」，字面「供应商管理」不再出现在页面里；
# 弹窗模块清单是 tojson（中文转 \uXXXX），改用 ASCII 模块 code 判断第 8 个模块。
check("弹窗含全站 8 个模块",
      all(lbl in html for lbl in ("任务台账", "事件登记", "发文登记", "资产管理",
                                  "档案库", "周期任务定义", "打印中心"))
      and '"suppliers"' in html and "外派任务" in html)
check("模块总数 = 8", "var TOTAL = 8" in html)
check("科室授权状态随库",
      bool(re.search(r'data-key="信息科"\s+data-title="科室：信息科"\s+data-modules="assets"', html)))
check("未授权科室按钮为空",
      bool(re.search(r'data-key="医保办"\s+data-title="科室：医保办"\s+data-modules=""', html)))
check("督办行标为按科室授权", 'data-bydept="1"' in html)
check("非管理员进不了配置页", code(ua, "/admin/modules") in (302, 303))

# ---------------------------------------------------------------- 2. 直通
check("管理员 /assets 200", code(admin, "/assets") == 200)
check("管理员 /issued 200", code(admin, "/issued") == 200)
check("特权账号 /assets 200", code(priv, "/assets") == 200)
check("特权账号 /issued 200", code(priv, "/issued") == 200)

# ---------------------------------------------------------------- 3. 督办
check("督办：科室开了资产就能进", code(sup, "/assets") == 200)
check("督办：科室没开发文进不去", code(sup, "/issued") in (302, 303))

# ---------------------------------------------------------------- 4. 办理人（交集）
check("办理人A：科室开 + 本人开 → 200", code(ua, "/assets") == 200)
check("办理人B：科室开、本人没开 → 拦", code(ub, "/assets") in (302, 303))
check("办理人C：本人开、科室没开 → 拦", code(uc, "/assets") in (302, 303))
r = ub.get("/assets", follow_redirects=False)
check("被拦会回首页并带 denied 标记", "/?denied=assets" in r.headers.get("location", ""), r.headers.get("location", ""))

# ---------------------------------------------------------------- 5. 未关联人员
check("未关联账号 /assets 被拦", code(unbound, "/assets") in (302, 303))
check("未关联账号 /issued 被拦", code(unbound, "/issued") in (302, 303))
check("未关联账号 /docs 被拦（2026-12-06 起纳管）", code(unbound, "/docs") in (302, 303))
check("未关联账号 /archive 被拦", code(unbound, "/archive") in (302, 303))
check("未关联账号 /defs 被拦", code(unbound, "/defs") in (302, 303))
check("未关联账号 /print/center 被拦", code(unbound, "/print/center") in (302, 303))
r_unbound = unbound.get("/", follow_redirects=False)
check("首页永不 303：无权限也 200", r_unbound.status_code == 200, str(r_unbound.status_code))
check("首页降级为「可用模块」", "可用模块" in r_unbound.text)
check("降级页不渲染台账筛选", "全部科室" not in r_unbound.text)
check("降级页提示未关联人员", "还未关联人员" in r_unbound.text)
check("无 tasks 权限侧栏首项叫「工作台」", ">工作台<" in r_unbound.text)

# ---------------------------------------------------------------- 6. 侧栏入口
html_ua = ua.get("/").text
html_ub = ub.get("/").text
check("有权限者侧栏有资产管理", 'href="/assets"' in html_ua)
check("无权限者侧栏无资产管理", 'href="/assets"' not in html_ub)
check("无发文权限者侧栏无发文登记", 'href="/issued"' not in html_ua)
check("无权限者直接访问被拦回首页", code(ub, "/assets/flows") in (302, 303))

# ---------------------------------------------------------------- 7. 后台改授权即时生效（逐项开关，勾上即存/取消即收）
def toggle(scope, key, module, on):
    return admin.post(
        "/admin/modules/toggle",
        data={"scope": scope, "key": str(key), "module": module, "on": "1" if on else "0"},
        follow_redirects=False,
    )


# 7.1 科室收权：信息科关掉资产 → 督办和办理人A 一起失效
r = toggle("dept", "信息科", "assets", False)
check("科室收权返回成功", r.status_code == 200 and r.json().get("ok") is True, str(r.status_code))
check("科室收权后返回空 modules", r.json().get("granted") == [], str(r.json()))
check("收回科室授权后督办进不去", code(sup, "/assets") in (302, 303))
check("收回科室授权后办理人A 也进不去", code(ua, "/assets") in (302, 303))

# 7.2 开通医保办资产 → 本来就被点过的办理人C 立刻能进
r = toggle("dept", "医保办", "assets", True)
check("开通医保办科室授权", r.json().get("ok") is True, str(r.status_code))
check("另一科室（医保办）此时可进", code(uc, "/assets") == 200)

# 7.3 信息科重新开资产，只有办理人A 被点过
toggle("dept", "信息科", "assets", True)
check("重新开通后督办能进", code(sup, "/assets") == 200)
check("重新开通后办理人A 能进", code(ua, "/assets") == 200)
check("没被点到的办理人B 仍进不去", code(ub, "/assets") in (302, 303))

# 7.4 单独收回某人的模块（督办不受影响）
r = toggle("staff", 2, "assets", False)
check("人员收权返回成功", r.json().get("ok") is True, str(r.status_code))
check("办理人A 被单人收权后进不去", code(ua, "/assets") in (302, 303))
check("督办不受人员层影响", code(sup, "/assets") == 200)
toggle("staff", 2, "assets", True)
check("重新点给办理人A 后能进", code(ua, "/assets") == 200)

# 7.5 督办/管理员不允许单独授权（吃科室）
r = toggle("staff", 1, "assets", True)
check("督办不能单独授权（400）", r.status_code == 400 and r.json().get("ok") is False, str(r.status_code))

# 7.6 发文：科室开 issued，只给办理人B
toggle("dept", "信息科", "issued", True)
toggle("staff", 3, "issued", True)
check("开通发文后督办可进 /issued", code(sup, "/issued") == 200)
check("办理人B 被点到发文后可进", code(ub, "/issued") == 200)
check("办理人A 没被点到发文仍被拦", code(ua, "/issued") in (302, 303))

# 7.7 异常入参
check("未知模块被拒", toggle("dept", "信息科", "nope", True).status_code == 400)
check("未知对象被拒", toggle("nobody", "信息科", "assets", True).status_code == 400)

# ---------------------------------------------------------------- 7.8 全站纳管（2026-12-06）
# 管理员直通 7 个入口
for _p in ("/", "/docs", "/issued", "/assets", "/archive", "/defs", "/print/center"):
    check(f"管理员直通 {_p}", code(admin, _p) == 200)

# 科室开 tasks → 督办立刻看到台账；办理人A 没被点 tasks 仍是降级页
toggle("dept", "信息科", "tasks", True)
r_sup_home = sup.get("/")
check("开 tasks 后督办首页是台账", "可用模块" not in r_sup_home.text)
r_ua_home = ua.get("/", follow_redirects=False)
check("办理人没被点 tasks 仍降级", r_ua_home.status_code == 200 and "可用模块" in r_ua_home.text)
check("降级页列出他已开通的模块", 'href="/assets"' in r_ua_home.text)

# 单点办理人A 的 tasks → 首页变台账
toggle("staff", 2, "tasks", True)
check("单点 tasks 后办理人A 能看台账", "可用模块" not in ua.get("/").text)

# 侧栏：信息科再开 archive / print，**本人也要点**（办理人吃交集），侧栏才出现
toggle("dept", "信息科", "archive", True)
toggle("dept", "信息科", "print", True)
toggle("staff", 2, "archive", True)
toggle("staff", 2, "print", True)
html_a = ua.get("/").text
check("侧栏出现档案库", 'href="/archive"' in html_a)
check("侧栏出现打印中心", 'href="/print/center"' in html_a)
check("没开 docs 侧栏无事件登记", 'href="/docs"' not in html_a)
check("有 tasks 时侧栏首项叫任务台账", ">任务台账<" in html_a)

# docs 全链路：科室开 + 本人点，两步缺一不可
toggle("dept", "信息科", "docs", True)
check("科室开 docs 后督办能进", code(sup, "/docs") == 200)
check("办理人A 没被点 docs 仍被拦", code(ua, "/docs") in (302, 303))
toggle("staff", 2, "docs", True)
check("单点 docs 后办理人A 能进", code(ua, "/docs") == 200)

# 收权即时生效
toggle("staff", 2, "tasks", False)
check("收回 tasks 后首页立刻降级", "可用模块" in ua.get("/").text)

# 复位，保证下面的库断言仍是干净列表
for _m in ("tasks", "docs", "archive", "print"):
    toggle("dept", "信息科", _m, False)
for _m in ("tasks", "docs", "archive", "print"):
    toggle("staff", 2, _m, False)

db = dbmod.SessionLocal()
check("库里 dept_modules 只剩预期行",
      sorted((m.dept, m.module) for m in db.query(models.DeptModule).all())
      == [("信息科", "assets"), ("信息科", "issued"), ("医保办", "assets")])
check("库里 staff_modules 只剩预期行",
      sorted((m.staff_id, m.module) for m in db.query(models.StaffModule).all())
      == [(2, "assets"), (3, "issued"), (4, "assets")])
db.close()

# ---------------------------------------------------------------- 汇总
print()
print("=" * 60)
ok = sum(1 for r in RESULTS if r[0])
print(f"合计 {len(RESULTS)} 项：通过 {ok}，失败 {len(RESULTS) - ok}")
for good, name, detail in RESULTS:
    if not good:
        print(f"  FAIL: {name}  {detail}")
print("=" * 60)
sys.exit(0 if ok == len(RESULTS) else 1)
