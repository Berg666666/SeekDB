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

    return {"author_id": author_id, "name": name}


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

    return {"category_id": category_id, "name": name}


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
