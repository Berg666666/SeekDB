"""应用入口：装配中间件、静态资源、路由与统一异常处理。"""

import logging
import time
from contextlib import asynccontextmanager
from urllib.parse import quote, urlparse

import pymysql
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import db
from .config import BASE_DIR, settings
from .errors import AuthRequired, BusinessError
from .routers import ROUTERS
from .security import flash
from .templating import render

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("library")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if db.init_pool():
        log.info("数据库连通 %s:%s/%s", settings.db_host, settings.db_port, settings.db_name)
    else:
        log.warning(
            "数据库未连通，页面会提示连接失败。请先运行 "
            "powershell -ExecutionPolicy Bypass -File scripts/start_db.ps1"
        )
    yield
    db.close_pool()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    docs_url="/api/docs",
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    session_cookie="libsess",
    max_age=settings.session_max_age,
    same_site="lax",
    https_only=False,
)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.mount("/covers", StaticFiles(directory=str(settings.covers_dir)), name="covers")

for _router in ROUTERS:
    app.include_router(_router)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """浏览器会无条件请求 /favicon.ico；给它 302 到 SVG，避免每次加载都留一条 404。"""
    return RedirectResponse("/static/favicon.svg", status_code=307)


@app.middleware("http")
async def access_log(request: Request, call_next):
    started = time.perf_counter()
    response = await call_next(request)
    cost_ms = (time.perf_counter() - started) * 1000
    log.info(
        "%s %s -> %s (%.1f ms)",
        request.method,
        request.url.path,
        response.status_code,
        cost_ms,
    )
    return response


def _wants_json(request: Request):
    if request.url.path.startswith("/api") or request.url.path == "/healthz":
        return True
    return "application/json" in request.headers.get("accept", "")


def _safe_referer(request: Request):
    """只回跳本站地址，防止被拿来做开放重定向。"""
    referer = request.headers.get("referer") or ""
    if not referer:
        return None
    parsed = urlparse(referer)
    if parsed.netloc not in ("", request.url.netloc):
        return None
    if not parsed.path:
        return None
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


@app.exception_handler(AuthRequired)
async def handle_auth_required(request: Request, exc: AuthRequired):
    if _wants_json(request):
        return JSONResponse({"ok": False, "message": "未登录"}, status_code=401)
    flash(request, "请先登录后再访问", "warning")
    return RedirectResponse(
        f"/login?next={quote(exc.next_url or '/')}", status_code=303
    )


@app.exception_handler(BusinessError)
async def handle_business_error(request: Request, exc: BusinessError):
    if _wants_json(request):
        return JSONResponse(
            {"ok": False, "message": exc.message}, status_code=exc.status
        )
    if request.method == "POST":
        # 表单提交失败：回跳来源页并提示，避免用户丢失已填内容
        flash(request, exc.message, "danger")
        return RedirectResponse(_safe_referer(request) or "/", status_code=303)
    return render(
        request,
        "error.html",
        status_code=exc.status,
        hide_back=True,
        code=exc.status,
        message=exc.message,
        hint=exc.hint,
    )


@app.exception_handler(StarletteHTTPException)
async def handle_http_error(request: Request, exc: StarletteHTTPException):
    """把框架级 HTTP 错误（404/405 等）也渲染成页面。

    FastAPI 默认对 404/405 返回 `{"detail": "Not Found"}` 这类裸 JSON。
    用户手输错误地址、点旧书签、或从历史记录打开一个只剩 POST 的接口时，
    会看到一屏 JSON 而无从下手。这里统一转成错误页，并给出可读的说明与
    出路（返回/回首页）。
    """
    hints = {
        404: "这个地址不存在。可能是链接过期，或者内容已被删除。",
        405: "该地址不支持这种请求方式。如果你是直接在地址栏输入的，"
             "请从页面上的按钮/链接进入。",
        403: "没有访问该页面的权限，请确认当前账号的角色。",
    }
    message = {
        404: "页面不存在",
        405: "请求方式不被支持",
        403: "没有访问权限",
    }.get(exc.status_code, "请求无法完成")

    if _wants_json(request):
        return JSONResponse(
            {"ok": False, "message": message, "detail": str(exc.detail)},
            status_code=exc.status_code,
            headers=getattr(exc, "headers", None),
        )
    hint = hints.get(exc.status_code)
    if hint is None and exc.detail:
        hint = str(exc.detail)
    return render(
        request,
        "error.html",
        status_code=exc.status_code,
        hide_back=True,
        code=exc.status_code,
        message=message,
        hint=hint,
    )


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError):
    """参数类型错误给页面而不是裸 JSON。

    FastAPI 默认对 `?page=abc`、`?cat=x` 返回 422 的 JSON 体。这是个服务端
    渲染的站点，用户手改 URL 或点到拼错的链接时会看到一屏 JSON 而无从下手。
    这里统一转成错误页，并点名是哪个参数出了问题。
    """
    fields = []
    for err in exc.errors():
        # loc 形如 ("query", "page")；跳过来源标记，只留参数名
        name = ".".join(str(p) for p in err.get("loc", ()) if p != "query")
        if name and name not in fields:
            fields.append(name)
    message = "请求参数格式不正确"
    hint = (
        f"参数 {'、'.join(fields)} 的取值不合法，请检查链接中的数字或日期。"
        if fields else "请检查链接中的参数取值。"
    )
    if _wants_json(request):
        return JSONResponse(
            {"ok": False, "message": message, "fields": fields}, status_code=400
        )
    return render(
        request, "error.html", status_code=400, hide_back=True,
        code=400, message=message, hint=hint
    )


@app.exception_handler(pymysql.err.OperationalError)
async def handle_db_unavailable(request: Request, exc: Exception):
    log.error("数据库不可用：%s", exc)
    message = "数据库连接失败，请确认 seekdb 已启动"
    hint = "在项目根目录执行：powershell -ExecutionPolicy Bypass -File scripts\\start_db.ps1"
    if _wants_json(request):
        return JSONResponse({"ok": False, "message": message}, status_code=503)
    return render(
        request, "error.html", status_code=503, hide_back=True,
        code=503, message=message, hint=hint
    )


@app.exception_handler(pymysql.err.MySQLError)
async def handle_sql_error(request: Request, exc: Exception):
    log.exception("SQL 执行失败")
    message = "数据库操作失败"
    hint = str(exc)
    if _wants_json(request):
        return JSONResponse({"ok": False, "message": message}, status_code=400)
    return render(
        request, "error.html", status_code=400, hide_back=True,
        code=400, message=message, hint=hint
    )


@app.exception_handler(Exception)
async def handle_unexpected(request: Request, exc: Exception):
    log.exception("未处理的异常：%s %s", request.method, request.url.path)
    message = "服务器内部错误，请稍后重试"
    if _wants_json(request):
        return JSONResponse({"ok": False, "message": message}, status_code=500)
    return render(
        request,
        "error.html",
        status_code=500,
        hide_back=True,
        code=500,
        message=message,
        hint=f"{type(exc).__name__}: {exc}",
    )
