"""实验 3 · 第 1 步：语料入库 + 中文向量索引构建

流程：
  36 本图书 -> 业务表 corpus_book（含 ngram 全文索引）
            -> 语义文本 = 书名 + 类别 + 作者 + 简介
            -> bge-small-zh-v1.5 编码为 512 维归一化向量
            -> corpus_embedding（VECTOR(512) + HNSW 余弦索引）

运行：
    .venv\\Scripts\\python.exe labs\\lab3_01_index.py
"""

import time

import embedding
import lab3_corpus
from lab0_common import connect, main_guard, section, show

DB = "lab3"


def run():
    conn = connect()
    cur = conn.cursor()

    section("1. 建库与业务表（含中文全文索引）")
    cur.execute(f"DROP DATABASE IF EXISTS {DB}")
    cur.execute(f"CREATE DATABASE {DB} DEFAULT CHARSET utf8mb4")
    cur.execute(f"USE {DB}")
    cur.execute(
        """
        CREATE TABLE corpus_book (
            book_id     INT AUTO_INCREMENT PRIMARY KEY,
            title       VARCHAR(120) NOT NULL,
            author      VARCHAR(60)  NOT NULL,
            category    VARCHAR(30)  NOT NULL,
            pub_year    SMALLINT     NOT NULL,
            publisher   VARCHAR(80)  NOT NULL,
            description VARCHAR(600) NOT NULL,
            total_copies     INT NOT NULL DEFAULT 1,
            available_copies INT NOT NULL DEFAULT 1,
            created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uk_title (title),
            KEY idx_category (category),
            KEY idx_year (pub_year),
            FULLTEXT INDEX ft_text (title, description) WITH PARSER ngram,
            CONSTRAINT ck_copies CHECK (available_copies BETWEEN 0 AND total_copies)
        ) COMMENT '实验3 语料表（中文图书）'
        """
    )
    print("\n[OK] corpus_book 已创建：业务字段 + 类别/年份索引 + ngram 全文索引")

    section("2. 建语义索引表（向量列 + HNSW 索引）")
    cur.execute(
        f"""
        CREATE TABLE corpus_embedding (
            book_id     INT PRIMARY KEY,
            source_text VARCHAR(900) NOT NULL,
            model_name  VARCHAR(60)  NOT NULL,
            dim         SMALLINT     NOT NULL,
            updated_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
            embedding   VECTOR({embedding.DIM}),
            VECTOR INDEX vidx_embedding (embedding) WITH (distance=cosine, type=hnsw, lib=vsag),
            CONSTRAINT fk_emb_book FOREIGN KEY (book_id)
                REFERENCES corpus_book (book_id) ON DELETE CASCADE
        ) COMMENT '实验3 语义向量表'
        """
    )
    print(f"[OK] corpus_embedding 已创建：VECTOR({embedding.DIM}) + HNSW 余弦索引")
    print("     语义数据独立成表并外键级联，删除图书时向量自动清理")

    section("3. 写入图书业务数据")
    cur.executemany(
        "INSERT INTO corpus_book (title, author, category, pub_year, publisher, "
        "description, total_copies, available_copies) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        [
            (t, a, c, y, p, d, tc, ac)
            for (t, a, c, y, p, tc, ac, d) in lab3_corpus.BOOKS
        ],
    )
    conn.commit()
    show(cur, "SELECT category, COUNT(*) AS 品种, SUM(total_copies) AS 总册, "
              "SUM(available_copies) AS 可借 FROM corpus_book GROUP BY category ORDER BY 品种 DESC")

    section("4. 构造语义文本并编码")
    cur.execute("SELECT book_id, title, author, category, description FROM corpus_book ORDER BY book_id")
    rows = cur.fetchall()
    source_texts = [f"{t}｜{c}｜{a}｜{d}" for (_id, t, a, c, d) in rows]
    print(f"\n共 {len(source_texts)} 条文本，模型 {embedding.MODEL_NAME}（{embedding.DIM} 维，L2 归一化）")
    print(f"示例：{source_texts[0][:70]}...")

    t0 = time.time()
    vectors = embedding.embed_documents(source_texts)
    cost = time.time() - t0
    print(f"编码完成：{len(vectors)} 条，耗时 {cost:.2f}s（{len(vectors)/cost:.1f} 条/秒）")

    section("5. 向量入库")
    cur.executemany(
        "INSERT INTO corpus_embedding (book_id, source_text, model_name, dim, embedding) "
        "VALUES (%s,%s,%s,%s,%s)",
        [
            (rows[i][0], source_texts[i], embedding.MODEL_NAME, embedding.DIM,
             embedding.to_sql_vector(vectors[i]))
            for i in range(len(rows))
        ],
    )
    conn.commit()
    show(cur, "SELECT COUNT(*) AS 向量条数, MIN(dim) AS 最小维度, MAX(dim) AS 最大维度, "
              "COUNT(DISTINCT model_name) AS 模型数 FROM corpus_embedding")

    section("6. 索引与约束确认")
    show(cur, "SHOW INDEX FROM corpus_book")
    show(cur, "SHOW INDEX FROM corpus_embedding")

    section("7. 外键级联验证（删除图书 -> 向量同步删除）")
    cur.execute("SELECT COUNT(*) FROM corpus_embedding")
    before = cur.fetchone()[0]
    cur.execute("INSERT INTO corpus_book (title,author,category,pub_year,publisher,description) "
                "VALUES ('临时测试书','测试','测试',2024,'测试出版社','用于验证级联删除')")
    tmp_id = cur.lastrowid
    cur.execute("INSERT INTO corpus_embedding (book_id, source_text, model_name, dim, embedding) "
                "VALUES (%s,%s,%s,%s,%s)",
                (tmp_id, "临时测试书", embedding.MODEL_NAME, embedding.DIM,
                 embedding.to_sql_vector([0.0] * embedding.DIM)))
    conn.commit()
    cur.execute("SELECT COUNT(*) FROM corpus_embedding")
    mid = cur.fetchone()[0]
    cur.execute("DELETE FROM corpus_book WHERE book_id = %s", (tmp_id,))
    conn.commit()
    cur.execute("SELECT COUNT(*) FROM corpus_embedding")
    after = cur.fetchone()[0]
    print(f"\n删除前 {before} 条 -> 插入后 {mid} 条 -> 删除图书后 {after} 条 "
          f"(级联生效: {after == before})")

    cur.close()
    conn.close()
    print("\n实验 3 第 1 步完成。")


if __name__ == "__main__":
    main_guard(run)
