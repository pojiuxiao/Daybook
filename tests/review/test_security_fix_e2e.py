# -*- coding: utf-8 -*-
"""安全整改回归测试（对照 reviews/安全审查报告_20261222.md，临时库，不碰正式数据）。

覆盖：
  R-13  档案库/事件路由不泄露私密事件（列表、统计、附件下载、打包、删除）
  R-14  默认管理员口令自检 default_password_admins()
  R-15  未配置 SESSION_SECRET 时不再用写死固定串，旧固定串伪造的会话被拒
  R-16  登录限速：同 IP+用户名 15 分钟内失败 5 次锁定，成功登录清零
  R-17  /api-docs 与 openapi.json 匿名不可读，登录后可读
  R-18  COOKIE_SECURE=1 时会话 Cookie 带 Secure，默认 HTTP 不带
  R-19  next 只允许站内路径，外链（http://、//、反斜杠）一律清成 /
  R-20  序列号激活页 SN / 项目名做 HTML 转义

跑法：
    python tests/review/test_security_fix_e2e.py
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from urllib.parse import unquote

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

import app.auth as auth_mod  # noqa: E402
import app.database as dbmod  # noqa: E402
import app.main as main_mod  # noqa: E402
import app.models as models  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.models import DocFile, IncomingDoc, User  # noqa: E402
from app.services import archive as archive_svc  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond, extra: str = "") -> None:
    ok = bool(cond)
    RESULTS.append((name, ok, str(extra)))
    log(("PASS  " if ok else "FAIL  ") + name + (f"  | {extra}" if extra and not ok else ""))


def section(title: str) -> None:
    log("\n--- " + title + " ---")


# ================================================================ 临时环境

TMP = Path(tempfile.mkdtemp(prefix="wb_sec_test_"))
engine = create_engine(
    "sqlite:///" + (TMP / "test.db").as_posix(),
    connect_args={"check_same_thread": False},
)
dbmod.Base.metadata.create_all(engine)
dbmod.engine = engine
dbmod.SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
main_mod.SessionLocal = dbmod.SessionLocal
ARCH = TMP / "archive"
ARCH.mkdir(parents=True, exist_ok=True)
archive_svc.ARCHIVE_DIR = ARCH
dbmod.init_db()

ADMIN_PW = "Boss@2026!"
PW = "pw12345678"


def add_user(sdb, username: str, pw: str, role: str = "privileged") -> User:
    u = User(
        username=username,
        display_name=username,
        password_hash=hash_password(pw),
        role=role,
        active=True,
    )
    sdb.add(u)
    sdb.commit()
    return u


sdb = dbmod.SessionLocal()
adm = sdb.query(User).filter_by(username="admin").first()
adm.password_hash = hash_password(ADMIN_PW)
sdb.commit()

add_user(sdb, "creator", PW)          # 私密事件登记人
add_user(sdb, "priv_other", PW)       # 有权限但不在私密名单里
add_user(sdb, "allowed", PW)          # 被指定的可见用户
add_user(sdb, "lockme", "lockpw123456", role="user")
add_user(sdb, "resetme", "resetpw123456", role="user")

priv_doc = IncomingDoc(
    doc_no="密-001", title="私密事件·机密X", source_org="保密单位",
    received_date=date.today(), created_by="creator",
    is_private=True, allowed_viewers="allowed",
)
pub_doc = IncomingDoc(
    doc_no="公-001", title="公开事件·普通X", source_org="公开单位",
    received_date=date.today(), created_by="creator",
)
sdb.add_all([priv_doc, pub_doc])
sdb.flush()
sdb.refresh(priv_doc)
sdb.refresh(pub_doc)

priv_rel = f"docs/{priv_doc.id}/secret.txt"
pub_rel = f"docs/{pub_doc.id}/public.txt"
for rel, content in ((priv_rel, "secret-content"), (pub_rel, "public-content")):
    p = ARCH / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")

priv_file = DocFile(
    doc_id=priv_doc.id, name="机密正文.txt", stored_path=priv_rel, ext=".txt",
    size=14, category="original", content_type="text/plain", uploader="creator",
)
pub_file = DocFile(
    doc_id=pub_doc.id, name="公开正文.txt", stored_path=pub_rel, ext=".txt",
    size=14, category="original", content_type="text/plain", uploader="creator",
)
sdb.add_all([priv_file, pub_file])
sdb.commit()
priv_doc_id, pub_doc_id = priv_doc.id, pub_doc.id
priv_fid, pub_fid = priv_file.id, pub_file.id
sdb.close()


def logged_in(username: str, pw: str) -> TestClient:
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": username, "password": pw, "next": ""},
               follow_redirects=False)
    assert r.status_code == 303 and str(r.headers.get("location", "")) == "/", (
        r.status_code, r.headers.get("location"), r.text[:200])
    return c


# ================================================================ R-13 档案库

section("R-13 档案库不泄露私密事件（非授权用户）")
c_other = logged_in("priv_other", PW)
r = c_other.get("/archive")
check("A1 非授权者档案库 200", r.status_code == 200, r.status_code)
check("A2 列表不出现私密事件", "私密事件·机密X" not in r.text)
check("A3 列表出现公开事件", "公开事件·普通X" in r.text)
check("A4 统计只算可见文件（1 个）", "全库共 1 个存档文件" in r.text)
r = c_other.get(f"/archive/{priv_fid}", follow_redirects=False)
check("A5 非授权者下载私密附件被拒(303)",
      r.status_code == 303 and "secret-content" not in r.text, r.status_code)
check("A6 被拒带 err 提示", "err=" in unquote(str(r.headers.get("location", ""))))
r = c_other.get(f"/archive/{pub_fid}", follow_redirects=False)
check("A7 公开附件正常下载", r.status_code == 200 and "public-content" in r.text)

section("R-13 私密事件合法可见者仍可正常使用")
c_allowed = logged_in("allowed", PW)
r = c_allowed.get("/archive")
check("A8 指定可见者在档案库能看到私密事件", "私密事件·机密X" in r.text)
r = c_allowed.get(f"/archive/{priv_fid}", follow_redirects=False)
check("A9 指定可见者可下载私密附件",
      r.status_code == 200 and "secret-content" in r.text)
c_creator = logged_in("creator", PW)
r = c_creator.get(f"/archive/{priv_fid}", follow_redirects=False)
check("A10 登记人本人可下载私密附件",
      r.status_code == 200 and "secret-content" in r.text)
c_admin = logged_in("admin", ADMIN_PW)
r = c_admin.get("/archive")
check("A11 管理员可见全部（含私密）",
      "私密事件·机密X" in r.text and "全库共 2 个存档文件" in r.text)

# ================================================================ R-13 事件子路由

section("R-13 同类：/docs 子路由私密可见性闸")
r = c_other.get(f"/docs/{priv_doc_id}/files/{priv_fid}", follow_redirects=False)
check("B1 非授权者经事件路由下载私密附件被拒",
      r.status_code == 303 and "secret-content" not in r.text, r.status_code)
r = c_other.get(f"/docs/{priv_doc_id}/files.zip", follow_redirects=False)
check("B2 非授权者打包下载私密事件被拒",
      r.status_code == 303 and not r.content.startswith(b"PK"), r.status_code)
r = c_other.get(f"/docs/{priv_doc_id}", follow_redirects=False)
check("B3 非授权者看私密事件详情被拒", r.status_code == 303, r.status_code)
r = c_other.post(f"/docs/{priv_doc_id}/delete", follow_redirects=False)
sdb2 = dbmod.SessionLocal()
still = sdb2.get(IncomingDoc, priv_doc_id)
sdb2.close()
check("B4 非授权者删不掉私密事件", r.status_code == 303 and still is not None)
r = c_other.post(f"/docs/{priv_doc_id}/edit", data={"title": "篡改标题"},
                 follow_redirects=False)
sdb2 = dbmod.SessionLocal()
row = sdb2.get(IncomingDoc, priv_doc_id)
sdb2.close()
check("B5 非授权者改不了私密事件", r.status_code == 303 and row.title == "私密事件·机密X")

r = c_allowed.get(f"/docs/{priv_doc_id}/files/{priv_fid}", follow_redirects=False)
check("B6 指定可见者经事件路由可下载",
      r.status_code == 200 and "secret-content" in r.text, r.status_code)
r = c_allowed.get(f"/docs/{priv_doc_id}/files.zip", follow_redirects=False)
check("B7 指定可见者可打包下载", r.status_code == 200 and r.content.startswith(b"PK"))
r = c_other.get(f"/docs/{pub_doc_id}/files/{pub_fid}", follow_redirects=False)
check("B8 公开事件附件正常下载",
      r.status_code == 200 and "public-content" in r.text)

# ================================================================ R-19 next

section("R-19 next 回跳同源校验")
c = TestClient(main_mod.app)
for bad in ("http://evil.com", "https://evil.com/x", "//evil.com", "/\\evil.com"):
    r = c.post("/login", data={"username": "priv_other", "password": PW, "next": bad},
               follow_redirects=False)
    check(f"C 外链 next 被清洗：{bad}",
          r.status_code == 303 and r.headers.get("location") == "/",
          r.headers.get("location"))
r = c.post("/login", data={"username": "priv_other", "password": PW, "next": "/docs?kw=abc"},
           follow_redirects=False)
check("C 站内 next 原样保留", r.headers.get("location") == "/docs?kw=abc",
      r.headers.get("location"))
r = c.get("/login?next=http://evil.com", follow_redirects=False)
check("C 已登录访问登录页外链 next 被清洗",
      r.status_code == 303 and r.headers.get("location") == "/",
      r.headers.get("location"))

# ================================================================ R-16 登录限速

section("R-16 登录失败限速")
c = TestClient(main_mod.app)
last = None
for _ in range(5):
    last = c.post("/login", data={"username": "lockme", "password": "wrong"},
                  follow_redirects=False)
check("D1 5 次失败提示用户名或密码错误",
      last is not None and "err=" in str(last.headers.get("location", "")),
      last.headers.get("location") if last else "")
r = c.post("/login", data={"username": "lockme", "password": "lockpw123456"},
           follow_redirects=False)
loc = unquote(str(r.headers.get("location", "")))
check("D2 第 6 次即使密码正确也被锁定", r.status_code == 303 and "次数过多" in loc, loc)
r = c.post("/login", data={"username": "resetme", "password": "resetpw123456"},
           follow_redirects=False)
check("D3 其他用户名不受影响", r.headers.get("location") == "/",
      r.headers.get("location"))

c2 = TestClient(main_mod.app)
for rnd in (1, 2):
    for _ in range(4):
        c2.post("/login", data={"username": "resetme", "password": "bad"},
                follow_redirects=False)
    r = c2.post("/login", data={"username": "resetme", "password": "resetpw123456"},
                follow_redirects=False)
    check(f"D4 成功登录清零失败计数（第 {rnd} 轮）",
          r.headers.get("location") == "/", r.headers.get("location"))

# ================================================================ R-17 api docs

section("R-17 接口文档需登录")
anon = TestClient(main_mod.app)
r = anon.get("/api-docs", follow_redirects=False)
check("E1 匿名 /api-docs 跳登录",
      r.status_code == 303 and str(r.headers.get("location", "")).startswith("/login"),
      r.status_code)
r = anon.get("/api-docs/openapi.json", follow_redirects=False)
check("E2 匿名 openapi.json 跳登录",
      r.status_code == 303 and str(r.headers.get("location", "")).startswith("/login"),
      r.status_code)
c_other = logged_in("priv_other", PW)
r = c_other.get("/api-docs/openapi.json")
check("E3 登录后可读 openapi.json",
      r.status_code == 200 and '"paths"' in r.text, r.status_code)

# ================================================================ R-14 / R-15 / R-18 / R-20

section("R-14 默认管理员口令自检")
sdb = dbmod.SessionLocal()
check("F1 强密码管理员不触发告警", auth_mod.default_password_admins(sdb) == [])
weak = User(username="weakadmin", display_name="弱口令管理员",
            password_hash=hash_password("admin123"), role="admin", active=True)
sdb.add(weak)
sdb.commit()
got = auth_mod.default_password_admins(sdb)
check("F2 默认口令管理员被点名", "weakadmin" in got, got)
sdb.delete(weak)
sdb.commit()
sdb.close()

section("R-15 会话密钥兜底")
saved_env = os.environ.pop("SESSION_SECRET", None)
try:
    auth_mod._EPHEMERAL_SECRET = None
    s1 = auth_mod._secret()
    s2 = auth_mod._secret()
    check("G1 未配置时不用固定开发口令",
          s1 != "task-system-dev-secret-change-me" and len(s1) >= 32, len(s1))
    check("G2 同进程内密钥稳定", s1 == s2)
    tok = auth_mod.make_session(7)
    check("G3 随机密钥签发的会话可验", auth_mod.read_session(tok) == 7)
    payload = auth_mod._b64url(json.dumps({"sub": 1}).encode("utf-8"))
    ts = str(int(time.time()))
    sig = auth_mod._b64url(
        hmac.new(b"task-system-dev-secret-change-me",
                 f"{payload}.{ts}".encode("utf-8"), hashlib.sha256).digest()
    )
    check("G4 旧固定串伪造的会话被拒",
          auth_mod.read_session(f"{payload}.{ts}.{sig}") is None)
finally:
    if saved_env is not None:
        os.environ["SESSION_SECRET"] = saved_env
    auth_mod._EPHEMERAL_SECRET = None

section("R-18 Cookie Secure")
os.environ["COOKIE_SECURE"] = "1"
try:
    c = TestClient(main_mod.app)
    r = c.post("/login", data={"username": "priv_other", "password": PW},
               follow_redirects=False)
    sc = r.headers.get("set-cookie", "")
    check("H1 COOKIE_SECURE=1 时 Cookie 带 Secure",
          "secure" in sc.lower() and "httponly" in sc.lower(), sc)
finally:
    os.environ.pop("COOKIE_SECURE", None)
c = TestClient(main_mod.app)
r = c.post("/login", data={"username": "priv_other", "password": PW},
           follow_redirects=False)
sc = r.headers.get("set-cookie", "")
check("H2 默认 HTTP 不加 Secure（内网仍能登录）", "secure" not in sc.lower(), sc)

section("R-20 激活页已退役（2026-12-25 完全开放）")
rr = c.get("/activate", follow_redirects=False)
check("I1 激活页 404", rr.status_code == 404, rr.status_code)
check("I2 页面不含激活表单", "查询码" not in rr.text and "激活" not in rr.text)

# ================================================================ 汇总

section("汇总")
passed = sum(1 for _, ok, _ in RESULTS if ok)
failed = len(RESULTS) - passed
log(f"\n总计 {len(RESULTS)} 项，通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
