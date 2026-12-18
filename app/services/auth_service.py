"""登录认证。

登录失败限流放在这里而不是路由层：认证是唯一的入口，
路由层将来多一个（比如 API 登录）就会漏掉。
"""

import threading
import time

from .. import db
from ..errors import BusinessError
from ..security import verify_password
from . import log_service

# 登录失败限流（按 IP + 用户名计数，另加 IP 总量限流）。
#   同一 IP 针对同一用户名 10 分钟内失败 5 次 → 锁 60 秒；
#   同一 IP 10 分钟内累计失败 20 次（跨用户名） → 锁 60 秒。
# 不按纯用户名全局锁定，避免攻击者故意输错把正常账号锁住。
# 计数器在进程内存里，单进程 uvicorn 足够；多进程部署需换成共享存储。
FAIL_WINDOW = 600
FAIL_LIMIT = 5
IP_FAIL_LIMIT = 20
LOCK_SECONDS = 60
REGISTER_WINDOW = 600
REGISTER_LIMIT = 10
_MAX_TRACKED = 2000

_fails = {}          # key -> 失败时间戳列表
_register_hits = {}  # ip -> 注册提交时间戳列表
_fails_lock = threading.Lock()


def _user_key(username, ip):
    return f"u:{username.lower()}|{ip or '-'}"


def _ip_key(ip):
    return f"ip:{ip or '-'}"


def _prune(now, key=None):
    """清掉窗口外的记录；顺便在表过大时整体回收一次。"""
    if key is not None:
        marks = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
        if marks:
            _fails[key] = marks
        else:
            _fails.pop(key, None)
        return marks
    for k in [k for k, v in _fails.items() if not v or now - v[-1] > FAIL_WINDOW]:
        _fails.pop(k, None)


def _assert_not_locked(username, ip=None):
    now = time.time()
    remaining = 0.0
    with _fails_lock:
        for key, limit in (
            (_user_key(username, ip), FAIL_LIMIT),
            (_ip_key(ip), IP_FAIL_LIMIT),
        ):
            marks = _prune(now, key)
            if len(marks) >= limit:
                remaining = max(remaining, marks[-1] + LOCK_SECONDS - now)
    if remaining > 0:
        raise BusinessError(
            f"登录失败次数过多，请 {int(remaining) + 1} 秒后重试", status=429
        )


def _note_failure(username, ip=None):
    now = time.time()
    with _fails_lock:
        if len(_fails) > _MAX_TRACKED:
            _prune(now)
        for key in (_user_key(username, ip), _ip_key(ip)):
            _fails.setdefault(key, []).append(now)


def _note_success(username, ip=None):
    with _fails_lock:
        _fails.pop(_user_key(username, ip), None)


def register_rate_limit(ip=None):
    """限制同一 IP 的注册提交频率，避免批量注册消耗 bcrypt 与数据库资源。"""
    now = time.time()
    key = ip or "-"
    with _fails_lock:
        marks = [t for t in _register_hits.get(key, []) if now - t < REGISTER_WINDOW]
        if len(marks) >= REGISTER_LIMIT:
            wait = max(1, int(marks[0] + REGISTER_WINDOW - now) + 1)
            raise BusinessError(f"注册操作过于频繁，请 {wait} 秒后重试", status=429)
        marks.append(now)
        _register_hits[key] = marks
        if len(_register_hits) > _MAX_TRACKED:
            for k in [k for k, v in _register_hits.items()
                      if not v or now - v[-1] > REGISTER_WINDOW]:
                _register_hits.pop(k, None)


def authenticate(username, password, ip=None):
    username = (username or "").strip()
    if not username or not password:
        raise BusinessError("请输入用户名和密码", status=401)

    _assert_not_locked(username, ip)

    row = db.query_one(
        "SELECT user_id, username, password_hash, role, real_name, status "
        "FROM sys_user WHERE username = %s",
        (username,),
    )
    if not row or not verify_password(password, row["password_hash"]):
        # 不区分"用户不存在"与"密码错误"，避免账号枚举
        _note_failure(username, ip)
        log_service.record(
            None, "LOGIN_FAIL", "sys_user", None,
            f"username={username}", ip,
        )
        raise BusinessError("用户名或密码不正确", status=401)

    if row["status"] != "ACTIVE":
        raise BusinessError("该账号已被禁用，请联系管理员", status=403)

    _note_success(username, ip)
    log_service.record(row["user_id"], "LOGIN", "sys_user", row["user_id"], None, ip)
    return row


def change_password(user_id, old_password, new_password, ip=None):
    row = db.query_one(
        "SELECT password_hash FROM sys_user WHERE user_id = %s", (user_id,)
    )
    if not row or not verify_password(old_password, row["password_hash"]):
        raise BusinessError("原密码不正确", status=400)
    if len(new_password or "") < 6:
        raise BusinessError("新密码至少 6 位", status=400)
    if new_password == old_password:
        raise BusinessError("新密码不能与原密码相同", status=400)

    from ..security import hash_password  # 局部导入避免循环

    with db.transaction() as cur:
        cur.execute(
            "UPDATE sys_user SET password_hash = %s WHERE user_id = %s",
            (hash_password(new_password), user_id),
        )
        log_service.write(cur, user_id, "CHANGE_PASSWORD", "sys_user", user_id, None, ip)
