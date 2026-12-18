"""口令哈希、会话读写、一次性提示（flash）与来源页解析。"""

import hashlib
import secrets
from urllib.parse import unquote, urlparse, urlsplit

import bcrypt

from .errors import BusinessError

SESSION_USER_KEY = "uid"
SESSION_BOOT_KEY = "_boot"
SESSION_PW_KEY = "_pwv"
FLASH_KEY = "_flash"

# 进程启动标识：会话绑定到「本次运行」，应用一重启旧 Cookie 全部作废。
#
# 会话本身是签名 Cookie，不依赖服务端内存，因此默认会跨进程存活 8 小时；
# 共享电脑/演示机上重启应用后浏览器仍停在登录态，等于没做隐私隔离。
# 这里在登录时把标识一并写进会话，取会话时比对；uvicorn --reload 改代码重启
# 也算一次新启动，同样要求重新登录。
SESSION_EPOCH = secrets.token_urlsafe(16)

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


def password_fingerprint(hashed):
    """口令哈希的短指纹：写入会话，改密后旧会话立即失效。"""
    return hashlib.sha256((hashed or "").encode("utf-8")).hexdigest()[:16]


def login_session(request, user_id, password_hash):
    # 先清空：防止会话固定攻击（攻击者预置的 session 不应延续到登录后）
    request.session.clear()
    request.session[SESSION_USER_KEY] = user_id
    # 绑定本次进程：应用重启后旧的签名 Cookie 依然能验签，但没有这个标识就作废
    request.session[SESSION_BOOT_KEY] = SESSION_EPOCH
    request.session[SESSION_PW_KEY] = password_fingerprint(password_hash)
    # 会话内容变了，CSRF 令牌一并轮换（旧令牌随旧会话作废）
    from .csrf import rotate_token

    rotate_token(request)


def logout_session(request):
    request.session.clear()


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


def _has_unsafe_chars(value):
    return any(ch == "\\" or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def safe_next(url, default="/"):
    """只接受站内绝对路径，避免 ?next=//evil.com、/\\evil.com 等开放重定向。"""
    if not url or not isinstance(url, str):
        return default
    decoded = unquote(url)
    if (_has_unsafe_chars(url) or _has_unsafe_chars(decoded)
            or not url.startswith("/") or url.startswith("//")
            or decoded.startswith("//")):
        return default
    parts = urlsplit(url)
    if parts.scheme or parts.netloc or not parts.path.startswith("/"):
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
    if not path or path in block or _has_unsafe_chars(path):
        return default
    if _has_unsafe_chars(unquote(path)):
        return default
    if parsed.query and (_has_unsafe_chars(parsed.query)
                         or _has_unsafe_chars(unquote(parsed.query))):
        return default
    if not allow_self and path == request.url.path:
        return default
    return path + (f"?{parsed.query}" if parsed.query else "")
