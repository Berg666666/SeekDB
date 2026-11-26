"""图书列表与详情。"""

from fastapi import APIRouter, Request

from ..deps import get_current_user
from ..errors import BusinessError
from ..services import book_service, search_service
from ..templating import render

router = APIRouter()


@router.get("/books")
def book_list(
    request: Request,
    kw: str = "",
    cat: int = 0,
    avail: int = 0,
    page: int = 1,
):
    result = book_service.list_books(
        keyword=kw,
        category_id=cat or None,
        only_available=bool(avail),
        page=page,
    )
    return render(
        request,
        "books/list.html",
        result=result,
        categories=book_service.list_categories(),
        kw=kw,
        cat=cat,
        avail=avail,
    )


@router.get("/books/{book_id}")
def book_detail(request: Request, book_id: int):
    book = book_service.get_book(book_id)
    if not book:
        raise BusinessError("图书不存在或已被删除", status=404)
    return render(
        request,
        "books/detail.html",
        book=book,
        similar=search_service.similar_books(book_id),
        user=get_current_user(request),
    )


@router.get("/authors")
def author_list(request: Request, kw: str = ""):
    return render(
        request, "books/authors.html", authors=book_service.list_authors(kw), kw=kw
    )
