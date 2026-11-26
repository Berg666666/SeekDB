"""图书查询与列表。

两点实现说明：
1. 关键字匹配作者名用 EXISTS 子查询而不是把 author 加进 JOIN 条件，
   否则「作者匹配」会把同一本书的其他作者行也带出来，计数与分页都会错；
2. 列表页统计 total 时走的是不含聚合的简化查询，避免 GROUP BY 让 COUNT 失真
   （这正是审查阶段 A4 被放大 5 倍的同一类陷阱）。
"""

import math

from .. import db
from ..config import settings

_LIST_COLUMNS = """
    b.book_id, b.title, c.name AS category, b.publisher, b.publish_year, b.price,
    b.total_copies, b.available_copies, b.cover_path, b.status,
    GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、') AS authors
"""

_LIST_GROUP_BY = """
    GROUP BY b.book_id, b.title, c.name, b.publisher, b.publish_year, b.price,
             b.total_copies, b.available_copies, b.cover_path, b.status
"""


def _escape_like(keyword):
    return (
        keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )


def _filters(keyword, category_id, only_available, include_off_shelf):
    """把可选条件写成 SQL 片段 + 参数，供列表与计数复用，保证口径一致。"""
    where = []
    params = {}
    if not include_off_shelf:
        where.append("b.status = 'ON_SHELF'")
    if keyword:
        where.append(
            "(b.title LIKE %(like)s OR b.publisher LIKE %(like)s"
            " OR EXISTS (SELECT 1 FROM book_author x"
            "            JOIN author ax ON ax.author_id = x.author_id"
            "            WHERE x.book_id = b.book_id AND ax.name LIKE %(like)s))"
        )
        params["like"] = f"%{_escape_like(keyword)}%"
    if category_id:
        where.append("b.category_id = %(cat)s")
        params["cat"] = category_id
    if only_available:
        where.append("b.available_copies > 0")
    return (" WHERE " + " AND ".join(where)) if where else "", params


def list_books(keyword=None, category_id=None, only_available=False,
               page=1, page_size=None, include_off_shelf=False):
    page_size = page_size or settings.page_size
    page = max(1, int(page or 1))
    keyword = (keyword or "").strip() or None

    where_sql, params = _filters(keyword, category_id, only_available, include_off_shelf)

    total = db.query_value(
        "SELECT COUNT(*) AS n FROM book b" + where_sql, params, default=0
    )
    pages = max(1, math.ceil(total / page_size))
    page = min(page, pages)

    rows = db.query_all(
        "SELECT " + _LIST_COLUMNS +
        " FROM book b"
        " JOIN category c ON c.category_id = b.category_id"
        " LEFT JOIN book_author ba ON ba.book_id = b.book_id"
        " LEFT JOIN author a ON a.author_id = ba.author_id" +
        where_sql + _LIST_GROUP_BY +
        " ORDER BY b.book_id LIMIT %(limit)s OFFSET %(offset)s",
        dict(params, limit=page_size, offset=(page - 1) * page_size),
    )

    return {
        "books": rows,
        "total": total,
        "page": page,
        "pages": pages,
        "page_size": page_size,
        "has_prev": page > 1,
        "has_next": page < pages,
    }


def get_book(book_id):
    book = db.query_one(
        """
        SELECT b.book_id, b.isbn, b.title, b.publisher, b.publish_year,
               b.category_id, c.name AS category, b.price, b.description,
               b.total_copies, b.available_copies, b.status, b.cover_path,
               b.source_book_code, b.created_at, b.updated_at,
               (SELECT COUNT(*) FROM book_embedding e WHERE e.book_id = b.book_id)
                   AS has_embedding,
               (SELECT COUNT(*) FROM borrow_record r WHERE r.book_id = b.book_id)
                   AS borrow_total
        FROM book b
        JOIN category c ON c.category_id = b.category_id
        WHERE b.book_id = %s
        """,
        (book_id,),
    )
    if not book:
        return None
    book["author_list"] = db.query_all(
        "SELECT a.author_id, a.name, a.country "
        "FROM book_author ba JOIN author a ON a.author_id = ba.author_id "
        "WHERE ba.book_id = %s ORDER BY ba.author_order",
        (book_id,),
    )
    return book


def list_categories():
    return db.query_all(
        "SELECT c.category_id, c.name, COUNT(b.book_id) AS book_count "
        "FROM category c LEFT JOIN book b ON b.category_id = c.category_id "
        "  AND b.status = 'ON_SHELF' "
        "GROUP BY c.category_id, c.name ORDER BY c.category_id"
    )


def list_authors(keyword=None):
    if keyword:
        return db.query_all(
            "SELECT a.author_id, a.name, a.country, COUNT(ba.book_id) AS book_count "
            "FROM author a LEFT JOIN book_author ba ON ba.author_id = a.author_id "
            "WHERE a.name LIKE %s "
            "GROUP BY a.author_id, a.name, a.country ORDER BY a.name",
            (f"%{_escape_like(keyword)}%",),
        )
    return db.query_all(
        "SELECT a.author_id, a.name, a.country, COUNT(ba.book_id) AS book_count "
        "FROM author a LEFT JOIN book_author ba ON ba.author_id = a.author_id "
        "GROUP BY a.author_id, a.name, a.country ORDER BY a.name"
    )


def hot_books(limit=8):
    """热门榜：按累计借阅次数排序，只统计在架图书。"""
    return db.query_all(
        "SELECT b.book_id, b.title, c.name AS category, b.available_copies, "
        "       COUNT(r.borrow_id) AS borrow_count "
        "FROM book b "
        "JOIN category c ON c.category_id = b.category_id "
        "LEFT JOIN borrow_record r ON r.book_id = b.book_id "
        "WHERE b.status = 'ON_SHELF' "
        "GROUP BY b.book_id, b.title, c.name, b.available_copies "
        "ORDER BY borrow_count DESC, b.book_id LIMIT %s",
        (limit,),
    )
