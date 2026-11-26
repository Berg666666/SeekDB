"""模板环境与统一渲染入口。

render() 把每个页面都要的上下文（当前用户、一次性提示、系统名）收敛到一处，
路由里只关心业务数据，不必重复传这些公共项。
"""

from pathlib import Path

from fastapi.templating import Jinja2Templates

from .config import settings
from .deps import get_current_user
from .security import pop_flash

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _money(value):
    if value is None or value == "":
        return "—"
    return f"¥{float(value):.2f}"


def _date(value):
    if not value:
        return "—"
    return value.strftime("%Y-%m-%d")


def _cover_url(path):
    """book.cover_path 存的是素材库内相对路径（covers/B001.jpg），
    /covers 已挂载到 assets/book_library/covers，这里只取文件名。"""
    if not path:
        return None
    return "/covers/" + path.rsplit("/", 1)[-1]


templates.env.filters["money"] = _money
templates.env.filters["date"] = _date
templates.env.filters["cover_url"] = _cover_url


def render(request, template_name, status_code=200, **context):
    context["current_user"] = context.get("current_user") or get_current_user(request)
    context["flashes"] = pop_flash(request)
    context["app_name"] = settings.app_name
    context["app_version"] = settings.app_version
    return templates.TemplateResponse(
        request, template_name, context, status_code=status_code
    )
