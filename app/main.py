"""应用入口：装配中间件、静态资源、路由与统一异常处理。"""

import importlib.util
import logging
import time
from contextlib import asynccontextmanager
from urllib.parse import quote

import pymysql
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import db
from .config import (
    BASE_DIR,
    SCHEMA_FINE_PER_DAY,
    SCHEMA_MAX_RENEW,
    settings,
)
from .csrf import require_csrf
from .errors import AuthRequired, BusinessError
from .routers import ROUTERS
from .security import flash, safe_referer_path
from .templating import render

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("library")

DEFAULT_SESSION_SECRET = "dev-only-please-change-me"

# RequestValidationError 的 loc 首段是参数来源标记，不是参数名
_LOC_SOURCES = ("query", "path", "body", "header", "cookie")


def _check_config():
    """启动自检：把「配置与数据库约束/默认安全值不一致」的问题显式说出来。

    这些都是静默失败：配了不生效，或者一改就撞约束，用户只会看到
    「数据库操作失败」。启动日志里说清楚，比事后排查便宜得多。
    """
    if settings.session_secret == DEFAULT_SESSION_SECRET:
        log.warning(
            "SESSION_SECRET 仍是默认值，任何拿到源码的人都能伪造会话 Cookie；"
            "请设置环境变量 SESSION_SECRET"
        )
    if not settings.session_https_only:
        log.info("SESSION_HTTPS_ONLY=0：Cookie 未加 Secure 标记（本地 HTTP 验证属正常）")
    if settings.max_renew > SCHEMA_MAX_RENEW:
        log.warning(
            "MAX_RENEW=%s 超过数据库约束 ck_br_renew 的上限 %s，续借次数按 %s 生效",
            settings.max_renew, SCHEMA_MAX_RENEW, SCHEMA_MAX_RENEW,
        )
    if abs(settings.fine_per_day - SCHEMA_FINE_PER_DAY) > 1e-9:
        log.warning(
            "FINE_PER_DAY=%.2f 与 v_overdue 的基准 %.2f 不同："
            "逾期罚款与统计页的预计罚款按 %.2f 计算，"
            "sql/04_queries.sql 里直接查视图时仍是 %.2f",
            settings.fine_per_day, SCHEMA_FINE_PER_DAY,
            settings.fine_per_day, SCHEMA_FINE_PER_DAY,
        )


def _check_image_search():
    missing = [
        name for name in ("PIL", "torch", "transformers")
        if importlib.util.find_spec(name) is None
    ]
    if missing:
        log.warning(
            "图片检索依赖缺失（%s），文本检索与借阅不受影响；"
            "上传图片检索会提示安装依赖，请执行 pip install -r requirements-image.txt",
            "、".join(missing),
        )
        return
    try:
        exists = db.query_value(
            "SHOW TABLES LIKE 'book_image_embedding'", default=None
        )
        if not exists:
            log.warning(
                "book_image_embedding 表不存在，图片检索不可用。"
                "请运行 scripts\\init_image_search.py 与 scripts\\sync_image_embeddings.py"
            )
            return
        count = db.query_value(
            "SELECT COUNT(*) FROM book_image_embedding", default=0
        )
        if not count:
            log.warning(
                "book_image_embedding 尚无封面向量，"
                "请运行 scripts\\sync_image_embeddings.py"
            )
    except Exception as exc:
        log.warning("检查图片检索表失败：%s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _check_config()
    if db.init_pool():
        log.info("数据库连通 %s:%s/%s", settings.db_host, settings.db_port, settings.db_name)
        _check_image_search()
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
    docs_url="/api/docs" if settings.api_docs_enabled else None,
    openapi_url="/openapi.json" if settings.api_docs_enabled else None,
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    session_cookie="libsess",
    max_age=settings.session_max_age,
    same_site="lax",
    https_only=settings.session_https_only,
)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.mount("/covers", StaticFiles(directory=str(settings.covers_dir)), name="covers")

for _router in ROUTERS:
    # CSRF 校验挂在装配处而不是每个路由上：新增路由不会再漏掉一行装饰器。
    # 只对 POST/PUT/PATCH/DELETE 生效，GET 页面不受影响（见 app/csrf.py）。
    app.include_router(_router, dependencies=[Depends(require_csrf)])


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
    """表单失败后的回跳目标：只回跳本站地址，防止被拿来做开放重定向。"""
    return safe_referer_path(request, None)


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
        # loc 形如 ("query", "page") / ("path", "book_id")；跳过来源标记，只留参数名
        name = ".".join(
            str(p) for p in err.get("loc", ()) if str(p) not in _LOC_SOURCES
        )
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


# 只有「连不上数据库 / 认证失败 / 连接断开」这类错误码才算数据库不可用。
# PyMySQL 对未登记的错误码（1054 列不存在、1064 语法错误等）默认也抛
# OperationalError，若不按错误码区分，这些 SQL 错误会被误报成
# 「请确认 seekdb 已启动」的 503。
DB_UNAVAILABLE_CODES = frozenset({
    1040,  # Too many connections
    1042,  # Bad host
    1043,  # Bad handshake
    1044,  # Access denied for user to database
    1045,  # Access denied for user
    1129,  # Host blocked
    1130,  # Host not allowed
    2002,  # Can't connect to local server
    2003,  # Can't connect to server
    2006,  # Server has gone away
    2013,  # Lost connection during query
    2055,  # Lost connection at read
})


def _mysql_error_code(exc):
    args = getattr(exc, "args", None)
    return args[0] if args else None


def _db_unavailable_response(request, exc):
    log.error("数据库不可用（%s）：%s", _mysql_error_code(exc), exc)
    message = "数据库连接失败，请确认 seekdb 已启动"
    hint = "在项目根目录执行：powershell -ExecutionPolicy Bypass -File scripts\\start_db.ps1"
    if _wants_json(request):
        return JSONResponse({"ok": False, "message": message}, status_code=503)
    return render(
        request, "error.html", status_code=503, hide_back=True,
        code=503, message=message, hint=hint
    )


def _db_error_response(request, exc):
    code = _mysql_error_code(exc)
    if code in DB_UNAVAILABLE_CODES:
        return _db_unavailable_response(request, exc)
    if code in db.RETRYABLE_CODES:
        # 死锁/锁等待：事务已回滚，重试也没成功，属于瞬时冲突，不是数据问题
        log.warning("数据库并发冲突 %s：%s", code, exc)
        message = "操作冲突，请稍后重试"
        hint = "同一份数据正在被其他操作修改，请重新提交"
    else:
        log.error("SQL 执行失败（%s）：%s", code, exc, exc_info=exc)
        message = "数据库操作失败"
        hint = str(exc) if settings.debug_errors else "详细原因已记录在服务端日志"
    if _wants_json(request):
        return JSONResponse({"ok": False, "message": message}, status_code=400)
    return render(
        request, "error.html", status_code=400, hide_back=True,
        code=400, message=message, hint=hint
    )


@app.exception_handler(pymysql.err.OperationalError)
async def handle_db_operational_error(request: Request, exc: Exception):
    return _db_error_response(request, exc)


@app.exception_handler(pymysql.err.MySQLError)
async def handle_sql_error(request: Request, exc: Exception):
    return _db_error_response(request, exc)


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
        hint=f"{type(exc).__name__}: {exc}" if settings.debug_errors else None,
    )
