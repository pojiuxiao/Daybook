"""个人偏好接口：保存当前登录用户的 UI 主题选择。

主题值仅为展示偏好，不影响权限与数据；落库在 users.theme，下次登录自动恢复。
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from app.database import SessionLocal
from app.models import User
from app.services import ai_token_service as aits
from app.templating import templates

router = APIRouter()

VALID_THEMES = {"default", "dark", "medical", "fresh", "editorial"}


class ThemePayload(BaseModel):
    theme: str


@router.post("/me/theme")
def set_my_theme(payload: ThemePayload, req: Request):
    """保存当前用户的主题偏好；值非法或非法请求直接拒绝，绝不改他人。"""
    u = req.state.user
    if not u:
        return JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    theme = payload.theme
    if theme not in VALID_THEMES:
        return JSONResponse({"ok": False, "msg": "未知主题"}, status_code=400)
    db = SessionLocal()
    try:
        user = db.get(User, u["id"])
        if not user:
            return JSONResponse({"ok": False, "msg": "用户不存在"}, status_code=404)
        user.theme = theme
        db.commit()
    finally:
        db.close()
    return {"ok": True, "theme": theme}


# ---------------------------------------------------------------- 我的 AI 密钥


def _reveal_id(raw) -> int | None:
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


@router.get("/me/ai-tokens")
def my_ai_tokens(req: Request, ok: str = "", err: str = ""):
    """每个登录用户都能自助管理自己的 AI 密钥，看不到别人的。"""
    u = req.state.user
    if not u:
        return RedirectResponse("/login?next=/me/ai-tokens", status_code=303)
    db = SessionLocal()
    try:
        plain = aits.reveal(_reveal_id(req.query_params.get("new")))
        rows = aits.list_tokens(db, user_id=u["id"])
    finally:
        db.close()
    return templates.TemplateResponse(
        req,
        "admin/ai_tokens.html",
        {
            "nav": "",
            "rows": rows,
            "users": [],
            "plaintext": plain,
            "self_service": True,
            "ok": ok,
            "err": err,
        },
    )


@router.post("/me/ai-tokens/create")
def my_ai_token_create(req: Request, name: str = Form("")):
    u = req.state.user
    if not u:
        return RedirectResponse("/login?next=/me/ai-tokens", status_code=303)
    db = SessionLocal()
    try:
        rec = aits.issue(db, u["id"], name)
        rid = rec.id
    except ValueError as exc:
        return JSONResponse({"ok": False, "msg": str(exc)}, status_code=400)
    finally:
        db.close()
    return RedirectResponse(f"/me/ai-tokens?new={rid}", status_code=303)


@router.post("/me/ai-tokens/{tid}/revoke")
def my_ai_token_revoke(tid: int, req: Request):
    u = req.state.user
    if not u:
        return RedirectResponse("/login?next=/me/ai-tokens", status_code=303)
    db = SessionLocal()
    try:
        done = aits.revoke(db, tid, user_id=u["id"])
    finally:
        db.close()
    msg = "密钥已撤销，下一次 MCP 调用立即失效" if done else "找不到该密钥或它已被撤销"
    key = "ok" if done else "err"
    return RedirectResponse(f"/me/ai-tokens?{key}={quote(msg)}", status_code=303)
