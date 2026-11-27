"""模板环境与统一渲染入口。

render() 把每个页面都要的上下文（当前用户、一次性提示、系统名）收敛到一处，
路由里只关心业务数据，不必重复传这些公共项。
"""

from pathlib import Path
from urllib.parse import urlencode

from fastapi.templating import Jinja2Templates

from .config import settings
from .csrf import get_token, hidden_field
from .deps import get_current_user
from .security import pop_flash, safe_referer_path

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


def _clean_params(params):
    return {k: v for k, v in (params or {}).items() if v not in (None, "")}


def sort_url(path, params, field):
    """生成「按该字段排序」的链接，同时保留当前筛选条件。

    点击已升序的列会切到降序，其余情况一律先给升序，
    这样同一个列点两次就能看到两个方向，不需要额外的方向下拉框。
    """
    clean = _clean_params(params)
    if clean.get("sort") == field and (clean.get("dir") or "asc").lower() == "asc":
        clean["dir"] = "desc"
    else:
        clean["dir"] = "asc"
    clean["sort"] = field
    return f"{path}?{urlencode(clean)}"


def sort_indicator(params, field):
    """当前排序列的方向箭头；非当前排序列返回空。"""
    p = _clean_params(params)
    if p.get("sort") != field:
        return ""
    return "▼" if (p.get("dir") or "asc").lower() == "desc" else "▲"


def _filter_url(path, params, key, value=None):
    """构造「切换单个筛选条件」的链接，其余条件保持不变。

    value 为 None 表示清除该条件；页码会被丢弃（筛选变了就该回到第 1 页）。
    """
    clean = _clean_params(params)
    clean.pop("page", None)
    if value is None or value == "":
        clean.pop(key, None)
    else:
        clean[key] = value
    return f"{path}?{urlencode(clean)}" if clean else path


def _page_url(path, params, page):
    clean = _clean_params(params)
    clean.pop("page", None)
    if page and int(page) > 1:
        clean["page"] = int(page)
    return f"{path}?{urlencode(clean)}" if clean else path


templates.env.filters["money"] = _money
templates.env.filters["date"] = _date
templates.env.filters["cover_url"] = _cover_url
templates.env.globals["sort_url"] = sort_url
templates.env.globals["sort_indicator"] = sort_indicator
templates.env.globals["filter_url"] = _filter_url
templates.env.globals["page_url"] = _page_url
# 每个 POST 表单都要带令牌；暴露成全局函数，模板里写 {{ csrf_field(request) }}
templates.env.globals["csrf_field"] = hidden_field
templates.env.globals["csrf_token"] = get_token


def _parent_of(path):
    """当前页的「上一级」页面，作为返回键在没有可用来源页时的回落目标。

    表单提交失败/重定向回来时 referer 会等于本页，历史里也可能没有上一页
    （从书签直接打开），这时按路径层级推一个合理的父页面，
    比什么都不显示或退回原页更有用。

    首页、后台看板、登录/登出/改密页都返回 None：
    - 首页与看板的「上一级」是首页，而首页对管理员又会重定向回看板；
    - 登录页的「上一级」也是首页，而首页对未登录用户又重定向回登录页。
    指过去都是一个点了没反应的环，宁可少一个按钮也不给假按钮。
    """
    if not path or path in ("/", "/admin"):
        return None
    if path in ("/login", "/logout", "/password"):
        # 登录页/改密页的「上一级」是首页，而首页对未登录用户又重定向回登录页，
        # 指过去就是个点不动的环。
        return None
    if path.startswith("/admin/books"):
        return "/admin/books" if path != "/admin/books" else "/admin"
    if path.startswith("/admin/readers"):
        return "/admin/readers" if path != "/admin/readers" else "/admin"
    if path.startswith("/admin/authors"):
        return "/admin/authors" if path != "/admin/authors" else "/admin"
    if path.startswith("/admin/categories"):
        return "/admin/categories" if path != "/admin/categories" else "/admin"
    if path.startswith("/admin/"):
        return "/admin"
    if path.startswith("/authors/"):
        return "/authors"
    if path.startswith("/publishers/"):
        return "/publishers"
    if path.startswith("/books/"):
        return "/books"
    return "/"


def _back_target(request):
    """来源页；用于顶部「返回」键。

    只有「本站、非当前页、不是登录/登出页」的来源才可用，
    否则按钮会变成点了没反应的死键（或把人送回登录页）。
    来源页不可用时回落到父页面；父页面也没有就不渲染按钮。
    """
    return (
        safe_referer_path(
            request, None, allow_self=False, block=("/login", "/logout")
        )
        or _parent_of(request.url.path)
    )


# 这些页面一律不渲染顶部「返回」键，**与 referer 无关**。
#
# 只靠 _parent_of 返回 None 是不够的：用户从图书详情点「登录后借阅」进登录页、
# 或者被 AuthRequired 从 /admin 踢回登录页时，浏览器会带上一个站内 referer，
# 于是登录页顶上就出现了「← 返回」——点回去要么回到需要登录才能看的页面
# （再被踢回登录页，绕圈），要么回到一屏已过期的表单。登录页的出路应该是
# 「登录」或「回首页」，不该有第三条。
NO_BACK_PATHS = frozenset({"/login", "/logout"})


def render(request, template_name, status_code=200, back_default=None,
           hide_back=False, **context):
    context["current_user"] = context.get("current_user") or get_current_user(request)
    context["flashes"] = pop_flash(request)
    context["app_name"] = settings.app_name
    context["app_version"] = settings.app_version
    explicit = context.pop("back_target", None)
    if hide_back or request.url.path in NO_BACK_PATHS:
        # 页面自带返回/首页按钮时（如错误页）显式关掉顶部返回键，
        # 否则同一屏会并列出现两个「返回」；
        # 登录/登出页同样关掉，见 NO_BACK_PATHS 的说明。
        explicit = None
    elif explicit is None:
        explicit = back_default or _back_target(request)
    context["back_target"] = explicit
    return templates.TemplateResponse(
        request, template_name, context, status_code=status_code
    )

