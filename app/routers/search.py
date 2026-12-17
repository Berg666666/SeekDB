"""智能找书：中文语义检索 + 结构化过滤。

检索同样需要登录：查询文本与命中的馆藏都属于读者隐私。
"""

from fastapi import APIRouter, Depends, File, Request, UploadFile

from ..config import settings
from ..deps import require_user
from ..errors import BusinessError
from ..services import book_service, image_embedding_service, search_service
from ..templating import render

router = APIRouter(dependencies=[Depends(require_user)])


def _validate_category(categories, cat):
    if cat and not any(category["category_id"] == cat for category in categories):
        raise BusinessError(
            f"类别 #{cat} 不存在",
            hint="请从「限定类别」下拉框中选择已有类别",
        )


@router.get("/search")
def search_page(request: Request, q: str = "", cat: int = 0):
    categories = book_service.list_categories()
    _validate_category(categories, cat)
    result = search_service.semantic_search(q, category_id=cat or None)
    return render(
        request,
        "search.html",
        result=result,
        image_result=None,
        image_name="",
        image_upload_max_mb=settings.image_upload_max_bytes // (1024 * 1024),
        categories=categories,
        q=q,
        cat=cat,
    )


@router.post("/search/image")
def search_by_image(
    request: Request,
    image: UploadFile = File(...),
    cat: int = 0,
):
    categories = book_service.list_categories()
    _validate_category(categories, cat)
    try:
        data = image.file.read(settings.image_upload_max_bytes + 1)
    finally:
        image.file.close()
    if len(data) > settings.image_upload_max_bytes:
        raise BusinessError(
            f"图片不能超过 {settings.image_upload_max_bytes // (1024 * 1024)} MB"
        )
    vector = image_embedding_service.embed_query_image(data)
    result = search_service.image_search(vector, category_id=cat or None)
    return render(
        request,
        "search.html",
        result={"query": "", "books": [], "dropped": 0, "threshold": 0},
        image_result=result,
        image_name=image.filename or "上传图片",
        image_upload_max_mb=settings.image_upload_max_bytes // (1024 * 1024),
        categories=categories,
        q="",
        cat=cat,
    )
