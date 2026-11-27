"""列表排序：白名单映射。

前端只能传「字段键」（如 `due_date`），真正的 SQL 片段由服务端字典给出。
原因很直接：`ORDER BY` 不能用参数占位符（`ORDER BY %s` 会被当成常量排序，
等于没排），只能用字符串拼接，那就必须把可拼接的集合收敛成白名单。
未登记的键一律回落到默认排序，未知方向按 asc 处理，不会抛异常打断页面。

`tiebreak` 用来打破并列（通常是主键），否则同值行的顺序由数据库自由决定，
翻页或刷新时可能抖动——"看起来随机跳"的列表往往就是漏了稳定次序。
"""


class Sorter:
    def __init__(self, fields, default, default_dir="asc", tiebreak=None):
        if default not in fields:
            raise ValueError(f"默认排序键必须在白名单内：{default}")
        self.fields = dict(fields)
        self.default = default
        self.default_dir = default_dir
        self.tiebreak = tiebreak

    def is_valid(self, sort):
        """前端传来的排序键是否在白名单内。

        用来区分「没传排序」与「传了非法键」：两者都应走默认次序，
        但默认次序不一定等于 `fields[default]`（借阅列表的默认是
        「在借优先 + 应还日期」这个复合序），所以调用方需要先问一句。
        """
        return (sort or "").strip().lower() in self.fields

    def resolve(self, sort=None, direction=None):
        """返回 (实际字段键, 实际方向, ORDER BY 子句)。"""
        key = (sort or "").strip().lower()
        if key not in self.fields:
            key = self.default

        wanted = (direction or "").strip().lower()
        if wanted in ("asc", "desc"):
            dirn = wanted
        else:
            dirn = self.default_dir if key == self.default else "asc"

        clause = f"{self.fields[key]} {dirn.upper()}"
        if self.tiebreak:
            clause += f", {self.tiebreak}"
        return key, dirn, clause


# ---------------------------------------------------------------------------
# 借阅记录
# ---------------------------------------------------------------------------
BORROW_SORTER = Sorter(
    {
        "id": "borrow_id",
        "reader": "reader_name",
        "book": "book_title",
        "borrow_date": "borrow_date",
        "due_date": "due_date",
        "status": "status",
        "overdue": "overdue_days",
        "fine": "fine_amount",
    },
    # 默认沿用原行为：在借优先，再按应还日期
    default="borrow_date",
    default_dir="desc",
    tiebreak="borrow_id DESC",
)

# ---------------------------------------------------------------------------
# 读者
# ---------------------------------------------------------------------------
READER_SORTER = Sorter(
    {
        "reader_no": "reader_no",
        "name": "reader_name",
        "max_borrow": "max_borrow",
        "active": "active_borrow",
        "total": "total_borrow",
        "overdue": "overdue_borrow",
        "fine": "unpaid_fine",
        "expire": "expire_date",
    },
    default="reader_no",
    default_dir="asc",
    tiebreak="reader_id",
)

# ---------------------------------------------------------------------------
# 作者
# ---------------------------------------------------------------------------
AUTHOR_SORTER = Sorter(
    {
        "name": "a.name",
        "country": "a.country",
        "books": "book_count",
    },
    default="name",
    default_dir="asc",
    tiebreak="a.author_id",
)

# ---------------------------------------------------------------------------
# 出版社（由 book.publisher 聚合而来，没有独立表）
# ---------------------------------------------------------------------------
PUBLISHER_SORTER = Sorter(
    {
        "name": "publisher",
        "titles": "title_total",
        "on_shelf": "title_on_shelf",
        "copies": "copy_total",
        "year": "last_year",
    },
    default="titles",
    default_dir="desc",
    tiebreak="publisher",
)

# ---------------------------------------------------------------------------
# 图书列表（读者端）
# ---------------------------------------------------------------------------
BOOK_SORTER = Sorter(
    {
        "id": "b.book_id",
        "title": "b.title",
        "year": "b.publish_year",
        "price": "b.price",
        "available": "b.available_copies",
        "publisher": "b.publisher",
    },
    default="id",
    default_dir="asc",
    tiebreak="b.book_id",
)

# ---------------------------------------------------------------------------
# 操作日志
# ---------------------------------------------------------------------------
LOG_SORTER = Sorter(
    {
        "time": "l.log_id",
        "action": "l.action",
        "user": "u.username",
        "target": "l.target_type",
    },
    default="time",
    default_dir="desc",
    tiebreak="l.log_id DESC",
)


def page_window(total, page, page_size):
    """统一分页窗口：越界回落到最后一页，返回可直接进模板的字典。"""
    page_size = max(1, int(page_size or 1))
    total = max(0, int(total or 0))
    pages = max(1, -(-total // page_size))       # 向上取整
    page = min(max(1, int(page or 1)), pages)
    return {
        "page": page,
        "pages": pages,
        "page_size": page_size,
        "total": total,
        "has_prev": page > 1,
        "has_next": page < pages,
        "offset": (page - 1) * page_size,
    }