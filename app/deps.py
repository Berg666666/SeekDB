"""当前登录用户与角色校验。

权限三层落实中的第 1、2 层：
  1. 会话层：get_current_user 每次请求都回查账号状态（禁用后立即失效）
  2. 服务层：路由用 Depends(require_admin / require_reader) 声明式校验
"""

from dataclasses import dataclass

from fastapi import Request

from . import db, security
from .errors import AuthRequired, BusinessError
from .security import SESSION_BOOT_KEY, SESSION_PW_KEY, SESSION_USER_KEY

_USER_SQL = """
    SELECT u.user_id, u.username, u.role, u.real_name, u.status,
           u.password_hash,
           r.reader_id, r.reader_no,
           r.status      AS reader_status,
           r.expire_date AS reader_expire_date
    FROM sys_user u
    LEFT JOIN reader r ON r.user_id = u.user_id
    WHERE u.user_id = %s
"""


@dataclass(frozen=True)
class CurrentUser:
    user_id: int
    username: str
    role: str
    real_name: str
    status: str
    reader_id: int | None = None
    reader_no: str | None = None
    reader_status: str | None = None
    reader_expire_date: object = None

    @property
    def is_admin(self):
        return self.role == "ADMIN"

    @property
    def display_name(self):
        return self.real_name or self.username

    @property
    def role_label(self):
        return "管理员" if self.is_admin else "读者"


def get_current_user(request: Request):
    """同一请求内只查一次库；未登录返回 None。"""
    if hasattr(request.state, "current_user"):
        return request.state.current_user

    user = None
    uid = request.session.get(SESSION_USER_KEY)
    if uid:
        # 会话属于上一次进程（应用重启过）：当作未登录，回登录页重新认证。
        # 用模块属性而不是 from-import 的常量，重启语义才能被测试替换验证。
        if request.session.get(SESSION_BOOT_KEY) != security.SESSION_EPOCH:
            request.session.clear()
            uid = None
    if uid:
        row = db.query_one(_USER_SQL, (uid,))
        if row and row["status"] == "ACTIVE":
            stored_hash = row.pop("password_hash")
            if request.session.get(SESSION_PW_KEY) != security.password_fingerprint(stored_hash):
                # 密码已修改：旧会话里的指纹对不上，立即作废
                request.session.clear()
            else:
                user = CurrentUser(**row)
        else:
            # 账号被禁用或删除：立即清空会话，下次请求即视为未登录
            request.session.clear()
    request.state.current_user = user
    return user


def require_user(request: Request):
    user = get_current_user(request)
    if user is None:
        raise AuthRequired(request.url.path)
    return user


def require_admin(request: Request):
    user = require_user(request)
    if not user.is_admin:
        raise BusinessError("该功能仅管理员可用", status=403)
    return user


def require_reader(request: Request):
    """读者本人视角的接口：管理员账号不参与借阅。"""
    user = require_user(request)
    if user.is_admin:
        raise BusinessError("管理员账号不参与借阅，请使用读者账号登录", status=403)
    if not user.reader_id:
        raise BusinessError("当前账号尚未绑定读者档案，请联系管理员", status=403)
    return user
