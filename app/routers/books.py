"""图书列表与详情、作者维度、出版社维度。

整个路由挂 require_user：未登录只能看到登录页，馆藏/作者/出版社信息
不对外匿名开放（与设计文档「权限=登录」一致）。
"""

from fastapi import APIRouter, Depends, Request

from ..deps import get_current_user, require_user
from ..errors import BusinessError
from ..services import book_service, catalog_service, search_service
from ..templating import render

router = APIRouter(dependencies=[Depends(require_user)])


@router.get("/books")
def book_list(
    request: Request,
    kw: str = "",
    cat: int = 0,
    avail: int = 0,
    page: int = 1,
    sort: str = "",
    dir: str = "",
):
    result = book_service.list_books(
        keyword=kw,
        category_id=cat or None,
        only_available=bool(avail),
        page=page,
        sort=sort or None,
        dir=dir or None,
    )
    return render(
        request,
        "books/list.html",
        result=result,
        categories=book_service.list_categories(),
        sort_options=book_service.BOOK_FIELD_LABEL,
        kw=kw,
        cat=cat,
        avail=avail,
        sort=result["sort"],
        dir=result["dir"],
        params={"kw": kw, "cat": cat or "", "avail": avail or "",
                "sort": sort, "dir": dir},
    )


@router.get("/books/{book_id}")
def book_detail(request: Request, book_id: int):
    book = book_service.get_book(book_id)
    if not book:
        raise BusinessError("图书不存在或已被删除", status=404)
    user = get_current_user(request)
    if book["status"] != "ON_SHELF" and not (user and user.is_admin):
        # 列表、检索、作者/出版社维度页都隐藏了下架书，详情页也不能靠猜 URL 绕过
        raise BusinessError("图书不存在或已下架", status=404)
    return render(
        request,
        "books/detail.html",
        book=book,
        similar=search_service.similar_books(book_id),
        user=user,
    )


# ---------------------------------------------------------------------------
# 作者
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
        "books/authors.html",
        result=result,
        authors=result["rows"],
        options=book_service.author_filter_options(),
        kw=kw,
        country=country,
        cat=cat,
        sort=result["sort"],
        dir=result["dir"],
        # 表头链接要原样带上当前筛选条件，否则一点排序筛选就丢了
        params={"kw": kw, "country": country, "cat": cat or "",
                "sort": sort, "dir": dir},
    )


@router.get("/authors/{author_id}")
def author_detail(request: Request, author_id: int):
    user = get_current_user(request)
    include_off = bool(user and user.is_admin)
    author = catalog_service.author_profile(author_id, include_off_shelf=include_off)
    if not author:
        raise BusinessError("作者不存在", status=404)
    return render(
        request,
        "books/author_detail.html",
        author=author,
        works=catalog_service.author_works(author_id, include_off_shelf=include_off),
        include_off_shelf=include_off,
    )


# ---------------------------------------------------------------------------
# 出版社（由 book.publisher 聚合，不是独立表）
# ---------------------------------------------------------------------------
@router.get("/publishers")
def publisher_list(
    request: Request,
    kw: str = "",
    cat: int = 0,
    on_shelf: int = 0,
    sort: str = "",
    dir: str = "",
    page: int = 1,
):
    user = get_current_user(request)
    include_off = bool(user and user.is_admin)
    result = catalog_service.list_publishers(
        keyword=kw or None,
        category_id=cat or None,
        sort=sort or None,
        dir=dir or None,
        only_on_shelf=bool(on_shelf),
        page=page,
        include_off_shelf=include_off,
    )
    return render(
        request,
        "books/publishers.html",
        result=result,
        rows=result["rows"],
        categories=book_service.list_categories(),
        kw=kw,
        cat=cat,
        on_shelf=on_shelf,
        sort=result["sort"],
        dir=result["dir"],
        params={"kw": kw, "cat": cat or "", "on_shelf": on_shelf or "",
                "sort": sort, "dir": dir},
    )


@router.get("/publishers/{publisher:path}")
def publisher_detail(request: Request, publisher: str):
    publisher = (publisher or "").strip()
    user = get_current_user(request)
    include_off = bool(user and user.is_admin)
    profile = catalog_service.publisher_profile(
        publisher, include_off_shelf=include_off
    )
    if not profile:
        raise BusinessError("出版社不存在或已无馆藏图书", status=404)
    books = catalog_service.publisher_books(publisher)
    if not include_off:
        books = [b for b in books if b["status"] == "ON_SHELF"]
    return render(
        request,
        "books/publisher_detail.html",
        publisher=profile,
        books=books,
        include_off_shelf=include_off,
    )
