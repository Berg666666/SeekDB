"""Apply the additive image-search schema migration without dropping data."""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pymysql  # noqa: E402

from app.config import settings  # noqa: E402


def main():
    path = os.path.join(ROOT, "sql", "06_image_search.sql")
    with open(path, encoding="utf-8") as source:
        statement = source.read()
    # DDL 需要管理员权限：应用账号 libapp 只有 DML 权限
    connection = pymysql.connect(
        host=settings.db_host,
        port=settings.db_port,
        user=os.getenv("SEEKDB_ADMIN_USER", "root"),
        password=os.getenv("SEEKDB_ADMIN_PASSWORD", ""),
        database=settings.db_name,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=settings.db_connect_timeout,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(statement)
        print(f"图像检索表已就绪：{settings.db_name}.book_image_embedding")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
