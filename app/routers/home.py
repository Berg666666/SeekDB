"""首页：按角色分流。"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..deps import CurrentUser, get_current_user, require_user
from ..services import book_service, borrow_service, stats_service
from ..templating import render

router = APIRouter()


@router.get("/")
def index(request: Request):
    user = get_current_user(request)
    if user is None:
        # 公开首页：只展示系统介绍与登录/注册入口，不暴露任何馆藏或读者数据
        return render(request, "landing.html")
    if user.is_admin:
        return RedirectResponse("/admin", status_code=303)

    profile = borrow_service.reader_profile(user.reader_id) if user.reader_id else None
    return render(
        request,
        "index.html",
        profile=profile,
        hot_books=book_service.hot_books(6),
        active_borrows=[
            b for b in borrow_service.my_borrows(user.reader_id) if b["active_flag"] == 1
        ][:5] if user.reader_id else [],
    )


@router.get("/healthz")
def healthz():
    from .. import db

    ok = db.ping()
    return {"ok": ok, "database": "up" if ok else "down"}


@router.get("/about")
def about(request: Request, user: CurrentUser = Depends(require_user)):
    """关于页展示馆藏统计，登录后才可见。"""
    return render(request, "about.html", stats=stats_service.dashboard())
