"""同步图书语义向量到 book_embedding。

增量策略：source_hash = SHA-256(source_text)，只有内容变化或缺失时才重新编码。

用法：
    python scripts/sync_embeddings.py              # 只补新增/变更
    python scripts/sync_embeddings.py --all        # 强制全部重建
    python scripts/sync_embeddings.py --dry-run    # 只统计不写库
"""

import argparse
import hashlib
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "labs"))

from lab0_common import connect, setup_console  # noqa: E402
from labs.embedding import (  # noqa: E402  与 app.services.embedding_service 共用同一实例
    DIM,
    MODEL_NAME,
    embed_documents,
    to_sql_vector,
)

# 语义文本的唯一构造入口。以前脚本与应用各写一份，两边对「截断到 900 字」
# 的处理不同：脚本不截断，超长简介会让两边算出的 source_hash 永远对不上
# （脚本反复重算，应用侧又因 VARCHAR(900) 严格模式插入失败）。
from app.services.embedding_service import build_source_text  # noqa: E402

DB = "library"


def main():
    setup_console()
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="强制重建全部向量")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--batch", type=int, default=16)
    args = ap.parse_args()

    conn = connect(DB)
    cur = conn.cursor()

    cur.execute("""
        SELECT b.book_id, b.title, b.publisher, b.publish_year,
               c.name, b.description,
               GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、')
        FROM book b
        JOIN category c ON c.category_id = b.category_id
        LEFT JOIN book_author ba ON ba.book_id = b.book_id
        LEFT JOIN author a ON a.author_id = ba.author_id
        GROUP BY b.book_id, b.title, b.publisher, b.publish_year, c.name, b.description
        ORDER BY b.book_id
    """)
    books = cur.fetchall()

    cur.execute("SELECT book_id, source_hash FROM book_embedding")
    existing = dict(cur.fetchall())

    todo = []
    for row in books:
        bid = row[0]
        text = build_source_text({
            "book_id": row[0], "title": row[1], "publisher": row[2],
            "publish_year": row[3], "category": row[4],
            "description": row[5], "authors": row[6],
        })
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if args.all or existing.get(bid) != h:
            todo.append((bid, text, h))

    unchanged = len(books) - len(todo)
    stale = len([b for b in existing if b not in {r[0] for r in books}])

    print(f"图书总数 {len(books)}，已有向量 {len(existing)}")
    print(f"  需重建 {len(todo)}，未变化 {unchanged}，孤儿向量 {stale}")
    if stale:
        print("  提示：孤儿向量说明 book_embedding 有书已删除的记录"
              "（正常情况应被外键级联清理）")

    if not todo:
        print("无需更新。")
        conn.close()
        return
    if args.dry_run:
        print("--dry-run，未写入。")
        conn.close()
        return

    t0 = time.time()
    written = 0
    for i in range(0, len(todo), args.batch):
        chunk = todo[i:i + args.batch]
        vecs = embed_documents([c[1] for c in chunk])
        rows = [
            (chunk[j][0], chunk[j][1], chunk[j][2], MODEL_NAME,
             DIM, to_sql_vector(vecs[j]))
            for j in range(len(chunk))
        ]
        cur.executemany(
            "INSERT INTO book_embedding "
            "(book_id, source_text, source_hash, model_name, dim, embedding) "
            "VALUES (%s,%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE source_text=VALUES(source_text), "
            "source_hash=VALUES(source_hash), model_name=VALUES(model_name), "
            "dim=VALUES(dim), embedding=VALUES(embedding), "
            "updated_at=CURRENT_TIMESTAMP",
            rows,
        )
        conn.commit()
        written += len(rows)
        print(f"  已写入 {written}/{len(todo)}", end="\r")
    cost = time.time() - t0
    print(f"\n完成：{written} 条向量，耗时 {cost:.1f}s（{written/cost:.1f} 条/秒）")

    cur.execute("SELECT COUNT(*), MIN(dim), MAX(dim) FROM book_embedding")
    cnt, dmin, dmax = cur.fetchone()
    print(f"book_embedding: {cnt} 行，维度 {dmin}~{dmax}")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
