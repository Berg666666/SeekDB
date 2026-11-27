"""CSRF 防护：会话内令牌 + 表单隐藏字段（也接受同名请求头）。

为什么还要 token，既然 Cookie 已经是 `SameSite=Lax`？
`Lax` 挡的是「跨站 POST 不带 Cookie」，但它是浏览器行为，不是我们能验证的事实：
老浏览器、被降级的策略、以及将来把站点嵌进 iframe 的改动都会让这层失效。
令牌是服务端自己能验证的东西，两者叠加才算完整。

约定：
- 令牌存在会话里（`_csrf`），登录/登出时轮换——会话固定攻击拿到的旧令牌随即失效；
- 表单提交走隐藏字段 `csrf_token`；脚本/测试用 `X-CSRF-Token` 头，二者等价；
- 只校验「会改变状态」的方法，GET/HEAD/OPTIONS 一律放行（它们不该有副作用）；
- 校验失败抛 BusinessError(403)，由统一异常处理器渲染成页面或 JSON。

这里把校验做成路由依赖（`Depends(require_csrf)`）而不是中间件：
中间件里读表单会把请求体消费掉，下游再读就是空的；依赖在端点之前执行，
Starlette 会缓存 `request.form()` 的结果，端点照常拿得到字段。
"""

import hmac
import secrets

from fastapi import Request
from markupsafe import Markup

from .errors import BusinessError

SESSION_KEY = "_csrf"
FIELD_NAME = "csrf_token"
HEADER_NAME = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def get_token(request):
    """取当前会话的令牌；没有就生成（页面渲染时顺带种下）。"""
    token = request.session.get(SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        request.session[SESSION_KEY] = token
    return token


def rotate_token(request):
    """登录/登出后换新令牌，避免旧令牌继续可用。"""
    token = secrets.token_urlsafe(32)
    request.session[SESSION_KEY] = token
    return token


def hidden_field(request):
    """模板里用 `{{ csrf_field(request) }}` 渲染隐藏字段。"""
    return Markup(
        f'<input type="hidden" name="{FIELD_NAME}" value="{get_token(request)}">'
    )


async def require_csrf(request: Request):
    """路由依赖：校验会改变状态的方法。

    作为 `APIRouter(dependencies=[Depends(require_csrf)])` 挂载，
    这样新增路由时不会因为忘记加一行装饰器而漏掉防护。
    """
    if request.method.upper() in SAFE_METHODS:
        return

    expected = request.session.get(SESSION_KEY)
    supplied = (request.headers.get(HEADER_NAME) or "").strip()
    if not supplied:
        form = await request.form()
        supplied = str(form.get(FIELD_NAME) or "").strip()

    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise BusinessError(
            "页面已过期或来源校验失败，请刷新页面后重试",
            status=403,
            hint="表单令牌与会话不匹配（页面停留过久或从别的页面复制了表单）",
        )
