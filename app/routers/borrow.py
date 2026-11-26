"""借阅相关：我的借阅、借书、还书、续借、遗失、缴罚款。"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..deps import CurrentUser, require_reader, require_user
from ..security import flash
from ..services import borrow_service
from ..templating import render

router = APIRouter()


def _ip(request):
    return request.client.host if request.client else None


@router.get("/my")
def my_page(request: Request, user: CurrentUser = Depends(require_reader)):
    return render(
        request,
        "borrow/my.html",
        profile=borrow_service.reader_profile(user.reader_id),
        borrows=borrow_service.my_borrows(user.reader_id),
        fines=borrow_service.my_fines(user.reader_id),
    )


@router.post("/books/{book_id}/borrow")
def borrow(request: Request, book_id: int, user: CurrentUser = Depends(require_reader)):
    result = borrow_service.borrow_book(
        user.reader_id, book_id, user.user_id, _ip(request)
    )
    flash(
        request,
        f"借阅成功：《{result['title']}》，应还日期 {result['due_date']}",
        "success",
    )
    return RedirectResponse(f"/books/{book_id}", status_code=303)


@router.post("/borrow/{borrow_id}/return")
def give_back(request: Request, borrow_id: int, user: CurrentUser = Depends(require_user)):
    result = borrow_service.return_book(borrow_id, user.user_id, _ip(request))
    if result["fine_amount"] > 0:
        flash(
            request,
            f"《{result['title']}》已归还，逾期 {result['overdue_days']} 天，"
            f"产生罚款 {result['fine_amount']:.2f} 元",
            "warning",
        )
    else:
        flash(request, f"《{result['title']}》已按期归还", "success")
    return RedirectResponse(_back(request, "/my"), status_code=303)


@router.post("/borrow/{borrow_id}/renew")
def renew(request: Request, borrow_id: int, user: CurrentUser = Depends(require_user)):
    result = borrow_service.renew_book(borrow_id, user.user_id, _ip(request))
    flash(
        request,
        f"《{result['title']}》续借成功（第 {result['renew_count']} 次），"
        f"应还日期延至 {result['due_date']}",
        "success",
    )
    return RedirectResponse(_back(request, "/my"), status_code=303)


@router.post("/borrow/{borrow_id}/lost")
def mark_lost(request: Request, borrow_id: int, user: CurrentUser = Depends(require_user)):
    result = borrow_service.mark_lost(borrow_id, user.user_id, _ip(request))
    flash(
        request,
        f"《{result['title']}》已登记遗失，该册从馆藏注销，"
        f"赔偿金额 {result['fine_amount']:.2f} 元",
        "warning",
    )
    return RedirectResponse(_back(request, "/my"), status_code=303)


@router.post("/fines/{fine_id}/pay")
def pay_fine(request: Request, fine_id: int, user: CurrentUser = Depends(require_user)):
    result = borrow_service.pay_fine(fine_id, user.user_id, _ip(request))
    flash(request, f"罚款 {result['amount']:.2f} 元已结清", "success")
    return RedirectResponse(_back(request, "/my"), status_code=303)


@router.post("/borrow/{borrow_id}/pay-fines")
def pay_borrow_fines(request: Request, borrow_id: int,
                     user: CurrentUser = Depends(require_user)):
    result = borrow_service.pay_fines_of_borrow(borrow_id, user.user_id, _ip(request))
    flash(
        request,
        f"已结清 {result['count']} 笔罚款，合计 {float(result['amount']):.2f} 元",
        "success",
    )
    return RedirectResponse(_back(request, "/admin/borrows"), status_code=303)


def _back(request, default):
    """操作完成后回到来源页，兼顾「我的借阅」和「后台借阅管理」。"""
    referer = request.headers.get("referer") or ""
    if referer:
        from urllib.parse import urlparse

        parsed = urlparse(referer)
        if parsed.netloc in ("", request.url.netloc) and parsed.path:
            return parsed.path + (f"?{parsed.query}" if parsed.query else "")
    return default
