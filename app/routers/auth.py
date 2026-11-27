"""登录、登出、修改密码。"""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from ..deps import CurrentUser, get_current_user, require_user
from ..errors import BusinessError
from ..security import flash, login_session, logout_session, safe_next
from ..services import auth_service
from ..templating import render

router = APIRouter()


def _ip(request):
    return request.client.host if request.client else None


@router.get("/login")
def login_form(request: Request, next: str = "/"):
    if get_current_user(request):
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html", next_url=safe_next(next))


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form("/"),
):
    user = auth_service.authenticate(username, password, _ip(request))
    login_session(request, user["user_id"])
    flash(request, f"欢迎回来，{user['real_name'] or user['username']}", "success")
    return RedirectResponse(safe_next(next, "/"), status_code=303)


@router.post("/logout")
def logout(request: Request):
    logout_session(request)
    flash(request, "已安全退出", "info")
    return RedirectResponse("/login", status_code=303)


@router.get("/logout")
def logout_by_get(request: Request):
    """允许用 GET 退出。

    退出是幂等的无害操作，不存在 CSRF 风险（攻击者让用户退出登录毫无收益）。
    而用户常会直接在地址栏输入 /logout 或点历史记录里的旧链接，
    只保留 POST 会得到一个裸的 405 JSON 页面。
    """
    return logout(request)


@router.get("/password")
def password_form(request: Request, user: CurrentUser = Depends(require_user)):
    return render(request, "password.html", target_user=user)


@router.post("/password")
def password_submit(
    request: Request,
    old_password: str = Form(""),
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    user: CurrentUser = Depends(require_user),
):
    if new_password != confirm_password:
        raise BusinessError("两次输入的新密码不一致")
    auth_service.change_password(
        user.user_id, old_password, new_password, _ip(request)
    )
    flash(request, "密码已更新，请牢记新密码", "success")
    return RedirectResponse("/", status_code=303)
