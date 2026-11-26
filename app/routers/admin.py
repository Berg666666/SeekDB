"""后台：统计看板、借阅管理、读者管理、操作日志。"""

from fastapi import APIRouter, Depends, Request

from ..deps import CurrentUser, require_admin
from ..services import borrow_service, stats_service
from ..templating import render

router = APIRouter(prefix="/admin")


@router.get("")
def dashboard(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(
        request,
        "admin/dashboard.html",
        stats=stats_service.dashboard(),
        top_books=stats_service.top_books(8),
        categories=stats_service.category_stats(),
        trend=stats_service.monthly_trend(),
        overdue=stats_service.overdue_list(8),
        logs=stats_service.recent_logs(8),
    )


@router.get("/borrows")
def borrows(
    request: Request,
    kw: str = "",
    status: str = "",
    user: CurrentUser = Depends(require_admin),
):
    return render(
        request,
        "admin/borrows.html",
        rows=borrow_service.all_borrows(kw or None, status or None),
        kw=kw,
        status=status,
    )


@router.get("/readers")
def readers(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(request, "admin/readers.html", rows=stats_service.readers())


@router.get("/logs")
def logs(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(request, "admin/logs.html", rows=stats_service.recent_logs(100))


@router.get("/stats")
def stats(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(
        request,
        "admin/stats.html",
        stats=stats_service.dashboard(),
        top_books=stats_service.top_books(10),
        categories=stats_service.category_stats(),
        trend=stats_service.monthly_trend(),
        readers=stats_service.reader_stats(10),
        overdue=stats_service.overdue_list(20),
    )
