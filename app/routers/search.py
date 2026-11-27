"""智能找书：中文语义检索 + 结构化过滤。"""

from fastapi import APIRouter, Request

from ..errors import BusinessError
from ..services import book_service, search_service
from ..templating import render

router = APIRouter()


@router.get("/search")
def search_page(request: Request, q: str = "", cat: int = 0):
    categories = book_service.list_categories()
    # 类别不存在时不能说「相似度低于阈值」——那是另一回事。
    # 用已取到的类别列表直接判断，不额外查库。
    if cat and not any(c["category_id"] == cat for c in categories):
        raise BusinessError(
            f"类别 #{cat} 不存在",
            hint="请从「限定类别」下拉框中选择已有类别",
        )
    result = search_service.semantic_search(q, category_id=cat or None)
    return render(
        request,
        "search.html",
        result=result,
        categories=categories,
        q=q,
        cat=cat,
    )
