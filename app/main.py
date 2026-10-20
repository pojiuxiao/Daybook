"""任务管理系统 —— 应用入口。

独立部署：不依赖任何外部系统，SQLite 单文件随程序走。
启动：python -m uvicorn app.main:app --host 0.0.0.0 --port 8020
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from urllib.parse import quote

from app import APP_NAME, __version__
from app.config import ARCHIVE_DIR
from app.auth import AuthRedirect, COOKIE_NAME, read_session
from app.database import SessionLocal, init_db
from app.models import PERM_CODES, User, UserPerm
from app.routers import archive as archive_router
from app.routers import admin, auth as auth_router, defs, docs, print_views, tasks
from app.templating import STATIC_DIR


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


# 白名单：无需登录即可访问（登录页自身、登出、静态资源、健康检查、接口文档）
_WHITE = {"/login", "/logout", "/healthz", "/api-docs", "/api-docs/openapi.json"}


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
    if path in _WHITE or path.startswith("/static"):
        request.state.uid = read_session(request.cookies.get(COOKIE_NAME))
        request.state.user = None
        request.state.perms = set()
        return await call_next(request)

    uid = read_session(request.cookies.get(COOKIE_NAME))
    request.state.uid = uid
    request.state.user = None
    request.state.perms = set()
    if uid is None:
        return RedirectResponse(f"/login?next={quote(path)}", status_code=303)

    db = SessionLocal()
    try:
        u = db.query(User).filter_by(id=uid, active=True).first()
        if not u:
            # cookie 指向已删除/停用用户，按未登录处理
            return RedirectResponse(f"/login?next={quote(path)}", status_code=303)
        request.state.user = {
            "id": u.id,
            "username": u.username,
            "display_name": u.display_name,
            "role": u.role,
        }
        if u.role == "admin":
            request.state.perms = set(PERM_CODES)
        elif u.role == "privileged":
            request.state.perms = {
                p.perm for p in db.query(UserPerm).filter_by(user_id=u.id).all()
            }
        else:
            request.state.perms = set()
        # 后台入口闸门：普通用户禁止进入任何 /admin 路径（细粒度模块权限仍由各路由
        # 的 require_perm / require_admin 再判）。放在中间件，避免依赖 router 级依赖
        # 的短路行为差异。
        if path.startswith("/admin") and u.role == "user":
            return RedirectResponse("/", status_code=303)
    finally:
        db.close()
    return await call_next(request)


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(tasks.router)
app.include_router(docs.router)
app.include_router(archive_router.router)
app.include_router(defs.router)
app.include_router(print_views.router)
app.include_router(admin.router)
app.include_router(auth_router.router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True, "app": APP_NAME, "version": __version__}
