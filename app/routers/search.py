"""智能找书：中文语义检索 + 结构化过滤。"""

from fastapi import APIRouter, Request

from ..services import book_service, search_service
from ..templating import render

router = APIRouter()


@router.get("/search")
def search_page(request: Request, q: str = "", cat: int = 0):
    result = search_service.semantic_search(q, category_id=cat or None)
    return render(
        request,
        "search.html",
        result=result,
        categories=book_service.list_categories(),
        q=q,
        cat=cat,
    )
