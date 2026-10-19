"""认证与授权：登录会话 + 三级角色 + 后台模块权限。

设计要点：
- 会话用标准库 hmac 签名的 cookie（`tsid`），防篡改、可设过期，无需额外依赖。
- 密码用标准库 pbkdf2_hmac（sha256, 10 万次）加盐哈希，不引入第三方包。
- 中间件把当前用户基本信息与权限集合放进 `request.state`，模板可直接用。
- 路由层用 `require_perm(模块)` / `require_admin` / `require_backend` 依赖做细粒度拦截：
  依赖返回 RedirectResponse 时 FastAPI 会自动短路，路由不再执行。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.models import PERM_CODES, User, UserPerm


class AuthRedirect(Exception):
    """依赖里用「抛异常」触发 303 重定向（FastAPI 的依赖返回 Response 不会短路请求，
    必须用异常 + 异常处理器的方式实现跳转）。"""

    def __init__(self, location: str):
        self.location = location
        super().__init__(location)


COOKIE_NAME = "tsid"
MAX_AGE = 60 * 60 * 24 * 7  # 7 天


# ---------------------------------------------------------------- 会话签名
# 使用标准库 hmac 实现防篡改签名 cookie，不引入第三方依赖。
# 令牌格式： <payload_b64url>.<timestamp>.<signature_b64url>

def _secret() -> str:
    # 可用环境变量覆盖；未设置时用固定开发口令（内网系统，部署时应改环境变量）
    return os.environ.get("SESSION_SECRET") or "task-system-dev-secret-change-me"


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _sign(msg: str) -> str:
    return _b64url(
        hmac.new(_secret().encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).digest()
    )


def make_session(uid: int) -> str:
    payload = _b64url(json.dumps({"sub": uid}).encode("utf-8"))
    ts = str(int(time.time()))
    sig = _sign(f"{payload}.{ts}")
    return f"{payload}.{ts}.{sig}"


def read_session(cookie: str | None) -> int | None:
    if not cookie:
        return None
    parts = cookie.split(".")
    if len(parts) != 3:
        return None
    payload, ts, sig = parts
    if not secrets.compare_digest(_sign(f"{payload}.{ts}"), sig):
        return None
    try:
        ts_i = int(ts)
    except ValueError:
        return None
    if time.time() - ts_i > MAX_AGE:
        return None
    try:
        data = json.loads(_b64url_decode(payload))
    except Exception:
        return None
    return data.get("sub")


# ---------------------------------------------------------------- 密码哈希

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, 100_000)
    return "pbkdf2$100000$" + salt.hex() + "$" + dk.hex()


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, iters, salt, dk = stored.split("$")
        if algo != "pbkdf2":
            return False
        cand = hashlib.pbkdf2_hmac(
            "sha256", pw.encode("utf-8"), bytes.fromhex(salt), int(iters)
        )
        return secrets.compare_digest(cand, bytes.fromhex(dk))
    except Exception:
        return False


# ---------------------------------------------------------------- 权限判定

def user_perm_set(u: User, db: Session) -> set:
    """该用户实际拥有的权限点集合：admin=全部；user=空；privileged=按授权。"""
    if u.role == "admin":
        return set(PERM_CODES)
    if u.role == "user":
        return set()
    return {p.perm for p in db.query(UserPerm).filter_by(user_id=u.id).all()}


# ---------------------------------------------------------------- 依赖（路由用）

def get_current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    """从中间件注入的 uid 反查用户（精确、含权限关系）。未登录/停用返回 None。"""
    uid = getattr(request.state, "uid", None)
    if uid is None:
        return None
    u = db.get(User, uid)
    return u if (u and u.active) else None


def require_login(request: Request, db: Session = Depends(get_db)):
    u = get_current_user(request, db)
    if u is None:
        nxt = request.url.path + (("?" + request.url.query) if request.url.query else "")
        raise AuthRedirect(f"/login?next={quote(nxt)}")
    return u


def require_backend(request: Request, db: Session = Depends(get_db)):
    """能进入后台总入口的角色：管理员 + 特权用户（普通用户禁止）。"""
    u = get_current_user(request, db)
    if u is None:
        raise AuthRedirect(f"/login?next={quote(request.url.path)}")
    if u.role == "user":
        raise AuthRedirect("/")
    return u


def require_admin(request: Request, db: Session = Depends(get_db)):
    u = get_current_user(request, db)
    if u is None:
        raise AuthRedirect(f"/login?next={quote(request.url.path)}")
    if u.role != "admin":
        raise AuthRedirect("/")
    return u


def require_perm(perm: str):
    """工厂：要求当前用户拥有某后台模块权限（admin 全过；privileged 按授权；user 禁入）。"""

    def dep(request: Request, db: Session = Depends(get_db)):
        u = get_current_user(request, db)
        if u is None:
            raise AuthRedirect(f"/login?next={quote(request.url.path)}")
        if u.role == "admin":
            return u
        if u.role == "user":
            raise AuthRedirect("/")
        if perm in user_perm_set(u, db):
            return u
        raise AuthRedirect("/admin")

    return dep


def ensure_default_admin(db: Session) -> None:
    """无用户时建默认管理员（admin / admin123），并提示首次登录后改密。"""
    if db.query(User).count() == 0:
        db.add(
            User(
                username="admin",
                password_hash=hash_password("admin123"),
                display_name="系统管理员",
                role="admin",
                active=True,
            )
        )
        db.commit()
