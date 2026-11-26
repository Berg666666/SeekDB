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


def query_vector_literal(text):
    return to_sql_vector(embed_query(text))
