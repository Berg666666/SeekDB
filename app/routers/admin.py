"""后台：统计看板、图书/作者/类别维护、借阅管理、读者管理、操作日志。

写操作的统一编排顺序（很重要）：
  1. 校验 + 写库全部在 service 的 `db.transaction()` 内完成并提交；
  2. **提交之后**才调用向量同步 —— 编码要几十到几百毫秒，放进事务会一直占着
     book 行锁，阻塞同一本书的借还；
  3. 向量失败不回滚图书，只用一条 warning 提示，管理员可点「重建向量」重试。
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..deps import CurrentUser, require_admin
from ..errors import BusinessError
from ..security import flash, safe_referer_path
from ..services import (
    book_service,
    borrow_service,
    catalog_service,
    embedding_service,
    image_embedding_service,
    log_service,
    reader_service,
    stats_service,
)
from ..templating import render

router = APIRouter(prefix="/admin")


def _ip(request):
    return request.client.host if request.client else None


def _back(request, default):
    """维护操作后回到来源页（保留筛选条件），只允许站内地址。"""
    return safe_referer_path(request, default)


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
    sort: str = "",
    dir: str = "",
    page: int = 1,
    user: CurrentUser = Depends(require_admin),
):
    result = borrow_service.all_borrows(
        keyword=kw or None,
        status=status or None,
        sort=sort or None,
        dir=dir or None,
        page=page,
    )
    readers, books = borrow_service.borrow_form_options()
    return render(
        request,
        "admin/borrows.html",
        result=result,
        rows=result["rows"],
        reader_options=readers,
        book_options=books,
        kw=kw,
        status=status,
        sort=result["sort"],
        dir=result["dir"],
        params={"kw": kw, "status": status, "sort": sort, "dir": dir},
    )


@router.post("/borrows/borrow")
async def borrow_for_reader(
    request: Request, user: CurrentUser = Depends(require_admin)
):
    """管理员为读者代办借书：与读者自助借书走同一事务服务与校验。"""
    form = await request.form()
    ids = {}
    for field, label in (("reader_id", "读者"), ("book_id", "图书")):
        try:
            ids[field] = int(str(form.get(field) or "").strip())
        except ValueError:
            raise BusinessError(f"请选择有效的{label}") from None
    result = await run_in_threadpool(
        borrow_service.borrow_book,
        ids["reader_id"], ids["book_id"], user.user_id, _ip(request),
    )
    flash(
        request,
        f"已代办借阅：《{result['title']}》，应还日期 {result['due_date']}",
        "success",
    )
    return RedirectResponse("/admin/borrows", status_code=303)


@router.get("/readers")
def readers(
    request: Request,
    kw: str = "",
    status: str = "",
    user_status: str = "",
    sort: str = "",
    dir: str = "",
    page: int = 1,
    user: CurrentUser = Depends(require_admin),
):
    result = reader_service.search_readers(
        keyword=kw or None,
        status=status or None,
        user_status=user_status or None,
        sort=sort or None,
        dir=dir or None,
        page=page,
    )
    return render(
        request,
        "admin/readers.html",
        result=result,
        rows=result["rows"],
        kw=kw,
        status=status,
        user_status=user_status,
        sort=result["sort"],
        dir=result["dir"],
        params={"kw": kw, "status": status, "user_status": user_status,
                "sort": sort, "dir": dir},
        reader_status_labels=reader_service.READER_STATUS_LABEL,
        user_status_labels=reader_service.USER_STATUS_LABEL,
    )


@router.get("/readers/new")
def reader_new(request: Request, user: CurrentUser = Depends(require_admin)):
    from datetime import timedelta

    today = reader_service.db_today()
    return render(
        request,
        "admin/reader_form.html",
        reader=None,
        suggestion={
            "max_borrow": 5,
            "register_date": today.isoformat(),
            "expire_date": (today + timedelta(days=365 * 3)).isoformat(),
            "password": reader_service.DEFAULT_PASSWORD,
        },
        reader_status_labels=reader_service.READER_STATUS_LABEL,
        user_status_labels=reader_service.USER_STATUS_LABEL,
    )


@router.get("/readers/{reader_id}/edit")
def reader_edit(
    request: Request, reader_id: int, user: CurrentUser = Depends(require_admin)
):
    reader = reader_service.get_reader(reader_id)
    if not reader:
        raise BusinessError("读者不存在", status=404)
    return render(
        request,
        "admin/reader_form.html",
        reader=reader,
        suggestion=None,
        reader_status_labels=reader_service.READER_STATUS_LABEL,
        user_status_labels=reader_service.USER_STATUS_LABEL,
    )


@router.post("/readers/new")
async def reader_create(request: Request, user: CurrentUser = Depends(require_admin)):
    form = await request.form()
    created = await run_in_threadpool(
        reader_service.create_reader, form, user.user_id, _ip(request)
    )
    flash(
        request,
        f"已新增读者「{created['real_name']}」（证号 {created['reader_no']}，"
        f"登录名 {created['username']}）",
        "success",
    )
    return RedirectResponse(f"/admin/readers/{created['reader_id']}/edit",
                            status_code=303)


@router.post("/readers/{reader_id}/edit")
async def reader_update(
    request: Request, reader_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    updated = await run_in_threadpool(
        reader_service.update_reader, reader_id, form, user.user_id, _ip(request)
    )
    flash(request, f"已保存读者「{updated['real_name']}」", "success")
    if updated["changed"]:
        flash(request, "改动：" + "；".join(updated["changed"]), "info")
    return RedirectResponse(f"/admin/readers/{reader_id}/edit", status_code=303)


@router.post("/readers/{reader_id}/reader-status")
async def reader_status(
    request: Request, reader_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    target = (form.get("status") or "").strip()
    result = await run_in_threadpool(
        reader_service.set_reader_status, reader_id, target, user.user_id,
        _ip(request),
    )
    label = reader_service.READER_STATUS_LABEL[result["status"]]
    message = f"读者证 {result['reader_no']} 已设为「{label}」"
    if result["status"] == "FROZEN" and result["active_borrow"]:
        message += f"，该读者仍有 {result['active_borrow']} 册在借，归还后可正常入库"
    flash(request, message, "success")
    return RedirectResponse(_back(request, "/admin/readers"), status_code=303)


@router.post("/readers/{reader_id}/user-status")
async def user_status(
    request: Request, reader_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    target = (form.get("status") or "").strip()
    result = await run_in_threadpool(
        reader_service.set_user_status, reader_id, target, user.user_id,
        _ip(request),
    )
    label = reader_service.USER_STATUS_LABEL[result["status"]]
    message = f"账号 {result['username']} 已设为「{label}」"
    if result["status"] == "DISABLED":
        message += "，该账号的登录会话将在下一次请求时失效"
    flash(request, message, "success")
    return RedirectResponse(_back(request, "/admin/readers"), status_code=303)


@router.post("/readers/{reader_id}/reset-password")
async def reader_reset_password(
    request: Request, reader_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    password = (form.get("new_password") or "").strip()
    result = await run_in_threadpool(
        reader_service.reset_password, reader_id, password, user.user_id,
        _ip(request),
    )
    flash(request, f"账号 {result['username']} 的密码已重置", "success")
    return RedirectResponse(f"/admin/readers/{reader_id}/edit", status_code=303)


@router.post("/readers/{reader_id}/delete")
def reader_delete(
    request: Request, reader_id: int, user: CurrentUser = Depends(require_admin)
):
    result = reader_service.delete_reader(reader_id, user.user_id, _ip(request))
    flash(
        request,
        f"已删除读者「{result['real_name']}」（证号 {result['reader_no']}）及其登录账号",
        "success",
    )
    return RedirectResponse("/admin/readers", status_code=303)


@router.get("/logs")
def logs(
    request: Request,
    kw: str = "",
    group: str = "",
    target: str = "",
    date_from: str = "",
    date_to: str = "",
    sort: str = "",
    dir: str = "",
    page: int = 1,
    user: CurrentUser = Depends(require_admin),
):
    result = log_service.search(
        keyword=kw or None,
        group=group or None,
        target_type=target or None,
        date_from=date_from or None,
        date_to=date_to or None,
        sort=sort or None,
        dir=dir or None,
        page=page,
    )
    return render(
        request,
        "admin/logs.html",
        result=result,
        rows=result["rows"],
        options=log_service.filter_options(),
        kw=kw,
        group=group,
        target=target,
        date_from=date_from,
        date_to=date_to,
        sort=result["sort"],
        dir=result["dir"],
        params={"kw": kw, "group": group, "target": target,
                "date_from": date_from, "date_to": date_to,
                "sort": sort, "dir": dir},
    )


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


# ---------------------------------------------------------------------------
# 图书维护
# ---------------------------------------------------------------------------
@router.get("/books")
def book_list(
    request: Request,
    kw: str = "",
    cat: int = 0,
    status: str = "",
    sort: str = "",
    dir: str = "",
    page: int = 1,
    user: CurrentUser = Depends(require_admin),
):
    result = book_service.admin_list_books(
        keyword=kw, category_id=cat or None, status=status or None,
        page=page, sort=sort or None, dir=dir or None,
    )
    return render(
        request,
        "admin/books.html",
        result=result,
        categories=book_service.list_category_options(),
        kw=kw,
        cat=cat,
        status=status,
        status_labels=book_service.STATUS_LABEL,
        sort=result["sort"],
        dir=result["dir"],
        params={"kw": kw, "cat": cat or "", "status": status,
                "sort": sort, "dir": dir},
    )


@router.get("/books/new")
def book_new(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(
        request,
        "admin/book_form.html",
        book=None,
        authors=book_service.list_author_options(),
        categories=book_service.list_category_options(),
        status_labels=book_service.STATUS_LABEL,
        stock_reasons=book_service.STOCK_REASON_LABEL,
    )


@router.get("/books/{book_id}/edit")
def book_edit(
    request: Request, book_id: int, user: CurrentUser = Depends(require_admin)
):
    book = book_service.get_book_for_edit(book_id)
    if not book:
        raise BusinessError("图书不存在或已被删除", status=404)
    return render(
        request,
        "admin/book_form.html",
        book=book,
        authors=book_service.list_author_options(book["author_ids"]),
        categories=book_service.list_category_options(),
        status_labels=book_service.STATUS_LABEL,
        stock_reasons=book_service.STOCK_REASON_LABEL,
    )


@router.post("/books/new")
async def book_create(request: Request, user: CurrentUser = Depends(require_admin)):
    form = await request.form()
    created = await run_in_threadpool(
        book_service.create_book, form, user.user_id, _ip(request)
    )

    # 事务已提交，再做耗时编码；失败不回滚图书，只提示
    sync = await run_in_threadpool(
        embedding_service.sync_after_change, created["book_id"]
    )
    flash(request, f"已新增《{created['title']}》", "success")
    flash(request, sync["message"], "info" if sync["ok"] else "warning")
    if created["cover_path"]:
        image_sync = await run_in_threadpool(
            image_embedding_service.sync_book, created["book_id"]
        )
        flash(request, image_sync["message"],
              "info" if image_sync["ok"] else "warning")
    return RedirectResponse(f"/admin/books/{created['book_id']}/edit", status_code=303)


@router.post("/books/{book_id}/edit")
async def book_update(
    request: Request, book_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    updated = await run_in_threadpool(
        book_service.update_book, book_id, form, user.user_id, _ip(request)
    )

    sync = await run_in_threadpool(embedding_service.sync_after_change, book_id)
    flash(request, f"已保存《{updated['title']}》", "success")
    flash(request, sync["message"], "info" if sync["ok"] else "warning")
    if updated["description_changed"] and sync["changed"]:
        flash(
            request,
            "简介已变更并重建向量，可到「智能找书」验证检索结果变化",
            "info",
        )
    if updated["cover_changed"]:
        image_sync = await run_in_threadpool(
            image_embedding_service.sync_book, book_id
        )
        flash(request, image_sync["message"],
              "info" if image_sync["ok"] else "warning")
    return RedirectResponse(f"/admin/books/{book_id}/edit", status_code=303)


@router.post("/books/{book_id}/status")
async def book_status(
    request: Request, book_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    target = (form.get("status") or "").strip()
    result = await run_in_threadpool(
        book_service.set_book_status, book_id, target, user.user_id, _ip(request)
    )
    flash(
        request,
        f"《{result['title']}》已{book_service.STATUS_ACTION[result['status']]}",
        "success",
    )
    return RedirectResponse(_back(request, "/admin/books"), status_code=303)


@router.post("/books/{book_id}/stock")
async def book_stock(
    request: Request, book_id: int, user: CurrentUser = Depends(require_admin)
):
    """库存增减。只动册数，不碰书目字段，因此不需要提交整个编辑表单。"""
    form = await request.form()
    result = await run_in_threadpool(
        book_service.adjust_stock,
        book_id, form.get("delta"), (form.get("reason") or "").strip(),
        user.user_id, _ip(request),
    )
    sign = "+" if result["delta"] > 0 else "−"
    flash(
        request,
        f"《{result['title']}》库存 {sign}{abs(result['delta'])} 册"
        f"（{result['reason_label']}）："
        f"馆藏 {result['total_copies']} 册，可借 {result['available_copies']} 册",
        "success",
    )
    return RedirectResponse(f"/admin/books/{book_id}/edit", status_code=303)


@router.post("/books/{book_id}/delete")
def book_delete(
    request: Request, book_id: int, user: CurrentUser = Depends(require_admin)
):
    result = book_service.delete_book(book_id, user.user_id, _ip(request))
    flash(request, f"已删除《{result['title']}》及其语义向量", "success")
    return RedirectResponse("/admin/books", status_code=303)


@router.post("/books/{book_id}/resync")
def book_resync(
    request: Request, book_id: int, user: CurrentUser = Depends(require_admin)
):
    sync = embedding_service.sync_after_change(book_id)
    flash(request, sync["message"], "info" if sync["ok"] else "warning")
    return RedirectResponse(f"/admin/books/{book_id}/edit", status_code=303)


# ---------------------------------------------------------------------------
# 作者维护
# ---------------------------------------------------------------------------
@router.get("/authors")
def author_list(
    request: Request,
    kw: str = "",
    country: str = "",
    cat: int = 0,
    sort: str = "",
    dir: str = "",
    page: int = 1,
    user: CurrentUser = Depends(require_admin),
):
    result = book_service.list_authors(
        keyword=kw or None,
        country=country or None,
        category_id=cat or None,
        sort=sort or None,
        dir=dir or None,
        page=page,
    )
    return render(
        request,
        "admin/authors.html",
        result=result,
        rows=result["rows"],
        options=book_service.author_filter_options(),
        kw=kw,
        country=country,
        cat=cat,
        sort=result["sort"],
        dir=result["dir"],
        params={"kw": kw, "country": country, "cat": cat or "",
                "sort": sort, "dir": dir},
    )


@router.get("/authors/new")
def author_new(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(request, "admin/author_form.html", author=None, books=[])


@router.get("/authors/{author_id}/edit")
def author_edit(
    request: Request, author_id: int, user: CurrentUser = Depends(require_admin)
):
    author = catalog_service.get_author(author_id)
    if not author:
        raise BusinessError("作者不存在", status=404)
    return render(
        request,
        "admin/author_form.html",
        author=author,
        books=catalog_service.books_of_author(author_id),
    )


@router.post("/authors/new")
async def author_create(request: Request, user: CurrentUser = Depends(require_admin)):
    form = await request.form()
    created = await run_in_threadpool(
        catalog_service.create_author, form, user.user_id, _ip(request)
    )
    flash(request, f"已新增作者「{created['name']}」", "success")
    return RedirectResponse("/admin/authors", status_code=303)


@router.post("/authors/{author_id}/edit")
async def author_update(
    request: Request, author_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    updated = await run_in_threadpool(
        catalog_service.update_author, author_id, form, user.user_id, _ip(request)
    )
    flash(request, f"已保存作者「{updated['name']}」", "success")
    if updated["affected_book_ids"]:
        sync = await run_in_threadpool(
            embedding_service.sync_after_catalog_change,
            updated["affected_book_ids"],
        )
        flash(request, sync["message"], "info" if sync["ok"] else "warning")
    return RedirectResponse(f"/admin/authors/{author_id}/edit", status_code=303)


@router.post("/authors/{author_id}/delete")
def author_delete(
    request: Request, author_id: int, user: CurrentUser = Depends(require_admin)
):
    deleted = catalog_service.delete_author(author_id, user.user_id, _ip(request))
    flash(request, f"已删除作者「{deleted['name']}」", "success")
    return RedirectResponse("/admin/authors", status_code=303)


# ---------------------------------------------------------------------------
# 类别维护
# ---------------------------------------------------------------------------
@router.get("/categories")
def category_list(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(
        request,
        "admin/categories.html",
        rows=catalog_service.list_categories_with_usage(),
    )


@router.get("/categories/new")
def category_new(request: Request, user: CurrentUser = Depends(require_admin)):
    return render(request, "admin/category_form.html", category=None)


@router.get("/categories/{category_id}/edit")
def category_edit(
    request: Request, category_id: int, user: CurrentUser = Depends(require_admin)
):
    category = catalog_service.get_category(category_id)
    if not category:
        raise BusinessError("类别不存在", status=404)
    return render(request, "admin/category_form.html", category=category)


@router.post("/categories/new")
async def category_create(request: Request, user: CurrentUser = Depends(require_admin)):
    form = await request.form()
    created = await run_in_threadpool(
        catalog_service.create_category, form, user.user_id, _ip(request)
    )
    flash(request, f"已新增类别「{created['name']}」", "success")
    return RedirectResponse("/admin/categories", status_code=303)


@router.post("/categories/{category_id}/edit")
async def category_update(
    request: Request, category_id: int, user: CurrentUser = Depends(require_admin)
):
    form = await request.form()
    updated = await run_in_threadpool(
        catalog_service.update_category,
        category_id, form, user.user_id, _ip(request),
    )
    flash(request, f"已保存类别「{updated['name']}」", "success")
    if updated["affected_book_ids"]:
        sync = await run_in_threadpool(
            embedding_service.sync_after_catalog_change,
            updated["affected_book_ids"],
        )
        flash(request, sync["message"], "info" if sync["ok"] else "warning")
    return RedirectResponse("/admin/categories", status_code=303)


@router.post("/categories/{category_id}/delete")
def category_delete(
    request: Request, category_id: int, user: CurrentUser = Depends(require_admin)
):
    deleted = catalog_service.delete_category(category_id, user.user_id, _ip(request))
    flash(request, f"已删除类别「{deleted['name']}」", "success")
    return RedirectResponse("/admin/categories", status_code=303)
