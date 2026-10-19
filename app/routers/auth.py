"""登录 / 登出路由。"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth import COOKIE_NAME, MAX_AGE, get_current_user, make_session, verify_password
from app.database import SessionLocal, get_db
from app.models import User
from app.templating import templates

router = APIRouter(tags=["auth"])


@router.get("/login")
def login_page(
    request: Request, next: str = "", err: str = "", db: Session = Depends(get_db)
):
    # 已登录直接回前台
    if get_current_user(request, db) is not None:
        return RedirectResponse(next or "/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"next": next, "err": err})


@router.post("/login")
def login_post(
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form(""),
    db: Session = Depends(get_db),
):
    u = db.query(User).filter_by(username=username, active=True).first()
    if not u or not verify_password(password, u.password_hash):
        tail = "&next=" + quote(next) if next else ""
        return RedirectResponse(f"/login?err={quote('用户名或密码错误')}{tail}", status_code=303)
    resp = RedirectResponse(next or "/", status_code=303)
    resp.set_cookie(
        COOKIE_NAME, make_session(u.id), max_age=MAX_AGE, httponly=True, samesite="lax"
    )
    return resp


@router.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE_NAME)
    return resp
