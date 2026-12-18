"""作者与类别的维护。

两个都涉及「被引用就不能删」的外键约束（`fk_ba_author`、`fk_book_category` 均为
ON DELETE RESTRICT）。这里不依赖数据库抛 1451，而是先查引用数给出可读提示，
因为 1451 的原始信息（`Cannot delete or update a parent row`）对使用者毫无意义。

删除策略：
  作者  被图书引用时拒绝删除，提示引用了几本书
  类别  被图书引用时拒绝删除；`parent_id` 是 ON DELETE SET NULL，
        所以删除父类别会把子类别的 parent_id 置空（当前 9 类均为一级，未启用）
"""

from .. import db
from ..errors import BusinessError
from . import log_service


# ---------------------------------------------------------------------------
# 作者
# ---------------------------------------------------------------------------
def _clean_name(raw, label="作者名", max_len=60):
    name = (raw or "").strip()
    if not name:
        raise BusinessError(f"{label}不能为空")
    if len(name) > max_len:
        raise BusinessError(f"{label}最多 {max_len} 个字符")
    return name


def _clean_country(raw):
    country = (raw or "").strip()
    if len(country) > 30:
        raise BusinessError("国别最多 30 个字符")
    return country or None


def _clean_bio(raw):
    bio = (raw or "").strip()
    if len(bio) > 300:
        raise BusinessError("作者简介最多 300 个字符")
    return bio or None


def get_author(author_id):
    return db.query_one(
        "SELECT a.author_id, a.name, a.country, a.bio, "
        "       (SELECT COUNT(*) FROM book_author x WHERE x.author_id = a.author_id) "
        "           AS book_count "
        "FROM author a WHERE a.author_id = %s",
        (author_id,),
    )


def create_author(form, operator_id, ip=None):
    name = _clean_name(form.get("name"))
    country = _clean_country(form.get("country"))
    bio = _clean_bio(form.get("bio"))

    with db.transaction() as cur:
        cur.execute("SELECT author_id FROM author WHERE name = %s", (name,))
        if cur.fetchone():
            raise BusinessError(f"作者「{name}」已存在")
        cur.execute(
            "INSERT INTO author (name, country, bio) VALUES (%s, %s, %s)",
            (name, country, bio),
        )
        author_id = cur.lastrowid
        log_service.write(
            cur, operator_id, "AUTHOR_CREATE", "author", author_id, f"name={name}", ip
        )
    return {"author_id": author_id, "name": name}


def update_author(author_id, form, operator_id, ip=None):
    name = _clean_name(form.get("name"))
    country = _clean_country(form.get("country"))
    bio = _clean_bio(form.get("bio"))

    with db.transaction() as cur:
        cur.execute(
            "SELECT name FROM author WHERE author_id = %s FOR UPDATE", (author_id,)
        )
        old = cur.fetchone()
        if not old:
            raise BusinessError("作者不存在", status=404)

        cur.execute(
            "SELECT author_id FROM author WHERE name = %s AND author_id <> %s",
            (name, author_id),
        )
        if cur.fetchone():
            raise BusinessError(f"作者「{name}」已存在，不能重名")

        cur.execute(
            "UPDATE author SET name = %s, country = %s, bio = %s WHERE author_id = %s",
            (name, country, bio, author_id),
        )
        log_service.write(
            cur, operator_id, "AUTHOR_UPDATE", "author", author_id,
            f"name={old['name']}→{name}", ip,
        )

        affected = []
        if old["name"] != name:
            cur.execute(
                "SELECT book_id FROM book_author WHERE author_id = %s "
                "ORDER BY book_id",
                (author_id,),
            )
            affected = [r["book_id"] for r in cur.fetchall()]

    return {
        "author_id": author_id,
        "name": name,
        "affected_book_ids": affected,
    }


def delete_author(author_id, operator_id, ip=None):
    with db.transaction() as cur:
        cur.execute(
            "SELECT name FROM author WHERE author_id = %s FOR UPDATE", (author_id,)
        )
        author = cur.fetchone()
        if not author:
            raise BusinessError("作者不存在", status=404)

        cur.execute(
            "SELECT COUNT(*) AS n FROM book_author WHERE author_id = %s", (author_id,)
        )
        used = cur.fetchone()["n"]
        if used:
            raise BusinessError(
                f"作者「{author['name']}」还有 {used} 本图书，不能删除。"
                "请先在这些图书里移除该作者"
            )

        cur.execute("DELETE FROM author WHERE author_id = %s", (author_id,))
        log_service.write(
            cur, operator_id, "AUTHOR_DELETE", "author", author_id,
            f"name={author['name']}", ip,
        )
    return {"author_id": author_id, "name": author["name"]}


def books_of_author(author_id):
    return db.query_all(
        "SELECT b.book_id, b.title, b.status, ba.author_order "
        "FROM book_author ba JOIN book b ON b.book_id = ba.book_id "
        "WHERE ba.author_id = %s ORDER BY b.title",
        (author_id,),
    )


# ---------------------------------------------------------------------------
# 类别
# ---------------------------------------------------------------------------
def get_category(category_id):
    return db.query_one(
        "SELECT c.category_id, c.name, c.parent_id, c.description, "
        "       (SELECT COUNT(*) FROM book b WHERE b.category_id = c.category_id) "
        "           AS book_count "
        "FROM category c WHERE c.category_id = %s",
        (category_id,),
    )


def create_category(form, operator_id, ip=None):
    name = _clean_name(form.get("name"), "类别名", 30)
    description = (form.get("description") or "").strip() or None
    if description and len(description) > 200:
        raise BusinessError("类别说明最多 200 个字符")

    with db.transaction() as cur:
        cur.execute("SELECT category_id FROM category WHERE name = %s", (name,))
        if cur.fetchone():
            raise BusinessError(f"类别「{name}」已存在")
        cur.execute(
            "INSERT INTO category (name, parent_id, description) VALUES (%s, NULL, %s)",
            (name, description),
        )
        category_id = cur.lastrowid
        log_service.write(
            cur, operator_id, "CATEGORY_CREATE", "category", category_id,
            f"name={name}", ip,
        )
    return {"category_id": category_id, "name": name}


def update_category(category_id, form, operator_id, ip=None):
    name = _clean_name(form.get("name"), "类别名", 30)
    description = (form.get("description") or "").strip() or None
    if description and len(description) > 200:
        raise BusinessError("类别说明最多 200 个字符")

    with db.transaction() as cur:
        cur.execute(
            "SELECT name FROM category WHERE category_id = %s FOR UPDATE",
            (category_id,),
        )
        old = cur.fetchone()
        if not old:
            raise BusinessError("类别不存在", status=404)

        cur.execute(
            "SELECT category_id FROM category WHERE name = %s AND category_id <> %s",
            (name, category_id),
        )
        if cur.fetchone():
            raise BusinessError(f"类别「{name}」已存在，不能重名")

        cur.execute(
            "UPDATE category SET name = %s, description = %s WHERE category_id = %s",
            (name, description, category_id),
        )
        log_service.write(
            cur, operator_id, "CATEGORY_UPDATE", "category", category_id,
            f"name={old['name']}→{name}", ip,
        )

        affected = []
        if old["name"] != name:
            cur.execute(
                "SELECT book_id FROM book WHERE category_id = %s ORDER BY book_id",
                (category_id,),
            )
            affected = [r["book_id"] for r in cur.fetchall()]

    return {
        "category_id": category_id,
        "name": name,
        "affected_book_ids": affected,
    }


def delete_category(category_id, operator_id, ip=None):
    with db.transaction() as cur:
        cur.execute(
            "SELECT name FROM category WHERE category_id = %s FOR UPDATE",
            (category_id,),
        )
        category = cur.fetchone()
        if not category:
            raise BusinessError("类别不存在", status=404)

        cur.execute(
            "SELECT COUNT(*) AS n FROM book WHERE category_id = %s", (category_id,)
        )
        used = cur.fetchone()["n"]
        if used:
            raise BusinessError(
                f"类别「{category['name']}」下还有 {used} 种图书，不能删除。"
                "请先把这些图书改到其他类别"
            )

        cur.execute("DELETE FROM category WHERE category_id = %s", (category_id,))
        log_service.write(
            cur, operator_id, "CATEGORY_DELETE", "category", category_id,
            f"name={category['name']}", ip,
        )
    return {"category_id": category_id, "name": category["name"]}


def list_categories_with_usage():
    """类别维护列表：带品种数、总册数、在架数，便于判断能否删除。"""
    return db.query_all(
        "SELECT c.category_id, c.name, c.description, "
        "       COUNT(b.book_id)                      AS title_count, "
        "       COALESCE(SUM(b.total_copies), 0)      AS copy_count, "
        "       COALESCE(SUM(b.available_copies), 0)  AS available_count "
        "FROM category c LEFT JOIN book b ON b.category_id = c.category_id "
        "GROUP BY c.category_id, c.name, c.description ORDER BY c.category_id"
    )


# ---------------------------------------------------------------------------
# 作者作品库
# ---------------------------------------------------------------------------
def author_profile(author_id, include_off_shelf=True):
    """作者详情：档案 + 作品统计。

    include_off_shelf=False 时（普通读者视角）所有统计只计在架图书，
    避免下架图书通过品种/馆藏等汇总数字泄露。
    """
    book_cond = "" if include_off_shelf else " AND b.status = 'ON_SHELF'"
    category_cond = "" if include_off_shelf else " AND b2.status = 'ON_SHELF'"
    row = db.query_one(
        f"""
        SELECT a.author_id, a.name, a.country, a.bio,
               COUNT(b.book_id)                                    AS title_total,
               COALESCE(SUM(CASE WHEN b.status = 'ON_SHELF'
                                 THEN 1 ELSE 0 END), 0)            AS title_on_shelf,
               COALESCE(SUM(b.total_copies), 0)                    AS copy_total,
               COALESCE(SUM(b.available_copies), 0)                AS copy_available,
               MIN(b.publish_year)                                 AS first_year,
               MAX(b.publish_year)                                 AS last_year,
               (SELECT GROUP_CONCAT(DISTINCT c2.name ORDER BY c2.name SEPARATOR '、')
                  FROM book_author x2 JOIN book b2 ON b2.book_id = x2.book_id
                  JOIN category c2 ON c2.category_id = b2.category_id
                 WHERE x2.author_id = a.author_id{category_cond}) AS categories
        FROM author a
        LEFT JOIN book_author ba ON ba.author_id = a.author_id
        LEFT JOIN book b ON b.book_id = ba.book_id{book_cond}
        WHERE a.author_id = %s
        GROUP BY a.author_id, a.name, a.country, a.bio
        """,
        (author_id,),
    )
    return row


def author_works(author_id, include_off_shelf=True):
    """作者作品清单（含署名顺序、库存、封面、类别）。"""
    where = "" if include_off_shelf else " AND b.status = 'ON_SHELF'"
    return db.query_all(
        """
        SELECT b.book_id, b.title, b.isbn, b.publisher, b.publish_year, b.price,
               b.description, b.status, b.total_copies, b.available_copies,
               b.cover_path, c.name AS category, ba.author_order,
               GROUP_CONCAT(a2.name ORDER BY ba2.author_order SEPARATOR '、')
                   AS all_authors
        FROM book_author ba
        JOIN book b ON b.book_id = ba.book_id
        JOIN category c ON c.category_id = b.category_id
        LEFT JOIN book_author ba2 ON ba2.book_id = b.book_id
        LEFT JOIN author a2 ON a2.author_id = ba2.author_id
        WHERE ba.author_id = %s""" + where +
        """
        GROUP BY b.book_id, b.title, b.isbn, b.publisher, b.publish_year, b.price,
                 b.description, b.status, b.total_copies, b.available_copies,
                 b.cover_path, c.name, ba.author_order
        ORDER BY b.publish_year DESC, b.title
        """,
        (author_id,),
    )


# ---------------------------------------------------------------------------
# 出版社（由 book.publisher 聚合，没有独立表）
# ---------------------------------------------------------------------------
# 为什么不做 publisher 表：
#   素材库（assets/book_library/books.json）里出版社只是书目上的一个属性，
#   没有出版社的地址、联系方式等可录入信息。凭空建一张只有名字的表，
#   再让 book.publisher_id 外键指向它，并不能带来任何约束收益
#   （名字规范化可以在导入期做），反而要为 100 本书补一次数据迁移。
#   因此这里按「统计视图 + 聚合查询」的方式提供出版社维度，
#   口径与作者页一致：统计全部图书，展示时标注上架状态。

def _publisher_base(include_off_shelf=True):
    category_cond = "" if include_off_shelf else " AND b2.status = 'ON_SHELF'"
    return f"""
    SELECT b.publisher AS publisher,
           COUNT(*)                                        AS title_total,
           SUM(CASE WHEN b.status = 'ON_SHELF' THEN 1 ELSE 0 END) AS title_on_shelf,
           COALESCE(SUM(b.total_copies), 0)                AS copy_total,
           COALESCE(SUM(b.available_copies), 0)            AS copy_available,
           COUNT(DISTINCT b.category_id)                   AS category_count,
           MIN(b.publish_year)                             AS first_year,
           MAX(b.publish_year)                             AS last_year,
           (SELECT GROUP_CONCAT(DISTINCT c2.name ORDER BY c2.name SEPARATOR '、')
              FROM book b2 JOIN category c2 ON c2.category_id = b2.category_id
             WHERE b2.publisher = b.publisher{category_cond}) AS categories
    FROM book b
"""


def list_publishers(keyword=None, category_id=None, sort=None, dir=None,
                    only_on_shelf=False, page=1, page_size=20,
                    include_off_shelf=True):
    """出版社信息库：按出版社聚合品种、册数、类别覆盖与出版年跨度。

    `only_on_shelf` 用来只看「还有在架图书」的出版社，
    否则读者点进去可能看到空列表。
    `include_off_shelf=False`（读者视角）时汇总口径只统计在架图书。

    分页放在聚合之后：`page_window` 拿到的必须是「出版社家数」，
    不能是 book 表行数，否则页码会多出一大截空白页。
    """
    from ..sorting import PUBLISHER_SORTER, page_window
    from .book_service import _escape_like

    where, params = [], {}
    if not include_off_shelf:
        where.append("b.status = 'ON_SHELF'")
    if keyword:
        where.append("b.publisher LIKE %(kw)s")
        params["kw"] = f"%{_escape_like(keyword)}%"
    if category_id:
        where.append("b.category_id = %(cat)s")
        params["cat"] = category_id
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    # 用完整聚合表达式而不是 SELECT 别名：
    # 计数子查询里只 SELECT 了 b.publisher，别名 title_on_shelf 在它的
    # SELECT 列表中并不存在，`HAVING title_on_shelf > 0` 会报
    # 1054 Unknown column 'title_on_shelf' in 'having clause'（实测）。
    # 表达式在两条查询里都成立，语义仍是「先聚合、再筛掉没有在架图书的出版社」。
    having = (
        " HAVING SUM(CASE WHEN b.status = 'ON_SHELF' THEN 1 ELSE 0 END) > 0"
        if only_on_shelf else ""
    )
    total = db.query_value(
        "SELECT COUNT(*) AS n FROM (SELECT b.publisher FROM book b" + where_sql +
        " GROUP BY b.publisher" + having + ") t",
        params, default=0,
    )
    win = page_window(total, page, page_size)

    key, dirn, order = PUBLISHER_SORTER.resolve(sort, dir)
    rows = db.query_all(
        _publisher_base(include_off_shelf) + where_sql
        + " GROUP BY b.publisher" + having +
        " ORDER BY " + order +
        " LIMIT %(limit)s OFFSET %(offset)s",
        dict(params, limit=win["page_size"], offset=win["offset"]),
    )
    return {"rows": rows, "sort": key, "dir": dirn, **win}


def publisher_profile(publisher, include_off_shelf=True):
    """单个出版社的汇总；读者视角只统计在架图书。"""
    cond = "" if include_off_shelf else " AND b.status = 'ON_SHELF'"
    return db.query_one(
        _publisher_base(include_off_shelf)
        + " WHERE b.publisher = %s" + cond + " GROUP BY b.publisher",
        (publisher,),
    )


def publisher_books(publisher):
    """该出版社的书目清单。"""
    return db.query_all(
        """
        SELECT b.book_id, b.title, b.isbn, b.publish_year, b.price, b.description,
               b.status, b.total_copies, b.available_copies, b.cover_path,
               c.name AS category,
               GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、') AS authors
        FROM book b
        JOIN category c ON c.category_id = b.category_id
        LEFT JOIN book_author ba ON ba.book_id = b.book_id
        LEFT JOIN author a ON a.author_id = ba.author_id
        WHERE b.publisher = %s
        GROUP BY b.book_id, b.title, b.isbn, b.publish_year, b.price, b.description,
                 b.status, b.total_copies, b.available_copies, b.cover_path, c.name
        ORDER BY b.publish_year DESC, b.title
        """,
        (publisher,),
    )
