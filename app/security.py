"""口令哈希、会话读写与一次性提示（flash）。"""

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
