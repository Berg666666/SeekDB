"""Build or incrementally refresh the CLIP vectors for local book covers."""

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app import db  # noqa: E402
from app.config import settings  # noqa: E402
from app.errors import BusinessError  # noqa: E402
from app.services import image_embedding_service as image_service  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="强制重建全部封面向量")
    parser.add_argument("--dry-run", action="store_true", help="只统计，不写入")
    parser.add_argument("--batch", type=int, default=8)
    args = parser.parse_args()
    if args.batch < 1:
        parser.error("--batch 必须大于 0")

    if not db.init_pool():
        raise RuntimeError("无法连接 SeekDB，请先启动数据库并检查连接配置")
    migration = db.query_value(
        "SHOW TABLES LIKE 'book_image_embedding'", default=None
    )
    if migration is None:
        raise RuntimeError(
            "图像向量表尚未创建，请先运行 scripts\\init_image_search.py"
        )

    books = db.query_all(
        "SELECT book_id, cover_path FROM book ORDER BY book_id"
    )
    existing_rows = db.query_all(
        "SELECT book_id, source_hash FROM book_image_embedding"
    )
    existing = {row["book_id"]: row["source_hash"] for row in existing_rows}
    todo = []
    errors = 0
    removed = 0

    for book in books:
        path = image_service.cover_path(book["cover_path"])
        if path is None or not path.is_file():
            if book["book_id"] in existing:
                print(f"移除无封面图书的旧向量：book_id={book['book_id']}")
                if not args.dry_run:
                    db.execute(
                        "DELETE FROM book_image_embedding WHERE book_id = %s",
                        (book["book_id"],),
                    )
                removed += 1
            continue
        try:
            if path.stat().st_size > settings.image_upload_max_bytes:
                raise ValueError("封面文件超过大小限制")
            data = path.read_bytes()
            image = image_service.decode_image(data)
        except (BusinessError, OSError, ValueError) as exc:
            print(f"跳过 book_id={book['book_id']} 封面 {path.name}：{exc}")
            if book["book_id"] in existing:
                if not args.dry_run:
                    db.execute(
                        "DELETE FROM book_image_embedding WHERE book_id = %s",
                        (book["book_id"],),
                    )
                removed += 1
            errors += 1
            continue
        digest = image_service.source_hash(data)
        if args.all or existing.get(book["book_id"]) != digest:
            todo.append((book["book_id"], digest, image))

    print(
        f"图书 {len(books)} 本；待建/更新 {len(todo)}；"
        f"旧向量移除 {removed}；封面读取失败 {errors}"
    )
    if args.dry_run or not todo:
        if args.dry_run:
            print("--dry-run：未写入向量。")
        return 1 if errors else 0

    started = time.time()
    for offset in range(0, len(todo), args.batch):
        batch = todo[offset:offset + args.batch]
        vectors = image_service.embed_images([row[2] for row in batch])
        if len(vectors) != len(batch):
            raise RuntimeError("图像编码器返回的向量数量与输入图片数量不一致")
        for row, vector in zip(batch, vectors):
            db.execute(
                "INSERT INTO book_image_embedding "
                "(book_id, source_hash, model_name, dim, embedding) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE source_hash = VALUES(source_hash), "
                "model_name = VALUES(model_name), dim = VALUES(dim), "
                "embedding = VALUES(embedding), updated_at = CURRENT_TIMESTAMP",
                (row[0], row[1], image_service.MODEL_NAME,
                 image_service.DIM, image_service.to_sql_vector(vector)),
            )
        print(f"已同步 {min(offset + len(batch), len(todo))}/{len(todo)}")

    duration = time.time() - started
    print(f"完成：同步 {len(todo)} 张封面，耗时 {duration:.1f}s")
    return 1 if errors else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        db.close_pool()
