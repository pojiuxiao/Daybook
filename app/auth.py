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
from datetime import datetime
from urllib.parse import quote

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.models import (
    PERM_ALIASES,
    PERM_CODES,
    AiToken,
    User,
    UserPerm,
    normalize_perms,
)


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

_EPHEMERAL_SECRET: str | None = None


def _secret() -> str:
    """会话签名密钥：优先取环境变量 SESSION_SECRET。

    安全整改 R-15（2026-12-22）：原来未配置时退回写死的固定串
    "task-system-dev-secret-change-me"——知道这串的人能伪造任意 uid 的会话。
    现在改为：未配置时**每次启动随机生成一把**并打印警告（重启后旧会话失效），
    生产环境请在 .env 配置固定的随机强值。
    """
    global _EPHEMERAL_SECRET
    env = (os.environ.get("SESSION_SECRET") or "").strip()
    if env:
        return env
    if _EPHEMERAL_SECRET is None:
        _EPHEMERAL_SECRET = secrets.token_urlsafe(48)
        print(
            "[auth] 警告：未配置 SESSION_SECRET，已生成本次启动的临时随机密钥，"
            "重启后所有登录会话失效；请在 .env 配置 SESSION_SECRET 后重启。"
        )
    return _EPHEMERAL_SECRET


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


# ---------------------------------------------------------------- AI 助手令牌（PAT）
#
# 设计要点：
# - 明文只在 create_ai_token 返回时显示一次，库里只存 prefix + PBKDF2 哈希；
# - prefix 是 tm_ + 7 位随机串，只用来缩小查询范围，不是秘密；
# - 令牌与登录密码互相独立（改密码不影响 MCP，撤销令牌也不影响登录）；
# - 用户停用 / 令牌撤销后，下一次 MCP 调用立刻失效（每次调用都重验）。

TOKEN_PREFIX = "tm_"


def make_ai_token() -> str:
    """生成一把新的明文令牌，形如 tm_xxxxxxxx...（约 35 字符）。"""
    return TOKEN_PREFIX + secrets.token_urlsafe(24)


def token_prefix(token: str) -> str:
    return token[:10] if token else ""


def create_ai_token(db: Session, user_id: int, name: str = "") -> tuple[AiToken, str]:
    """为指定用户生成令牌。返回 (记录, 明文)；明文仅此一次可见。"""
    u = db.get(User, user_id)
    if not u or not u.active:
        raise ValueError("用户不存在或已停用，不能生成 AI 密钥")
    token = make_ai_token()
    rec = AiToken(
        user_id=user_id,
        name=(name or "").strip()[:60],
        prefix=token_prefix(token),
        token_hash=hash_password(token),
        active=True,
    )
    db.add(rec)
    db.commit()
    return rec, token


def resolve_ai_token(db: Session, token: str, *, touch: bool = True) -> User | None:
    """校验令牌并返回所属用户；无效/撤销/用户停用一律返回 None。

    touch=True 时顺带更新 last_used_at（1 分钟内只写一次，减少与 Web 的 SQLite 争用）。
    MCP 鉴权走可写连接才传 True；只读场景传 False。
    """
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    pfx = token_prefix(token)
    for rec in db.query(AiToken).filter_by(prefix=pfx, active=True).all():
        if not verify_password(token, rec.token_hash):
            continue
        u = db.get(User, rec.user_id)
        if not u or not u.active:
            return None
        if touch and (
            not rec.last_used_at
            or (datetime.now() - rec.last_used_at).total_seconds() > 60
        ):
            rec.last_used_at = datetime.now()
            db.commit()
        return u
    return None


def revoke_ai_token(db: Session, token_id: int, *, user_id: int | None = None) -> bool:
    """撤销令牌。传 user_id 时只能撤自己的（自助页用），管理员不传可撤任意。"""
    q = db.query(AiToken).filter_by(id=token_id, active=True)
    if user_id is not None:
        q = q.filter_by(user_id=user_id)
    rec = q.first()
    if not rec:
        return False
    rec.active = False
    db.commit()
    return True


# ---------------------------------------------------------------- 权限判定

def user_perm_set(u: User, db: Session) -> set:
    """该用户实际拥有的权限点集合：admin=全部；user=空；privileged=按授权。"""
    if u.role == "admin":
        return set(PERM_CODES)
    if u.role == "user":
        return set()
    # normalize_perms：老库里的 depts 折算成 staffs，权限合并不丢授权
    return normalize_perms(p.perm for p in db.query(UserPerm).filter_by(user_id=u.id).all())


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
    # 老权限码折算（depts → staffs）：路由里万一还写着旧码，不至于直接把人挡在外面
    perm = PERM_ALIASES.get(perm, perm)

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


def require_module(module: str):
    """工厂：业务模块准入（2026-12-05）。

    判定统一走 perm_service.allowed_modules（中间件已算好放在 request.state.modules）：
    科室开通 ∩ 人员被授权；督办吃本科室全部已开通模块；管理员/特权直通。
    无权限 → 303 回首页并带 `?denied=模块码`，首页据此提示，不抛 403（内网看不懂 403）。
    """

    def dep(request: Request, db: Session = Depends(get_db)):
        u = get_current_user(request, db)
        if u is None:
            raise AuthRedirect(f"/login?next={quote(request.url.path)}")
        mods = getattr(request.state, "modules", None)
        if mods is None:
            from app.services import perm_service

            mods = perm_service.allowed_modules(db, request.state.user or u)
            request.state.modules = mods
        if module in mods:
            return u
        raise AuthRedirect(f"/?denied={module}")

    return dep


DEFAULT_ADMIN_PASSWORD = "admin123"


def default_password_admins(db: Session) -> list[str]:
    """仍在用出厂默认口令（admin123）的启用管理员用户名（启动自检 R-14 用）。"""
    out: list[str] = []
    for u in db.query(User).filter_by(role="admin", active=True).all():
        if verify_password(DEFAULT_ADMIN_PASSWORD, u.password_hash):
            out.append(u.username)
    return out


def ensure_default_admin(db: Session) -> None:
    """无用户时建默认管理员（admin / admin123），并提示首次登录后改密。"""
    if db.query(User).count() == 0:
        db.add(
            User(
                username="admin",
                password_hash=hash_password(DEFAULT_ADMIN_PASSWORD),
                display_name="系统管理员",
                role="admin",
                active=True,
            )
        )
        db.commit()
