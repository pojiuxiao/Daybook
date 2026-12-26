# -*- coding: utf-8 -*-
"""取消激活功能后的「完全开放」回归测试（2026-12-25）。

验证：
1. 无任何激活门禁、激活页、激活 API；
2. 侧栏无激活入口，旧激活地址返回 404 友好页；
3. 登录与原有安全整改（/api-docs 需登录）不回退；
4. 发版/升级白名单不再包含激活组件；
5. 业务模块（任务、资产）正常开放。
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(r"D:/workspace/workbuddy/任务管理系统")
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import (  # noqa: E402
    MODULE_CODES,
    Department,
    DeptModule,
    Staff,
    StaffModule,
    Task,
    User,
)
from app.services import upgrade_service as upg  # noqa: E402

sys.path.insert(0, str(ROOT / "deploy"))
import make_release as rel_pkg  # noqa: E402
import make_update_pkg as upd_pkg  # noqa: E402

RESULTS = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    print(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra and not ok else ""))


TMP = Path(tempfile.mkdtemp(prefix="test_open_access_"))
engine = create_engine(
    "sqlite:///" + (TMP / "t.db").as_posix(), connect_args={"check_same_thread": False}
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal

db = dbmod.SessionLocal()
db.add(Department(name="信息科", active=True))
db.flush()
db.add(Staff(name="张管理", dept="信息科", role="admin", active=True))
db.flush()
sid = db.query(Staff).first().id
db.add(
    User(
        username="admin",
        display_name="张管理",
        role="admin",
        active=True,
        password_hash=hash_password("pw"),
    )
)
for m in MODULE_CODES:
    db.add(DeptModule(dept="信息科", module=m))
    db.add(StaffModule(staff_id=sid, module=m))
db.add(Task(code="RW-2026-0001", title="开放后仍可查的任务", dept="信息科", handle_dept="信息科"))
db.commit()
db.close()

anon = TestClient(main_mod.app, raise_server_exceptions=False)

# 1. 匿名访问统一跳登录，绝不跳激活页
for path in ("/", "/assets", "/tasks/1", "/activate", "/activate-deps", "/api/license/status"):
    r = anon.get(path, follow_redirects=False)
    loc = unquote(r.headers.get("location") or "")
    check(f"匿名 {path} 303 跳登录", r.status_code == 303 and "/login" in loc, loc)
check("匿名 /api-docs 仍 303 跳登录（R-17 不回退）",
      anon.get("/api-docs", follow_redirects=False).status_code == 303)
check("健康检查 200", anon.get("/healthz").status_code == 200)

# 2. 登录后全开放
adm = TestClient(main_mod.app, raise_server_exceptions=False)
r = adm.post("/login", data={"username": "admin", "password": "pw"}, follow_redirects=False)
check("登录成功", r.status_code == 303, str(r.status_code))
home = adm.get("/")
check("首页 200", home.status_code == 200, str(home.status_code))
check("侧栏无「序列号查询」文字", "序列号查询" not in home.text)
check("侧栏无 /activate 链接", 'href="/activate"' not in home.text)
check("任务台账仍可见", "开放后仍可查的任务" in home.text or "任务台账" in home.text)
check("资产管理直接可用", adm.get("/assets").status_code == 200)

# 3. 旧激活地址全部 404
for path in ("/activate", "/activate-deps", "/api/license/status", "/api/license/qr"):
    rr = adm.get(path, follow_redirects=False)
    check(f"已登录访问 {path} 返回 404", rr.status_code == 404, str(rr.status_code))
rr = adm.post("/api/license/activate", json={"code": "anything"}, follow_redirects=False)
check("激活接口 POST 返回 404", rr.status_code == 404, str(rr.status_code))
rr404 = adm.get("/no-such-page")
check("404 友好页正常渲染", rr404.status_code == 404 and "返回主页面" in rr404.text)

# 4. app 层彻底无激活挂载
for attr in ("_license_cfg", "_license_ok", "_prime_license", "_make_license_enforcement",
             "_make_license_router", "_deps_router", "_deps_middleware"):
    check(f"app.main 不再持有 {attr}", not hasattr(main_mod, attr))
check("白名单无激活路径", not any("activate" in p or "license" in p for p in main_mod._WHITE))

# 5. 配置与打包白名单
cfg = json.loads((ROOT / "keys" / "P02" / "config.json").read_text(encoding="utf-8"))
check("P02 门禁配置已关闭", cfg.get("enforce") is False)
check("发版清单不含 activation_core / pc_adapter",
      "activation_core" not in rel_pkg.INCLUDE_TOP_DIRS and "pc_adapter" not in rel_pkg.INCLUDE_TOP_DIRS)
check("发版附属文件不含 keys",
      not any(p.startswith("keys/") for p in rel_pkg.INCLUDE_EXTRA_FILES))
for p in ("pc_adapter/routes.py", "activation_core/crypto.py", "keys/P02/config.json"):
    check(f"升级白名单拒绝 {p}", not upg._allowed_target(p))
cur = upd_pkg.collect_current()
check("增量比对不含激活组件",
      not any(k.startswith(("activation_core/", "pc_adapter/", "keys/")) for k in cur))
check("_VERSION.txt 不再宣称随包激活", "激活程序随包分发" not in (ROOT / "_VERSION.txt").read_text(encoding="utf-8"))

passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
print(f"\n总计 {len(RESULTS)} 项，通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
