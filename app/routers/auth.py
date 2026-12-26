"""登录 / 登出路由。

安全整改（2026-12-22，对照 reviews/安全审查报告_20261222.md）：
- R-19：`next` 回跳只允许站内路径（拒绝 http://、//、反斜杠开头等外部跳转）。
- R-16：登录失败限速 —— 同一「来源 IP + 用户名」15 分钟内失败 5 次即锁定，成功即清零。
- R-18：HTTPS 部署时可给会话 Cookie 加 Secure（COOKIE_SECURE=1 强制开，
  也可由反代 X-Forwarded-Proto: https 自动识别；纯内网 HTTP 保持默认关闭以免登不上）。
"""

from __future__ import annotations

import os
import time
from collections import OrderedDict, deque
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth import COOKIE_NAME, MAX_AGE, get_current_user, make_session, verify_password
from app.database import SessionLocal, get_db
from app.models import User
from app.templating import templates

router = APIRouter(tags=["auth"])

# ---------------------------------------------------------------- 登录限速（R-16）

_LOGIN_FAIL_MAX = 5         # 窗口内允许的失败次数
_LOGIN_FAIL_WINDOW = 15 * 60  # 15 分钟

# key = "<client host>|<小写用户名>" -> 该窗口内的失败时间戳队列
_login_fails: "OrderedDict[str, deque]" = OrderedDict()


def _safe_next(nxt: str) -> str:
    """回跳地址白名单：只放行站内绝对路径（/ 开头且不是 // 或 /\\）。"""
    nxt = (nxt or "").strip()
    if not nxt.startswith("/") or nxt.startswith("//") or nxt.startswith("/\\"):
        return "/"
    if "\\" in nxt or any(ord(ch) < 32 for ch in nxt):
        return "/"
    return nxt


def _client_key(request: Request, username: str) -> str:
    host = request.client.host if request.client else "unknown"
    return f"{host}|{username.strip().lower()}"


def _prune_fails(key: str, now: float) -> deque | None:
    """返回仍在窗口内的失败队列；过期清空时把 key 一并删掉。"""
    dq = _login_fails.get(key)
    if dq is None:
        return None
    while dq and now - dq[0] > _LOGIN_FAIL_WINDOW:
        dq.popleft()
    if not dq:
        _login_fails.pop(key, None)
        return None
    return dq


def login_locked(key: str, now: float | None = None) -> bool:
    dq = _prune_fails(key, time.time() if now is None else now)
    return bool(dq) and len(dq) >= _LOGIN_FAIL_MAX


def _record_login_fail(key: str) -> None:
    now = time.time()
    dq = _prune_fails(key, now)
    if dq is None:
        dq = deque()
        _login_fails[key] = dq
        _login_fails.move_to_end(key)
        while len(_login_fails) > 1000:  # 防止被捏造用户名撑爆内存
            _login_fails.popitem(last=False)
    dq.append(now)


def _clear_login_fail(key: str) -> None:
    _login_fails.pop(key, None)


def _cookie_secure(request: Request) -> bool:
    """会话 Cookie 是否加 Secure。默认内网 HTTP 关闭；HTTPS 反代或 COOKIE_SECURE=1 时打开。"""
    forced = (os.environ.get("COOKIE_SECURE") or "").strip().lower()
    if forced in ("1", "true", "yes", "on"):
        return True
    if forced in ("0", "false", "no", "off"):
        return False
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def _fail_redirect(nxt: str, message: str) -> RedirectResponse:
    tail = "&next=" + quote(nxt) if nxt != "/" else ""
    return RedirectResponse(f"/login?err={quote(message)}{tail}", status_code=303)


@router.get("/login")
def login_page(
    request: Request, next: str = "", err: str = "", db: Session = Depends(get_db)
):
    nxt = _safe_next(next)
    # 已登录直接回前台
    if get_current_user(request, db) is not None:
        return RedirectResponse(nxt, status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"next": "" if nxt == "/" else nxt, "err": err}
    )


@router.post("/login")
def login_post(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form(""),
    db: Session = Depends(get_db),
):
    nxt = _safe_next(next)
    key = _client_key(request, username)
    if login_locked(key):
        return _fail_redirect(nxt, "登录失败次数过多，请 15 分钟后再试")

    u = db.query(User).filter_by(username=username, active=True).first()
    if not u or not verify_password(password, u.password_hash):
        _record_login_fail(key)
        return _fail_redirect(nxt, "用户名或密码错误")

    _clear_login_fail(key)
    resp = RedirectResponse(nxt, status_code=303)
    resp.set_cookie(
        COOKIE_NAME,
        make_session(u.id),
        max_age=MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
    )
    return resp


@router.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE_NAME)
    return resp
