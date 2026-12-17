"""语义向量：文本构造、编码、增量同步。

模型与编码封装复用 labs/embedding.py（实验 0 / 实验 3 已实测验证），
这里只补两件应用层需要的事：

1. 从**业务字段**构造 source_text —— 必须能由数据库独立重建，
   不能依赖 assets/ 下的素材文件，否则改简介后向量不会跟着变；
2. 增量同步 —— source_hash = SHA-256(source_text)，没变就不重算向量。

实测注意：seekdb 的 Cosine_distance 只接受「向量列 + 向量字面量」，
不接受子查询（报 1235 Using vector index without column ref or vector const expr is not supported）。
所以「相似图书」必须先把源书的 embedding 取出来当参数传回去。
"""

import hashlib
import sys
from functools import lru_cache
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from labs.embedding import (  # noqa: E402
    DIM,
    MODEL_NAME,
    embed_documents,
    embed_query,
    to_sql_vector,
)

from .. import db  # noqa: E402

SOURCE_TEXT_MAX = 900

_TEXT_SQL = """
    SELECT b.book_id, b.title, b.publisher, b.publish_year, c.name AS category, b.description,
           GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、') AS authors
    FROM book b
    JOIN category c ON c.category_id = b.category_id
    LEFT JOIN book_author ba ON ba.book_id = b.book_id
    LEFT JOIN author a ON a.author_id = ba.author_id
    WHERE b.book_id = %s
    GROUP BY b.book_id, b.title, b.publisher, b.publish_year, c.name, b.description
"""


def build_source_text(book):
    authors = book.get("authors") or "佚名"
    text = (
        f"书名：{book['title']}；作者：{authors}；类别：{book['category']}；"
        f"出版社：{book['publisher']}；出版年：{book['publish_year']}；"
        f"简介：{book['description']}"
    )
    return text[:SOURCE_TEXT_MAX]


def embed_document(text):
    return embed_documents([text])[0]


def ensure_embedding(book_id):
    """按需刷新单本书的向量；返回 True 表示确实重算了。"""
    row = db.query_one(_TEXT_SQL, (book_id,))
    if not row:
        return False
    text = build_source_text(row)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    current = db.query_value(
        "SELECT source_hash FROM book_embedding WHERE book_id = %s", (book_id,)
    )
    if current == digest:
        return False

    # 编码是耗时操作，放在事务之外，避免长事务阻塞借还
    vector = embed_document(text)
    db.execute(
        "INSERT INTO book_embedding "
        "(book_id, source_text, source_hash, model_name, dim, embedding) "
        "VALUES (%s, %s, %s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE source_text = VALUES(source_text), "
        "source_hash = VALUES(source_hash), model_name = VALUES(model_name), "
        "dim = VALUES(dim), embedding = VALUES(embedding), "
        "updated_at = CURRENT_TIMESTAMP",
        (book_id, text, digest, MODEL_NAME, DIM, to_sql_vector(vector)),
    )
    return True


def get_vector_literal(book_id):
    """取出某本书的向量字面量，供 Cosine_distance 当参数使用。"""
    return db.query_value(
        "SELECT embedding FROM book_embedding WHERE book_id = %s", (book_id,)
    )


# 查询向量缓存：同一句话反复搜索（演示、用户改筛选条件后重查）不必重复编码。
# 实测一次编码约 190ms，命中缓存后趋近 0；查询文本→向量是纯函数映射，
# 进程内不变，因此缓存无需失效逻辑。lru_cache 在 CPython 下线程安全。
QUERY_CACHE_SIZE = 128

# 缓存的是「向量字面量」而不是浮点列表：SQL 直接用它，省掉每次拼接字符串。
# 单条约 5KB，128 条约 640KB，可以接受。


@lru_cache(maxsize=QUERY_CACHE_SIZE)
def _query_literal_cached(text):
    return to_sql_vector(embed_query(text))


def cache_info():
    """给回归/诊断用：返回查询向量缓存的命中统计。"""
    info = _query_literal_cached.cache_info()
    return {
        "hits": info.hits,
        "misses": info.misses,
        "size": info.currsize,
        "maxsize": info.maxsize,
    }


def clear_query_cache():
    _query_literal_cached.cache_clear()


def query_vector_literal(text):
    """把查询文本编码成 seekdb 向量字面量（带 LRU 缓存）。"""
    return _query_literal_cached(text)


def sync_after_change(book_id):
    """图书新增/修改后同步向量，返回给界面展示的一句话结果。

    刻意在事务**提交之后**调用：编码要几十毫秒到几百毫秒，
    放进事务里会把 book 行锁一直占着，阻塞同一本书的借还。

    失败不回滚图书（图书本身已正确入库），而是把原因返回给界面，
    由管理员点「重建向量」重试；这也让"改了简介 → 向量变化 → 检索结果变化"
    这条链路在界面上可见、可验证。
    """
    try:
        changed = ensure_embedding(book_id)
    except Exception as exc:                      # 编码失败 / 模型未就绪 / 数据库异常
        return {
            "ok": False,
            "changed": False,
            "message": f"图书已保存，但语义向量同步失败：{type(exc).__name__}: {exc}",
        }
    if changed:
        return {"ok": True, "changed": True, "message": "语义向量已重新计算"}
    return {"ok": True, "changed": False, "message": "语义内容未变化，向量无需重算"}


def sync_after_catalog_change(book_ids):
    """作者/类别改名后，重建受影响图书的文本向量。

    source_text 包含作者名与类别名，改名后必须按新内容重算，否则检索仍按旧
    名称匹配。与 sync_after_change 一样在业务事务提交之后调用；逐本比对
    source_hash，单本失败不影响其余图书，剩余部分可用 scripts/sync_embeddings.py 补齐。
    """
    ids = list(dict.fromkeys(book_ids or []))
    if not ids:
        return {"ok": True, "changed": 0, "failed": 0, "total": 0, "message": ""}
    changed = 0
    failed = 0
    last_error = ""
    for book_id in ids:
        try:
            if ensure_embedding(book_id):
                changed += 1
        except Exception as exc:
            failed += 1
            last_error = f"{type(exc).__name__}: {exc}"
    if failed:
        return {
            "ok": False,
            "changed": changed,
            "failed": failed,
            "total": len(ids),
            "message": (
                f"相关图书 {len(ids)} 本中已重建 {changed} 本语义向量，"
                f"{failed} 本失败：{last_error}；可稍后运行 scripts\\sync_embeddings.py 补齐"
            ),
        }
    if changed:
        message = f"已按新名称重建 {changed} 本图书的语义向量"
    else:
        message = "相关图书的语义内容未变化，向量无需重算"
    return {
        "ok": True,
        "changed": changed,
        "failed": 0,
        "total": len(ids),
        "message": message,
    }
