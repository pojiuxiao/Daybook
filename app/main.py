"""任务管理系统 —— 应用入口。

独立部署：不依赖任何外部系统，SQLite 单文件随程序走。
启动：python -m uvicorn app.main:app --host 0.0.0.0 --port 8020
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as _StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import joinedload
from urllib.parse import quote

from app import APP_NAME, __version__
from app.config import ARCHIVE_DIR
from app.auth import AuthRedirect, COOKIE_NAME, read_session
from app.database import SessionLocal, init_db
from app.models import PERM_CODES, Setting, User, UserPerm, normalize_perms
from app.routers import api_v1 as api_router
from app.routers import archive as archive_router
from app.routers import admin, assets as assets_router, auth as auth_router, defs, docs, issued, me as me_router, print_views, suppliers as suppliers_router, tasks
from app.services import perm_service
from app.templating import STATIC_DIR

# 2026-12-25：已按大杨要求彻底取消序列号激活功能，程序完全开放。
# 不再导入 pc_adapter / activation_core，不挂激活页、激活接口与门禁中间件。


@asynccontextmanager
async def lifespan(app: FastAPI):
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    # 启动时自动跑数据库迁移：在 init_db（建表兜底）之后演进 schema + 记录版本。
    # 不阻塞启动；失败仅打印提示，由后台「数据库迁移」卡片展示待执行项。
    try:
        from app.services import db_migrate

        res = db_migrate.run_pending()
        if res.get("error"):
            print(f"[db_migrate] 自动迁移有失败：{res['error']}")
        elif res["applied"]:
            print(f"[db_migrate] 已自动执行迁移：{', '.join(res['applied'])}")
    except Exception as e:  # noqa: BLE001
        print(f"[db_migrate] 自动迁移未执行：{e}")
    # 安全自检（R-14 / R-15，2026-12-22）：默认管理员口令未改、会话密钥未配置，
    # 启动日志里明确警告；不阻断启动（内网演示场景仍可用）。
    try:
        from app.auth import _secret, default_password_admins

        _secret()  # 未配置 SESSION_SECRET 时打印临时随机密钥警告
        db = SessionLocal()
        try:
            weak = default_password_admins(db)
        finally:
            db.close()
        if weak:
            print(
                f"[安全] 管理员账号 {', '.join(weak)} 仍在使用默认密码 "
                f"admin123，请立即登录修改为强密码（12 位以上，字母数字符号混合）。"
            )
    except Exception as e:  # noqa: BLE001
        print(f"[安全] 启动自检跳过：{e}")
    yield


app = FastAPI(
    title=APP_NAME,
    version=__version__,
    lifespan=lifespan,
    docs_url="/api-docs",  # 避开 /docs —— 该地址留给"事件登记"页面
    redoc_url=None,
    openapi_url="/api-docs/openapi.json",
)


# 依赖用「抛异常」实现 303 跳转（FastAPI 的依赖返回 Response 不会短路请求）
@app.exception_handler(AuthRedirect)
async def _auth_redirect_handler(request: Request, exc: AuthRedirect):
    return RedirectResponse(exc.location, status_code=303)


# 对外 REST API 的统一错误信封（注册在 app 层，APIRouter 不支持 exception_handler）
@app.exception_handler(api_router.ApiError)
async def _api_error_handler(request: Request, exc: api_router.ApiError):
    return await api_router.api_error_handler(request, exc)


# 网页 404 友好提示：不直接吐 {"detail":"Not Found"}，给「返回主页面」按钮。
# /api/* 保持 JSON 契约不变。
@app.exception_handler(_StarletteHTTPException)
async def _friendly_http_exception_handler(request: Request, exc: _StarletteHTTPException):
    if exc.status_code != 404 or request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=getattr(exc, "headers", None),
        )
    from html import escape as _html_escape
    from pathlib import Path as _Path2

    tpl = _Path2(__file__).resolve().parent.parent / "templates" / "friendly_404.html"
    html = tpl.read_text(encoding="utf-8")
    return HTMLResponse(
        html.replace("{{TITLE}}", _html_escape("页面不存在"))
        .replace("{{MESSAGE}}", _html_escape("你访问的页面不存在或已被移除，请返回主页面重新进入。")),
        status_code=404,
    )


# 白名单：无需登录即可访问（登录页自身、登出、静态资源、健康检查）
# 安全整改 R-17（2026-12-22）：/api-docs 与 openapi.json 移出白名单——接口文档只给
# 已登录用户看，别让匿名访客一览全部接口结构。对外调用方看 docs/REST_API_v1.md 即可。
_WHITE = {"/login", "/logout", "/healthz"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """全站登录拦截 + 注入当前用户与权限集合。

    - 白名单路径直接放行（登录页要能渲染、静态资源要能加载）。
    - 未登录访问其它任何路径 → 重定向到登录页（带 next 回跳）。
    - 已登录：把用户基本信息与权限点放进 request.state，供模板与路由依赖使用；
      后台的细粒度模块权限由各路由的 require_perm 依赖再判。
    """
    from urllib.parse import quote

    path = request.url.path
    # 对外 REST API：走 Bearer 令牌鉴权（路由依赖 api_user），不适用网页会话。
    # 这里放行、不 303 跳登录页——否则程序化调用方拿到的是 HTML 重定向而非 JSON 401。
    if path.startswith("/api/v1"):
        request.state.uid = None
        request.state.user = None
        request.state.perms = set()
        request.state.modules = set()
        return await call_next(request)
    if path in _WHITE or path.startswith("/static"):
        request.state.uid = read_session(request.cookies.get(COOKIE_NAME))
        request.state.user = None
        request.state.perms = set()
        request.state.modules = set()
        return await call_next(request)

    uid = read_session(request.cookies.get(COOKIE_NAME))
    request.state.uid = uid
    request.state.user = None
    request.state.perms = set()
    request.state.modules = set()
    if uid is None:
        return RedirectResponse(f"/login?next={quote(path)}", status_code=303)

    db = SessionLocal()
    try:
        # joinedload 顺带把关联人员取出来：侧栏要显示「账号代表的那个人」，
        # 一并进行查询，避免每个请求多打一次 staffs 表。
        u = (
            db.query(User)
            .options(joinedload(User.staff))
            .filter_by(id=uid, active=True)
            .first()
        )
        if not u:
            # cookie 指向已删除/停用用户，按未登录处理
            return RedirectResponse(f"/login?next={quote(path)}", status_code=303)
        # 资产仓库科室（2026-12-05）：全院一个「管理科室」，出入库/送修/报废处置归它，
        # 其它科室只能申领、报修、报废申请。这里一次读出并写进快照，模板与路由都读快照，
        # 避免每处都去查 settings（asset_service 的权限函数也只认快照里的 is_store）。
        store_row = db.query(Setting).filter(Setting.key == "asset_store_dept").first()
        store_dept = (store_row.value if store_row else "").strip()
        request.state.user = {
            "id": u.id,
            "username": u.username,
            "display_name": u.display_name,
            "role": u.role,
            # 关联人员（2026-10-26）：有就显示人员姓名，没有就退回显示名。
            # 这里取的是快照值，模板里不再访问 ORM，session 关闭后也不会出错。
            "staff_id": u.staff_id,
            "staff_name": u.staff_name,
            "dept": u.dept,
            # 个人 UI 主题偏好（2026-11-04）：default / dark / medical，模板据此加 data-theme
            "theme": u.theme or "default",
            # 关联人员角色（handler/supervisor/admin）：严审模式据此判断"是不是科室督办人"
            "staff_role": (u.staff.role if u.staff else ""),
            # 资产仓库科室：配置的科室名 + 本人是否属于该科室（管理员另有 is_manager 兜底）
            "store_dept": store_dept,
            "is_store": bool(store_dept) and (u.dept or "").strip() == store_dept,
        }
        if u.role == "admin":
            request.state.perms = set(PERM_CODES)
        elif u.role == "privileged":
            # normalize_perms：老库残留的 depts 授权折算成 staffs，权限合并不丢权限
            request.state.perms = normalize_perms(
                p.perm for p in db.query(UserPerm).filter_by(user_id=u.id).all()
            )
        else:
            request.state.perms = set()
        # 业务模块授权（2026-12-05）：科室开没开 × 人员被点到没有，一次算清放进 state，
        # 模板 can_use() / 路由 require_module() 都读它，避免一个页面查十几次库。
        request.state.modules = perm_service.allowed_modules(db, request.state.user)
        # 后台入口闸门：普通用户禁止进入任何 /admin 路径（细粒度模块权限仍由各路由
        # 的 require_perm / require_admin 再判）。放在中间件，避免依赖 router 级依赖
        # 的短路行为差异。
        if path.startswith("/admin") and u.role == "user":
            return RedirectResponse("/", status_code=303)
    finally:
        db.close()
    return await call_next(request)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(api_router.router)   # 对外 REST API v1（Bearer 令牌，独立于网页会话）
app.include_router(tasks.home_router)   # 首页 `/` 不挂模块守卫（无权限用户落脚点）
app.include_router(tasks.router)
app.include_router(docs.router)
app.include_router(issued.router)
app.include_router(assets_router.router)
app.include_router(suppliers_router.router)
app.include_router(archive_router.router)
app.include_router(defs.router)
app.include_router(print_views.router)
app.include_router(admin.router)
app.include_router(auth_router.router)
app.include_router(me_router.router)

@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True, "app": APP_NAME, "version": __version__}
