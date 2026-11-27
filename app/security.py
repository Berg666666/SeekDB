"""口令哈希、会话读写、一次性提示（flash）与来源页解析。"""

from urllib.parse import urlparse

import bcrypt

from .errors import BusinessError

SESSION_USER_KEY = "uid"
FLASH_KEY = "_flash"

# bcrypt 只取前 72 字节，超长会直接抛 ValueError，这里显式拦截并给出可读提示
BCRYPT_MAX_BYTES = 72


def hash_password(raw):
    data = raw.encode("utf-8")
    if len(data) > BCRYPT_MAX_BYTES:
        raise BusinessError(f"口令过长：bcrypt 最多支持 {BCRYPT_MAX_BYTES} 字节（约 24 个汉字）")
    return bcrypt.hashpw(data, bcrypt.gensalt(rounds=10)).decode()


def verify_password(raw, hashed):
    if not raw or not hashed:
        return False
    try:
        return bcrypt.checkpw(raw.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def login_session(request, user_id):
    # 先清空：防止会话固定攻击（攻击者预置的 session 不应延续到登录后）
    request.session.clear()
    request.session[SESSION_USER_KEY] = user_id
    # 会话内容变了，CSRF 令牌一并轮换（旧令牌随旧会话作废）
    from .csrf import rotate_token

    rotate_token(request)


def logout_session(request):
    request.session.clear()


def current_user_id(request):
    return request.session.get(SESSION_USER_KEY)


def flash(request, message, category="info"):
    """提示只在下一次渲染时出现一次；category 对应 Bootstrap 的 alert 样式。

    注意：不能写成 `request.session.setdefault(FLASH_KEY, []).append(...)`。
    Starlette 的 Session 只在「键不存在」时才标记 modified，
    键已存在时直接 append 不会触发写回 Cookie，提示会静默丢失
    （实测：连续两次 POST 时第二次的提示不显示）。所以这里显式赋值。
    """
    items = list(request.session.get(FLASH_KEY) or [])
    items.append({"message": message, "category": category})
    request.session[FLASH_KEY] = items


def pop_flash(request):
    return request.session.pop(FLASH_KEY, []) or []


def safe_next(url, default="/"):
    """只接受站内绝对路径，避免 ?next=//evil.com 形式的开放重定向。"""
    if not url or not url.startswith("/") or url.startswith("//"):
        return default
    return url


def safe_referer_path(request, default="/", *, allow_self=True, block=()):
    """把 Referer 解析成可安全回跳的站内路径。

    全站只有这一处实现：错误的表单 POST、维护操作、以及页面顶部「返回」键
    都走它，避免各写一份后细节分叉（漏一次就是开放重定向或死键）。

    allow_self=False  来源页等于当前页时丢弃。表单 POST 后 303 回本页，
                      referer 就是本页自己，退回原地看着像没反应。
    block             明确不接受的回跳目标（如登录页，回去等于绕圈）。
    """
    referer = request.headers.get("referer") or ""
    if not referer:
        return default
    parsed = urlparse(referer)
    if parsed.netloc not in ("", request.url.netloc):
        return default
    path = parsed.path or ""
    if not path or path in block:
        return default
    if not allow_self and path == request.url.path:
        return default
    return path + (f"?{parsed.query}" if parsed.query else "")
