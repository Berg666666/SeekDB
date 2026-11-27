"""借阅相关：我的借阅、借书、还书、续借、遗失、缴罚款。

读者与管理员共用同一批接口，但权限边界不同，由 `_owner_scope` 统一收敛：
  读者   → expect_reader_id = 自己的 reader_id，只能动自己的记录
  管理员 → expect_reader_id = None，不受限

这条归属校验是必须的：接口路径里带的是 borrow_id / fine_id，
若不校验，读者改一下 URL 数字就能归还别人的书、替别人结案罚款（IDOR）。
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..deps import CurrentUser, require_admin, require_reader, require_user
from ..errors import BusinessError
from ..security import flash, safe_referer_path
from ..services import borrow_service
from ..templating import render

router = APIRouter()


def _ip(request):
    return request.client.host if request.client else None


def _owner_scope(user):
    """读者只能操作自己的记录；管理员不受限。

    非管理员且**没有读者档案**时必须在这里拒绝。服务层用
    `expect_reader_id=None` 表示「不做归属校验」，而普通读者的
    `reader_id` 缺失时取值恰好也是 None，直接返回就等于把校验整体关掉。
    实测：造一个 role=READER 但没有任何 reader 档案的账号，登录后能归还、
    续借任意读者的借阅（IDOR）。这类账号只可能来自手工改库或数据损坏，
    正常路径上成对创建/删除，因此按「无权限」处理才是正确的。
    """
    if user.is_admin:
        return None
    if not user.reader_id:
        raise BusinessError("当前账号未绑定读者档案，请联系管理员", status=403)
    return user.reader_id


@router.get("/my")
def my_page(request: Request, tab: str = "borrows",
            user: CurrentUser = Depends(require_reader)):
    fines = borrow_service.my_fines(user.reader_id)
    unpaid = [f for f in fines if f["status"] == "UNPAID"]
    payable = [f for f in unpaid if f["reason"] in borrow_service.SELF_PAY_REASONS]
    manual = [f for f in unpaid if f["reason"] not in borrow_service.SELF_PAY_REASONS]
    return render(
        request,
        "borrow/my.html",
        profile=borrow_service.reader_profile(user.reader_id),
        borrows=borrow_service.my_borrows(user.reader_id),
        fines=fines,
        active_tab="fines" if tab == "fines" else "borrows",
        unpaid_count=len(unpaid),
        unpaid_total=round(sum(float(f["amount"]) for f in unpaid), 2),
        payable_count=len(payable),
        payable_total=round(sum(float(f["amount"]) for f in payable), 2),
        manual_count=len(manual),
        manual_total=round(sum(float(f["amount"]) for f in manual), 2),
        reason_text=borrow_service.REASON_TEXT,
        channel_text=borrow_service.PAY_CHANNEL_LABEL,
        self_pay_reasons=borrow_service.SELF_PAY_REASONS,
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
    result = borrow_service.return_book(
        borrow_id, user.user_id, _ip(request), expect_reader_id=_owner_scope(user)
    )
    if result["fine_amount"] > 0:
        flash(
            request,
            f"《{result['title']}》已归还，逾期 {result['overdue_days']} 天，"
            f"产生罚款 {result['fine_amount']:.2f} 元，可在「罚款记录」中缴纳",
            "warning",
        )
    else:
        flash(request, f"《{result['title']}》已按期归还", "success")
    return RedirectResponse(_back(request, "/my"), status_code=303)


@router.post("/borrow/{borrow_id}/renew")
def renew(request: Request, borrow_id: int, user: CurrentUser = Depends(require_user)):
    result = borrow_service.renew_book(
        borrow_id, user.user_id, _ip(request), expect_reader_id=_owner_scope(user)
    )
    flash(
        request,
        f"《{result['title']}》续借成功（第 {result['renew_count']} 次），"
        f"应还日期延至 {result['due_date']}",
        "success",
    )
    return RedirectResponse(_back(request, "/my"), status_code=303)


@router.post("/borrow/{borrow_id}/lost")
def mark_lost(request: Request, borrow_id: int, user: CurrentUser = Depends(require_admin)):
    """遗失登记只给管理员。

    这一操作会永久注销一册馆藏并自动生成赔偿金，属于馆员核实后的处分行为，
    不能让读者在网页上自行触发。
    """
    result = borrow_service.mark_lost(borrow_id, user.user_id, _ip(request))
    flash(
        request,
        f"《{result['title']}》已登记遗失，该册从馆藏注销，"
        f"赔偿金额 {result['fine_amount']:.2f} 元",
        "warning",
    )
    return RedirectResponse(_back(request, "/admin/borrows"), status_code=303)


@router.post("/borrow/{borrow_id}/damaged")
def mark_damaged(request: Request, borrow_id: int,
                 user: CurrentUser = Depends(require_admin)):
    """损坏登记：与遗失一样属于馆员核实后的处分，读者不能自行触发。"""
    result = borrow_service.mark_damaged(borrow_id, user.user_id, _ip(request))
    flash(
        request,
        f"《{result['title']}》已登记损坏并归还，该册仍留在馆藏，"
        f"赔偿金额 {result['fine_amount']:.2f} 元（需到柜台缴纳）",
        "warning",
    )
    return RedirectResponse(_back(request, "/admin/borrows"), status_code=303)


# ---------------------------------------------------------------------------
# 罚款：读者自助缴纳
# ---------------------------------------------------------------------------
@router.post("/my/fines/{fine_id}/pay")
def pay_fine_online(request: Request, fine_id: int,
                    user: CurrentUser = Depends(require_reader)):
    result = borrow_service.pay_fine(
        fine_id, user.user_id, _ip(request),
        channel="ONLINE", expect_reader_id=user.reader_id,
    )
    flash(
        request,
        f"已缴纳{borrow_service.REASON_TEXT.get(result['reason'], '')}罚款 "
        f"{float(result['amount']):.2f} 元",
        "success",
    )
    return RedirectResponse("/my?tab=fines", status_code=303)


@router.post("/my/fines/pay-all")
def pay_all_fines_online(request: Request, user: CurrentUser = Depends(require_reader)):
    result = borrow_service.pay_all_fines(
        user.reader_id, user.user_id, _ip(request),
        channel="ONLINE", expect_reader_id=user.reader_id,
    )
    message = (f"已缴纳 {result['count']} 笔罚款，合计 {result['amount']:.2f} 元")
    if result["manual_count"]:
        message += (
            f"；另有 {result['manual_count']} 笔赔偿（{result['manual_amount']:.2f} 元）"
            "需到馆柜台办理"
        )
    flash(request, message, "success" if not result["manual_count"] else "warning")
    return RedirectResponse("/my?tab=fines", status_code=303)


# ---------------------------------------------------------------------------
# 罚款：后台柜台结算
# ---------------------------------------------------------------------------
@router.post("/fines/{fine_id}/pay")
def pay_fine_counter(request: Request, fine_id: int,
                     user: CurrentUser = Depends(require_admin)):
    result = borrow_service.pay_fine(
        fine_id, user.user_id, _ip(request),
        channel="COUNTER", expect_reader_id=None,
    )
    flash(
        request,
        f"已代收罚款 {float(result['amount']):.2f} 元"
        f"（{borrow_service.REASON_TEXT.get(result['reason'], '')}）",
        "success",
    )
    return RedirectResponse(_back(request, "/admin/borrows"), status_code=303)


@router.post("/borrow/{borrow_id}/pay-fines")
def pay_borrow_fines(request: Request, borrow_id: int,
                     user: CurrentUser = Depends(require_admin)):
    result = borrow_service.pay_fines_of_borrow(
        borrow_id, user.user_id, _ip(request), channel="COUNTER"
    )
    flash(
        request,
        f"已结清 {result['count']} 笔罚款，合计 {float(result['amount']):.2f} 元",
        "success",
    )
    return RedirectResponse(_back(request, "/admin/borrows"), status_code=303)


def _back(request, default):
    """操作完成后回到来源页，兼顾「我的借阅」和「后台借阅管理」。"""
    return safe_referer_path(request, default)
