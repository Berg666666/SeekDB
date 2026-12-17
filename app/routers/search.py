"""智能找书：中文语义检索 + 结构化过滤。

检索同样需要登录：查询文本与命中的馆藏都属于读者隐私。
"""

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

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


def _validate_year_range(year_from, year_to):
    for label, year in (("起始年", year_from), ("结束年", year_to)):
        if year and not 1000 <= year <= 2100:
            raise BusinessError(f"{label}必须在 1000~2100 之间")
    if year_from and year_to and year_from > year_to:
        raise BusinessError("年代范围无效：起始年不能晚于结束年")
    return (year_from or None, year_to or None)


@router.get("/search")
def search_page(
    request: Request,
    q: str = "",
    cat: int = 0,
    avail: int = 0,
    year_from: int = 0,
    year_to: int = 0,
):
    categories = book_service.list_categories()
    _validate_category(categories, cat)
    year_from_value, year_to_value = _validate_year_range(year_from, year_to)
    result = search_service.semantic_search(
        q,
        category_id=cat or None,
        only_available=bool(avail),
        year_from=year_from_value,
        year_to=year_to_value,
    )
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
        avail=avail,
        year_from=year_from,
        year_to=year_to,
    )


@router.post("/search/image")
def search_by_image(
    request: Request,
    image: UploadFile = File(...),
    cat: int = Form(0),
    avail: int = Form(0),
    year_from: int = Form(0),
    year_to: int = Form(0),
):
    categories = book_service.list_categories()
    _validate_category(categories, cat)
    year_from_value, year_to_value = _validate_year_range(year_from, year_to)
    try:
        data = image.file.read(settings.image_upload_max_bytes + 1)
    finally:
        image.file.close()
    if len(data) > settings.image_upload_max_bytes:
        raise BusinessError(
            f"图片不能超过 {settings.image_upload_max_bytes // (1024 * 1024)} MB"
        )
    vector = image_embedding_service.embed_query_image(data)
    result = search_service.image_search(
        vector,
        category_id=cat or None,
        only_available=bool(avail),
        year_from=year_from_value,
        year_to=year_to_value,
    )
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
        avail=avail,
        year_from=year_from,
        year_to=year_to,
    )
