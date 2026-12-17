"""图书查询、列表与维护（新增 / 修改 / 下架 / 删除）。

两点实现说明：
1. 关键字匹配作者名用 EXISTS 子查询而不是把 author 加进 JOIN 条件，
   否则「作者匹配」会把同一本书的其他作者行也带出来，计数与分页都会错；
2. 列表页统计 total 时走的是不含聚合的简化查询，避免 GROUP BY 让 COUNT 失真
   （这正是审查阶段 A4 被放大 5 倍的同一类陷阱）；
3. 维护类操作全部走 `db.transaction()`，并在事务内 `FOR UPDATE` 锁住 book 行，
   保证「调整总册数」与并发的借还操作不会互相覆盖。
"""

import hashlib
import math

from .. import db
from ..config import settings
from ..errors import BusinessError

_LIST_COLUMNS = """
    b.book_id, b.title, c.name AS category, b.publisher, b.publish_year, b.price,
    b.total_copies, b.available_copies, b.cover_path, b.status,
    GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、') AS authors
"""

_LIST_GROUP_BY = """
    GROUP BY b.book_id, b.title, c.name, b.publisher, b.publish_year, b.price,
             b.total_copies, b.available_copies, b.cover_path, b.status
"""

STATUS_LABEL = {"ON_SHELF": "在架", "OFF_SHELF": "已下架"}
# 状态变更动作的说法与状态名不同（"上架"/"下架"），单独放一组避免拼出「已已下架」
STATUS_ACTION = {"ON_SHELF": "上架", "OFF_SHELF": "下架"}
DESCRIPTION_MAX = 600

# 图书列表排序键 → 下拉展示文案（与 sorting.BOOK_SORTER 的键一一对应）
BOOK_FIELD_LABEL = {
    "id": "入库顺序",
    "title": "书名",
    "year": "出版年",
    "price": "定价",
    "available": "可借册数",
    "publisher": "出版社",
}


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
               page=1, page_size=None, include_off_shelf=False,
               sort=None, dir=None):
    """读者端图书列表。

    `sort` 走 `BOOK_SORTER` 白名单。价格有 NULL（素材库缺定价），
    升序时 MySQL 会把 NULL 排在最前，看起来像"0 元"；所以价格列单独
    用 `price IS NULL` 先兜一次，把未知价格沉到最后。
    """
    from ..sorting import BOOK_SORTER

    page_size = page_size or settings.page_size
    page = max(1, int(page or 1))
    keyword = (keyword or "").strip() or None

    where_sql, params = _filters(keyword, category_id, only_available, include_off_shelf)

    total = db.query_value(
        "SELECT COUNT(*) AS n FROM book b" + where_sql, params, default=0
    )
    pages = max(1, math.ceil(total / page_size))
    page = min(page, pages)

    key, dirn, order = BOOK_SORTER.resolve(sort, dir)
    if key == "price":
        order = f"b.price IS NULL, {order}"

    rows = db.query_all(
        "SELECT " + _LIST_COLUMNS +
        " FROM book b"
        " JOIN category c ON c.category_id = b.category_id"
        " LEFT JOIN book_author ba ON ba.book_id = b.book_id"
        " LEFT JOIN author a ON a.author_id = ba.author_id" +
        where_sql + _LIST_GROUP_BY +
        " ORDER BY " + order +
        " LIMIT %(limit)s OFFSET %(offset)s",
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
        "sort": key,
        "dir": dirn,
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


def list_authors(keyword=None, country=None, category_id=None, sort=None, dir=None,
                 page=1, page_size=24):
    """作者列表：支持按国别、类别筛选与排序，分页。

    `book_count` 统计的是该作者关联的全部图书（含已下架）。
    「下架」只是不可借阅，不影响作者维度的事实统计。

    作者有 112 位，一次全量渲染会让页面很长且首屏变慢，因此分页。
    页大小取 24（4 列 × 6 行的整数倍），比 10/20 更接近一屏能扫完的量。
    """
    from ..sorting import AUTHOR_SORTER, page_window

    where, params = [], {}
    if keyword:
        where.append("a.name LIKE %(kw)s")
        params["kw"] = f"%{_escape_like(keyword)}%"
    if country:
        # 空国别（未登记）单独用 country IS NULL 表达，不能靠 = ''
        if country == "__none__":
            where.append("(a.country IS NULL OR a.country = '')")
        else:
            where.append("a.country = %(country)s")
            params["country"] = country
    if category_id:
        where.append(
            "EXISTS (SELECT 1 FROM book_author x JOIN book bx ON bx.book_id = x.book_id"
            "        WHERE x.author_id = a.author_id AND bx.category_id = %(cat)s)"
        )
        params["cat"] = category_id

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    # 总数要单独查：分组后的行数不能直接用原表的 COUNT(*)
    total = db.query_value(
        "SELECT COUNT(*) AS n FROM author a" + where_sql, params, default=0
    )
    win = page_window(total, page, page_size)

    key, dirn, order = AUTHOR_SORTER.resolve(sort, dir)
    rows = db.query_all(
        "SELECT a.author_id, a.name, a.country, COUNT(ba.book_id) AS book_count "
        "FROM author a LEFT JOIN book_author ba ON ba.author_id = a.author_id" +
        where_sql +
        " GROUP BY a.author_id, a.name, a.country"
        " ORDER BY " + order +
        " LIMIT %(limit)s OFFSET %(offset)s",
        dict(params, limit=win["page_size"], offset=win["offset"]),
    )
    return {"rows": rows, "sort": key, "dir": dirn, **win}


def author_filter_options():
    """筛选下拉的可选值：国别列表（附人数）与类别列表。"""
    countries = db.query_all(
        "SELECT COALESCE(NULLIF(country, ''), '__none__') AS value, COUNT(*) AS count "
        "FROM author GROUP BY value ORDER BY count DESC, value"
    )
    for c in countries:
        c["label"] = "未登记" if c["value"] == "__none__" else c["value"]
    return {
        "countries": countries,
        "categories": list_category_options(),
    }


def hot_books(limit=8):
    """读者首页热门榜：复用后台统计实现，并按读者可见性过滤为在架图书。"""
    from .stats_service import top_books

    return top_books(limit, on_shelf_only=True)


# ---------------------------------------------------------------------------
# 维护：表单数据准备
# ---------------------------------------------------------------------------
_VERSION_FIELDS = (
    "book_id", "isbn", "title", "publisher", "publish_year", "category_id",
    "price", "description", "total_copies", "available_copies", "status",
    "cover_path", "updated_at",
)


def _book_version(row, author_ids):
    """由完整可编辑字段与作者顺序生成版本戳。

    只比较 updated_at（秒级）无法识别同一秒内的并发修改，也无法识别
    只改作者关系、book 行字段未变的情况，因此把字段快照一起纳入哈希。
    """
    def text(value):
        return "" if value is None else str(value)

    parts = [text(row.get(name)) for name in _VERSION_FIELDS]
    parts.append(",".join(str(author_id) for author_id in author_ids))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def get_book_for_edit(book_id):
    """编辑页需要 book 原始值 + 已选作者 id 列表 + 乐观锁版本戳。"""
    book = db.query_one(
        "SELECT book_id, isbn, title, publisher, publish_year, category_id, price, "
        "       description, total_copies, available_copies, status, cover_path, "
        "       updated_at "
        "FROM book WHERE book_id = %s",
        (book_id,),
    )
    if not book:
        return None
    book["author_ids"] = [
        r["author_id"]
        for r in db.query_all(
            "SELECT author_id FROM book_author WHERE book_id = %s ORDER BY author_order",
            (book_id,),
        )
    ]
    book["author_names"] = [
        r["name"]
        for r in db.query_all(
            "SELECT a.name FROM book_author ba JOIN author a ON a.author_id = ba.author_id "
            "WHERE ba.book_id = %s ORDER BY ba.author_order",
            (book_id,),
        )
    ]
    book["version"] = _book_version(book, book["author_ids"])
    return book


def list_author_options(selected_ids=None):
    """作者下拉选项。

    已选作者按**其署名顺序**排在前面，其余按姓名排序。
    这是必须的：HTML `<select multiple>` 提交时按 DOM 顺序给值，
    若选项一律按姓名排序，那么任何一次无关的「保存」都会把
    book_author.author_order 静默打乱（实测过：甲、乙 变成 乙、甲）。
    """
    rows = db.query_all("SELECT author_id, name, country FROM author ORDER BY name")
    if not selected_ids:
        return rows
    by_id = {r["author_id"]: r for r in rows}
    ordered = [by_id[i] for i in selected_ids if i in by_id]
    ordered_ids = {r["author_id"] for r in ordered}
    return ordered + [r for r in rows if r["author_id"] not in ordered_ids]


def list_category_options():
    return db.query_all(
        "SELECT category_id, name FROM category ORDER BY category_id"
    )


# ---------------------------------------------------------------------------
# 维护：入参校验
# ---------------------------------------------------------------------------
def _to_int(value, label, minimum=None, maximum=None, default=None):
    raw = ("" if value is None else str(value)).strip()
    if not raw:
        if default is None:
            raise BusinessError(f"{label}不能为空")
        return default
    try:
        number = int(raw)
    except ValueError:
        raise BusinessError(f"{label}必须是整数") from None
    if minimum is not None and number < minimum:
        raise BusinessError(f"{label}不能小于 {minimum}")
    if maximum is not None and number > maximum:
        raise BusinessError(f"{label}不能大于 {maximum}")
    return number


def _to_price(value):
    raw = ("" if value is None else str(value)).strip()
    if not raw:
        return None
    try:
        price = round(float(raw), 2)
    except ValueError:
        raise BusinessError("定价必须是数字") from None
    if price < 0:
        raise BusinessError("定价不能为负数")
    if price > 99999.99:
        raise BusinessError("定价超出允许范围")
    return price


def _norm_isbn(value):
    # ISBN 允许带连字符与空格书写，入库前统一去掉
    isbn = "".join(ch for ch in (value or "") if ch not in "- \t")
    if not isbn:
        raise BusinessError("ISBN 不能为空")
    if not isbn.isdigit():
        raise BusinessError("ISBN 只能由数字组成（可含连字符，如 978-7-5366-9293-0）")
    if len(isbn) not in (10, 13):
        raise BusinessError(f"ISBN 应为 10 位或 13 位数字，当前 {len(isbn)} 位")
    return isbn


def _text(value, label, max_len, required=True):
    text = (value or "").strip()
    if not text:
        if required:
            raise BusinessError(f"{label}不能为空")
        return None
    if len(text) > max_len:
        raise BusinessError(f"{label}最多 {max_len} 个字符，当前 {len(text)} 个")
    return text


def normalize_payload(form):
    """把表单值整理成可直接入库的 dict，所有校验集中在这里。

    form 可以是 dict 或多重字典；author_ids 允许重复提交（多选）。
    """
    def get(key):
        value = form.get(key)
        if isinstance(value, (list, tuple)):
            return value[0] if value else ""
        return value

    payload = {
        "isbn": _norm_isbn(get("isbn")),
        "title": _text(get("title"), "书名", 150),
        "publisher": _text(get("publisher"), "出版社", 80),
        "publish_year": _to_int(get("publish_year"), "出版年", 1000, 2100),
        "category_id": _to_int(get("category_id"), "类别", 1),
        "price": _to_price(get("price")),
        "description": _text(get("description"), "内容简介", DESCRIPTION_MAX),
        "total_copies": _to_int(get("total_copies"), "总册数", 1, 9999, default=1),
        "cover_path": _text(get("cover_path"), "封面路径", 120, required=False),
        "status": (get("status") or "ON_SHELF").strip(),
    }
    if payload["status"] not in STATUS_LABEL:
        raise BusinessError("状态只能是「在架」或「已下架」")
    return payload


def _form_values(form, key):
    """取表单字段的全部值。

    必须用 getlist：Starlette 的 `FormData` 是 MultiDict，
    `.get()` 对多选字段只返回**第一个**值，
    直接用它会把「多选作者」静默丢成一位（实测过）。
    """
    if hasattr(form, "getlist"):
        return [v for v in form.getlist(key) if str(v).strip()]
    value = form.get(key)
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [v for v in value if str(v).strip()]
    return [value] if str(value).strip() else []


def _parse_author_ids(form):
    ids = []
    for item in _form_values(form, "author_ids"):
        try:
            author_id = int(str(item).strip())
        except ValueError:
            raise BusinessError("作者选择有误，请刷新页面重试") from None
        if author_id not in ids:
            ids.append(author_id)
    return ids


def _parse_new_authors(form):
    """从「新作者」输入框解析作者名，支持中英文逗号、顿号、分号、换行分隔。"""
    raw = "，".join(str(v) for v in _form_values(form, "new_authors"))
    if not raw:
        return []
    for sep in ("，", "、", ";", "；", "\n", "\r", "\t"):
        raw = raw.replace(sep, ",")
    names = []
    for part in raw.split(","):
        name = part.strip()
        if name and name not in names:
            names.append(name)
    return names


# ---------------------------------------------------------------------------
# 维护：写操作（cur 由调用方事务提供，便于与向量同步/日志同事务编排）
# ---------------------------------------------------------------------------
def _assert_isbn_free(cur, isbn, exclude_book_id=None):
    sql = "SELECT book_id FROM book WHERE isbn = %s"
    params = [isbn]
    if exclude_book_id:
        sql += " AND book_id <> %s"
        params.append(exclude_book_id)
    cur.execute(sql, tuple(params))
    row = cur.fetchone()
    if row:
        raise BusinessError(f"ISBN {isbn} 已被图书 #{row['book_id']} 使用")


def _assert_category_exists(cur, category_id):
    cur.execute("SELECT name FROM category WHERE category_id = %s", (category_id,))
    row = cur.fetchone()
    if not row:
        raise BusinessError("所选类别不存在，请刷新页面重试")
    return row["name"]


def _resolve_authors(cur, author_ids, new_names):
    """校验已选作者存在，并按需创建新作者；返回按署名顺序排好的 id 列表。"""
    ordered = []
    for author_id in author_ids:
        cur.execute("SELECT name FROM author WHERE author_id = %s", (author_id,))
        if not cur.fetchone():
            raise BusinessError(f"作者 #{author_id} 不存在，请刷新页面重试")
        ordered.append(author_id)

    for name in new_names:
        if len(name) > 60:
            raise BusinessError(f"作者名最多 60 个字符：{name[:20]}…")
        cur.execute("SELECT author_id FROM author WHERE name = %s", (name,))
        row = cur.fetchone()
        if row:
            # 同名作者直接复用，不重复建档；已在列表里就跳过
            author_id = row["author_id"]
            if author_id in ordered:
                continue
        else:
            cur.execute(
                "INSERT INTO author (name, country) VALUES (%s, NULL)", (name,)
            )
            author_id = cur.lastrowid
        ordered.append(author_id)

    if not ordered:
        raise BusinessError("至少需要一位作者")
    return ordered


def _rewrite_book_authors(cur, book_id, author_ids):
    cur.execute("DELETE FROM book_author WHERE book_id = %s", (book_id,))
    cur.executemany(
        "INSERT INTO book_author (book_id, author_id, author_order) "
        "VALUES (%s, %s, %s)",
        [(book_id, aid, idx + 1) for idx, aid in enumerate(author_ids)],
    )


def create_book(form, operator_id, ip=None):
    """新增图书：与作者关联、审计日志同事务；向量由调用方在提交后同步。"""
    from . import log_service

    payload = normalize_payload(form)
    author_ids = _parse_author_ids(form)
    new_names = _parse_new_authors(form)

    with db.transaction() as cur:
        _assert_isbn_free(cur, payload["isbn"])
        _assert_category_exists(cur, payload["category_id"])
        ordered = _resolve_authors(cur, author_ids, new_names)

        cur.execute(
            "INSERT INTO book (isbn, title, publisher, publish_year, category_id, "
            "                  price, description, total_copies, available_copies, "
            "                  status, cover_path) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                payload["isbn"], payload["title"], payload["publisher"],
                payload["publish_year"], payload["category_id"], payload["price"],
                payload["description"], payload["total_copies"],
                payload["total_copies"], payload["status"], payload["cover_path"],
            ),
        )
        book_id = cur.lastrowid
        _rewrite_book_authors(cur, book_id, ordered)
        log_service.write(
            cur, operator_id, "BOOK_CREATE", "book", book_id,
            f"title={payload['title']} copies={payload['total_copies']}", ip,
        )

    return {
        "book_id": book_id,
        "title": payload["title"],
        "cover_path": payload["cover_path"],
    }


def update_book(book_id, form, operator_id, ip=None):
    """修改图书。

    两件事：
    1. 总册数变化时按差额同步 available_copies，保持库存不变量；
    2. **乐观锁**：表单必须带着打开页面时的版本戳（expected_version），
       若数据库里的版本已经变了（别人在此期间改过），直接拒绝；缺失版本戳
       同样拒绝，不能靠省略字段退化成无校验的全字段覆盖写。

    第 2 点修的是一个实测出来的真缺陷：这个表单是「全字段覆盖写」，
    管理员 A 打开编辑页后，B 改了简介并保存，A 再只改库存提交，
    会把 B 的简介**静默覆盖回旧值**（丢失更新）。加上版本校验后，
    A 会收到「该书已被他人修改，请刷新后重试」，而不是无声地踩掉别人的修改。
    """
    from . import log_service

    payload = normalize_payload(form)
    author_ids = _parse_author_ids(form)
    new_names = _parse_new_authors(form)
    expected = _form_values(form, "expected_version")
    expected = expected[0].strip() if expected else ""
    legacy_expected = _form_values(form, "expected_updated_at")
    legacy_expected = legacy_expected[0].strip() if legacy_expected else ""
    if not expected and not legacy_expected:
        raise BusinessError(
            "缺少页面版本信息，请刷新编辑页面后重试",
            hint="编辑表单必须携带打开页面时的版本戳",
        )
    changed = []

    with db.transaction() as cur:
        cur.execute(
            "SELECT book_id, isbn, title, publisher, publish_year, category_id, "
            "       price, description, total_copies, available_copies, status, "
            "       cover_path, updated_at "
            "FROM book WHERE book_id = %s FOR UPDATE",
            (book_id,),
        )
        old = cur.fetchone()
        if not old:
            raise BusinessError("图书不存在或已被删除", status=404)

        cur.execute(
            "SELECT author_id FROM book_author WHERE book_id = %s "
            "ORDER BY author_order",
            (book_id,),
        )
        old_author_ids = [r["author_id"] for r in cur.fetchall()]

        if expected:
            current = _book_version(old, old_author_ids)
            if current != expected:
                raise BusinessError(
                    "该图书在他处已被修改，为避免覆盖他人改动，请刷新页面后重试",
                    hint="页面版本与当前版本不一致",
                )
        else:
            current = old["updated_at"].strftime("%Y-%m-%d %H:%M:%S")
            if current != legacy_expected:
                raise BusinessError(
                    "该图书在他处已被修改，为避免覆盖他人改动，请刷新页面后重试",
                    hint=f"页面版本 {legacy_expected} / 当前版本 {current}",
                )

        _assert_isbn_free(cur, payload["isbn"], exclude_book_id=book_id)
        _assert_category_exists(cur, payload["category_id"])
        ordered = _resolve_authors(cur, author_ids, new_names)

        # 在借册数 = 总册 - 可借；总册数不能低于在借数，否则 available_copies 会变负
        on_loan = old["total_copies"] - old["available_copies"]
        if payload["total_copies"] < on_loan:
            raise BusinessError(
                f"当前有 {on_loan} 册在借，总册数不能少于 {on_loan} 册"
            )
        new_available = payload["total_copies"] - on_loan
        if new_available != old["available_copies"]:
            changed.append(
                f"total={old['total_copies']}→{payload['total_copies']} "
                f"available={old['available_copies']}→{new_available}"
            )

        cur.execute(
            "UPDATE book SET isbn = %s, title = %s, publisher = %s, "
            "       publish_year = %s, category_id = %s, price = %s, "
            "       description = %s, total_copies = %s, available_copies = %s, "
            "       status = %s, cover_path = %s "
            "WHERE book_id = %s",
            (
                payload["isbn"], payload["title"], payload["publisher"],
                payload["publish_year"], payload["category_id"], payload["price"],
                payload["description"], payload["total_copies"], new_available,
                payload["status"], payload["cover_path"], book_id,
            ),
        )
        _rewrite_book_authors(cur, book_id, ordered)
        log_service.write(
            cur, operator_id, "BOOK_UPDATE", "book", book_id,
            f"title={payload['title']}"
            + (f" {'; '.join(changed)}" if changed else ""), ip,
        )

    return {
        "book_id": book_id,
        "title": payload["title"],
        "description_changed": payload["description"] != old["description"],
        "cover_changed": payload["cover_path"] != old["cover_path"],
    }


STOCK_REASON_LABEL = {
    "PURCHASE": "新购入库",
    "RETURNED": "归还入库",
    "DAMAGED": "破损注销",
    "LOST": "盘点丢失",
    "OTHER": "其他",
}


# ---------------------------------------------------------------------------
# 库存调整（独立入口）
# ---------------------------------------------------------------------------
def adjust_stock(book_id, delta, reason, operator_id, ip=None):
    """增减库存，只动 `total_copies` / `available_copies`，不碰任何书目字段。

    为什么要有独立入口（实测发现的缺陷）：
      - 原来调库存必须走完整编辑表单（12 个字段），管理员只想「加 2 册」
        却要提交全部字段；任一书目字段校验不过（比如作者下拉没带上）
        库存调整就一起失败，报的还是「至少需要一位作者」这种不相干的错；
      - 完整表单是「全字段覆盖写」，只改库存会把别人刚改的简介静默覆盖（丢失更新）。

    `delta` 用**增量**而不是绝对值：
       librarian 的思维是「加 2 册」「破损 1 册」，不是「现在一共几册」。
       用增量可以天然避免覆盖他人并发改动（不需要版本戳）。

    三条边界：
      delta > 0  入库，必须有原因（新购/归还）
      delta < 0  出库，不能减掉正在外借的册数（available + delta >= 0）
      结果 total 至少为 1，否则这本书就"没有馆藏"了，应改用下架/删除
    """
    from . import log_service

    try:
        delta = int(str(delta).strip())
    except (TypeError, ValueError):
        raise BusinessError("调整数量必须是整数") from None
    if delta == 0:
        raise BusinessError("调整数量不能为 0")
    if abs(delta) > 999:
        raise BusinessError("单次调整不能超过 999 册")
    if reason not in STOCK_REASON_LABEL:
        raise BusinessError("请选择调整原因")

    with db.transaction() as cur:
        cur.execute(
            "SELECT title, total_copies, available_copies, status "
            "FROM book WHERE book_id = %s FOR UPDATE",
            (book_id,),
        )
        book = cur.fetchone()
        if not book:
            raise BusinessError("图书不存在或已被删除", status=404)

        new_total = book["total_copies"] + delta
        new_available = book["available_copies"] + delta

        if new_total < 1:
            raise BusinessError(
                f"《{book['title']}》当前馆藏 {book['total_copies']} 册，"
                f"不能再减少 {-delta} 册；如需清空请改用「下架」或「删除」"
            )
        if new_total > 9999:
            raise BusinessError("馆藏总册数上限为 9999 册")
        if new_available < 0:
            on_loan = book["total_copies"] - book["available_copies"]
            raise BusinessError(
                f"《{book['title']}》有 {on_loan} 册在借，"
                f"最多只能减少 {book['available_copies']} 册（在架部分）"
            )

        cur.execute(
            "UPDATE book SET total_copies = %s, available_copies = %s "
            "WHERE book_id = %s",
            (new_total, new_available, book_id),
        )
        log_service.write(
            cur, operator_id, "STOCK_ADJUST", "book", book_id,
            f"title={book['title']} "
            f"total={book['total_copies']}→{new_total} "
            f"available={book['available_copies']}→{new_available} "
            f"delta={delta:+d} reason={reason}", ip,
        )

    return {
        "book_id": book_id,
        "title": book["title"],
        "delta": delta,
        "total_copies": new_total,
        "available_copies": new_available,
        "reason": reason,
        "reason_label": STOCK_REASON_LABEL[reason],
    }


def set_book_status(book_id, status, operator_id, ip=None):
    """上架 / 下架。下架只在架状态变化，不动库存（在借的书仍可正常归还）。"""
    from . import log_service

    if status not in STATUS_LABEL:
        raise BusinessError("状态参数无效")

    with db.transaction() as cur:
        cur.execute(
            "SELECT title, status FROM book WHERE book_id = %s FOR UPDATE",
            (book_id,),
        )
        book = cur.fetchone()
        if not book:
            raise BusinessError("图书不存在或已被删除", status=404)
        if book["status"] == status:
            raise BusinessError(
                f"《{book['title']}》已经是「{STATUS_LABEL[status]}」状态"
            )

        cur.execute("UPDATE book SET status = %s WHERE book_id = %s", (status, book_id))
        log_service.write(
            cur, operator_id, f"BOOK_{status}", "book", book_id,
            f"title={book['title']} from={book['status']} to={status}", ip,
        )

    return {"book_id": book_id, "title": book["title"], "status": status}


def delete_book(book_id, operator_id, ip=None):
    """物理删除。

    `fk_br_book` 是 ON DELETE RESTRICT，有借阅历史就删不掉；这里先查再给可读提示，
    引导管理员改用「下架」（下架后读者端不可检索、不可借，历史记录仍然完整）。
    """
    from . import log_service

    with db.transaction() as cur:
        cur.execute(
            "SELECT title, total_copies, available_copies FROM book "
            "WHERE book_id = %s FOR UPDATE",
            (book_id,),
        )
        book = cur.fetchone()
        if not book:
            raise BusinessError("图书不存在或已被删除", status=404)

        cur.execute(
            "SELECT COUNT(*) AS n FROM borrow_record WHERE book_id = %s", (book_id,)
        )
        history = cur.fetchone()["n"]
        if history:
            raise BusinessError(
                f"《{book['title']}》有 {history} 条借阅历史，不能删除。"
                "请改用「下架」，历史记录会完整保留"
            )

        cur.execute("DELETE FROM book WHERE book_id = %s", (book_id,))
        log_service.write(
            cur, operator_id, "BOOK_DELETE", "book", book_id,
            f"title={book['title']}", ip,
        )

    return {"book_id": book_id, "title": book["title"]}


# ---------------------------------------------------------------------------
# 管理员用：含下架书的列表（带借阅/在借统计）
# ---------------------------------------------------------------------------
def admin_list_books(keyword=None, category_id=None, status=None,
                     page=1, page_size=20, sort=None, dir=None):
    """后台图书列表：可按书名/出版年/库存/品种排序。"""
    from ..sorting import BOOK_SORTER

    page_size = page_size or settings.page_size
    page = max(1, int(page or 1))
    keyword = (keyword or "").strip() or None

    where, params = [], {}
    if keyword:
        where.append(
            "(b.title LIKE %(like)s OR b.isbn LIKE %(like)s"
            " OR b.publisher LIKE %(like)s"
            " OR EXISTS (SELECT 1 FROM book_author x"
            "            JOIN author ax ON ax.author_id = x.author_id"
            "            WHERE x.book_id = b.book_id AND ax.name LIKE %(like)s))"
        )
        params["like"] = f"%{_escape_like(keyword)}%"
    if category_id:
        where.append("b.category_id = %(cat)s")
        params["cat"] = category_id
    if status in STATUS_LABEL:
        where.append("b.status = %(st)s")
        params["st"] = status
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    total = db.query_value(
        "SELECT COUNT(*) AS n FROM book b" + where_sql, params, default=0
    )
    pages = max(1, math.ceil(total / page_size))
    page = min(page, pages)

    key, dirn, order = BOOK_SORTER.resolve(sort, dir)
    if key == "price":
        order = f"b.price IS NULL, {order}"

    rows = db.query_all(
        "SELECT b.book_id, b.isbn, b.title, c.name AS category, b.publisher, "
        "       b.publish_year, b.price, b.total_copies, b.available_copies, "
        "       b.status, b.updated_at, "
        "       (SELECT COUNT(*) FROM borrow_record r WHERE r.book_id = b.book_id) "
        "           AS borrow_total, "
        "       (SELECT COUNT(*) FROM book_embedding e WHERE e.book_id = b.book_id) "
        "           AS has_embedding, "
        "       GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、') AS authors "
        "FROM book b "
        "JOIN category c ON c.category_id = b.category_id "
        "LEFT JOIN book_author ba ON ba.book_id = b.book_id "
        "LEFT JOIN author a ON a.author_id = ba.author_id" +
        where_sql +
        " GROUP BY b.book_id, b.isbn, b.title, c.name, b.publisher, b.publish_year, "
        "          b.price, b.total_copies, b.available_copies, b.status, b.updated_at "
        " ORDER BY " + order +
        " LIMIT %(limit)s OFFSET %(offset)s",
        dict(params, limit=page_size, offset=(page - 1) * page_size),
    )

    return {
        "books": rows, "total": total, "page": page, "pages": pages,
        "has_prev": page > 1, "has_next": page < pages,
        "sort": key, "dir": dirn,
    }
