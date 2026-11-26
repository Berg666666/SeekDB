"""登录认证。"""

from .. import db
from ..errors import BusinessError
from ..security import verify_password
from . import log_service


def authenticate(username, password, ip=None):
    username = (username or "").strip()
    if not username or not password:
        raise BusinessError("请输入用户名和密码", status=401)

    row = db.query_one(
        "SELECT user_id, username, password_hash, role, real_name, status "
        "FROM sys_user WHERE username = %s",
        (username,),
    )
    if not row or not verify_password(password, row["password_hash"]):
        # 不区分"用户不存在"与"密码错误"，避免账号枚举
        log_service.record(
            None, "LOGIN_FAIL", "sys_user", None,
            f"username={username}", ip,
        )
        raise BusinessError("用户名或密码不正确", status=401)

    if row["status"] != "ACTIVE":
        raise BusinessError("该账号已被禁用，请联系管理员", status=403)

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
