"""语义检索与相似推荐。

实现要点（都是实测踩出来的）：

1. **两段式查询**。HNSW 近似检索必须在最外层 `ORDER BY Cosine_distance(...) APPROXIMATE`
   才能生效，而展示又需要 `GROUP_CONCAT` 聚合作者（GROUP BY 会破坏该排序）。
   因此先只查「book_id + 相似度」拿到候选，再按 id 取详情并在 Python 里恢复顺序。
2. **不能用子查询当查询向量**，否则报 1235（只接受向量列 + 向量字面量）。
3. 只返回 `status='ON_SHELF'`：下架/删除的书不能被检索到，
   体现"智能功能必须绑定业务数据"。
"""

from .. import db
from ..config import settings
from . import embedding_service

_CANDIDATE_SQL = """
    SELECT e.book_id, ROUND(1 - Cosine_distance(e.embedding, %(vec)s), 4) AS score
    FROM book_embedding e
    JOIN book b ON b.book_id = e.book_id
    WHERE b.status = 'ON_SHELF'
    {extra}
    ORDER BY Cosine_distance(e.embedding, %(vec)s) APPROXIMATE
    LIMIT %(limit)s
"""

_DETAIL_SQL = """
    SELECT b.book_id, b.title, c.name AS category, b.publisher, b.publish_year,
           b.available_copies, b.total_copies, b.cover_path,
           GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、') AS authors
    FROM book b
    JOIN category c ON c.category_id = b.category_id
    LEFT JOIN book_author ba ON ba.book_id = b.book_id
    LEFT JOIN author a ON a.author_id = ba.author_id
    WHERE b.book_id IN ({placeholders})
    GROUP BY b.book_id, b.title, c.name, b.publisher, b.publish_year,
             b.available_copies, b.total_copies, b.cover_path
"""


def _filter_clause(category_id=None, exclude_book_id=None,
                   only_available=False, year_from=None, year_to=None):
    """按业务字段构造过滤子句；返回的 SQL 始终由服务端拼接，仅参数走占位符。"""
    clauses = []
    params = {}
    if category_id:
        clauses.append("AND b.category_id = %(cat)s")
        params["cat"] = category_id
    if exclude_book_id:
        clauses.append("AND b.book_id <> %(exclude)s")
        params["exclude"] = exclude_book_id
    if only_available:
        clauses.append("AND b.available_copies > 0")
    if year_from:
        clauses.append("AND b.publish_year >= %(year_from)s")
        params["year_from"] = year_from
    if year_to:
        clauses.append("AND b.publish_year <= %(year_to)s")
        params["year_to"] = year_to
    return (" ".join(clauses) + " ") if clauses else "", params


def _top_candidates(vec_literal, limit, category_id=None, exclude_book_id=None,
                    only_available=False, year_from=None, year_to=None):
    extra, params = _filter_clause(
        category_id=category_id,
        exclude_book_id=exclude_book_id,
        only_available=only_available,
        year_from=year_from,
        year_to=year_to,
    )
    params.update({"vec": vec_literal, "limit": limit})
    return db.query_all(_CANDIDATE_SQL.format(extra=extra), params)


def _hydrate(candidates):
    """按候选顺序补齐图书详情，保持相似度排序。"""
    if not candidates:
        return []
    ids = [c["book_id"] for c in candidates]
    placeholders = ",".join(["%s"] * len(ids))
    rows = db.query_all(_DETAIL_SQL.format(placeholders=placeholders), tuple(ids))
    by_id = {r["book_id"]: r for r in rows}
    items = []
    for c in candidates:
        row = by_id.get(c["book_id"])
        if row is None:
            continue
        row["score"] = c["score"]
        items.append(row)
    return items


def semantic_search(query, category_id=None, limit=None, threshold=None,
                    only_available=False, year_from=None, year_to=None):
    """中文语义找书。取 limit+5 条再按阈值过滤，避免刚好被 LIMIT 截断。"""
    query = (query or "").strip()
    limit = limit or settings.semantic_top_k
    threshold = settings.semantic_threshold if threshold is None else threshold
    if not query:
        return {"query": "", "books": [], "dropped": 0, "threshold": threshold}

    vec = embedding_service.query_vector_literal(query)
    candidates = _top_candidates(
        vec, limit + 5,
        category_id=category_id,
        only_available=only_available,
        year_from=year_from,
        year_to=year_to,
    )
    kept = [c for c in candidates if float(c["score"]) >= threshold]
    books = _hydrate(kept[:limit])
    return {
        "query": query,
        "books": books,
        "dropped": len(candidates) - len(kept),
        "threshold": threshold,
    }


def similar_books(book_id, limit=6, threshold=None):
    """相似图书推荐：以该书自身的向量作为查询向量。"""
    vec = embedding_service.get_vector_literal(book_id)
    if not vec:
        return []
    threshold = settings.semantic_threshold if threshold is None else threshold
    candidates = _top_candidates(vec, limit + 5, exclude_book_id=book_id)
    kept = [c for c in candidates if float(c["score"]) >= threshold]
    return _hydrate(kept[:limit])


def image_search(vector_literal, category_id=None, limit=None, threshold=None,
                 only_available=False, year_from=None, year_to=None):
    """Find on-shelf books by visual similarity to an uploaded image vector."""
    limit = limit or settings.semantic_top_k
    threshold = (
        settings.image_similarity_threshold if threshold is None else threshold
    )
    extra, params = _filter_clause(
        category_id=category_id,
        only_available=only_available,
        year_from=year_from,
        year_to=year_to,
    )
    params.update({
        "vec": vector_literal,
        "model": settings.image_model_name,
        "limit": limit + 5,
    })
    candidates = db.query_all(
        """
        SELECT e.book_id, ROUND(1 - Cosine_distance(e.embedding, %(vec)s), 4) AS score
        FROM book_image_embedding e
        JOIN book b ON b.book_id = e.book_id
        WHERE b.status = 'ON_SHELF' AND e.model_name = %(model)s
        """
        + extra
        + """
        ORDER BY Cosine_distance(e.embedding, %(vec)s) APPROXIMATE
        LIMIT %(limit)s
        """,
        params,
    )
    kept = [candidate for candidate in candidates
            if float(candidate["score"]) >= threshold]
    return {
        "books": _hydrate(kept[:limit]),
        "dropped": len(candidates) - len(kept),
        "threshold": threshold,
    }
