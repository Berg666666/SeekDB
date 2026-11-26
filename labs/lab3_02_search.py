"""实验 3 · 第 2 步：语义相似度与 Top-K 检索

演示：
  1) 语义相似度矩阵（同类书向量彼此接近，跨类远离）
  2) 自然语言 Top-K 检索 + 相似度换算
  3) 近似检索（APPROXIMATE）与精确检索的对比
  4) 相似度阈值过滤（低于阈值不返回，避免无意义命中）
  5) 语义检索叠加结构化过滤（类别 / 仅可借 / 年代）
  6) 相似图书推荐（以某本书的向量为查询）

运行：
    .venv\\Scripts\\python.exe labs\\lab3_02_search.py
"""

import embedding
from lab0_common import connect, main_guard, section, show

DB = "lab3"
MATRIX_TITLES = ["三体", "银河帝国：基地", "数据库系统概论", "活着", "万历十五年", "时间简史"]


def run():
    conn = connect()
    cur = conn.cursor()
    cur.execute(f"USE {DB}")

    section("1. 语义相似度矩阵（余弦相似度，1 表示完全相同）")
    holders = ",".join(["%s"] * len(MATRIX_TITLES))
    cur.execute(
        f"""
        SELECT b.title, e.embedding FROM corpus_book b
        JOIN corpus_embedding e ON e.book_id = b.book_id
        WHERE b.title IN ({holders})
        """,
        MATRIX_TITLES,
    )
    vecs = {t: _parse_vector(v) for (t, v) in cur.fetchall()}
    print("\n" + " " * 18 + "".join(f"{t[:6]:>9}" for t in MATRIX_TITLES))
    for a in MATRIX_TITLES:
        row = f"{a[:8]:<16}" + "".join(f"{cosine(vecs[a], vecs[b]):>9.3f}" for b in MATRIX_TITLES)
        print(row)
    print("\n观察：向量相似度反映内容主题，并不等同于分类标签：")
    print("      三体 × 时间简史 = 0.669（同为宇宙题材，跨类别）")
    print("      三体 × 数据库系统概论 = 0.462（同属'非虚构/虚构'但主题无关）")
    print("      这正是语义检索的价值：能跨类别召回主题相近的内容。")

    section("2. 自然语言 Top-K 检索")
    queries = [
        "想看点人类文明被外星文明入侵后如何抗争的小说",
        "数据库的事务处理和并发控制该看哪本书",
        "一个人经历了很多苦难但依然坚持活着的故事",
    ]
    for q in queries:
        qv = embedding.to_sql_vector(embedding.embed_query(q))
        print(f"\n查询：{q}")
        show(
            cur,
            """
            SELECT b.title, b.category,
                   ROUND(1 - Cosine_distance(e.embedding, %s), 4) AS similarity
            FROM corpus_book b
            JOIN corpus_embedding e ON e.book_id = b.book_id
            ORDER BY Cosine_distance(e.embedding, %s)
            LIMIT 3
            """,
            (qv, qv),
        )

    section("3. 近似检索 vs 精确检索（同一查询，结果一致，执行方式不同）")
    q = "宇宙是怎么起源的，黑洞和时间有什么奥秘"
    qv = embedding.to_sql_vector(embedding.embed_query(q))
    print(f"\n查询：{q}")
    cur.execute(
        "SELECT b.title, ROUND(1-Cosine_distance(e.embedding,%s),4) s FROM corpus_book b "
        "JOIN corpus_embedding e ON e.book_id=b.book_id "
        "ORDER BY Cosine_distance(e.embedding,%s) APPROXIMATE LIMIT 3", (qv, qv))
    print("  APPROXIMATE（走 HNSW 向量索引）：")
    for t, s in cur.fetchall():
        print(f"    {t}  similarity={s}")
    cur.execute(
        "EXPLAIN SELECT b.title FROM corpus_book b JOIN corpus_embedding e ON e.book_id=b.book_id "
        "ORDER BY Cosine_distance(e.embedding,%s) APPROXIMATE LIMIT 3", (qv,))
    print("\n  执行计划：")
    for r in cur.fetchall():
        line = r[0]
        if line.strip().startswith("Outputs & filters"):
            break
        print("   ", line)

    section("4. 相似度阈值过滤（bge 的相似度整体偏高，此处阈值取 0.55）")
    q = "神经网络和反向传播是怎么回事，有入门教材吗"
    qv = embedding.to_sql_vector(embedding.embed_query(q))
    print(f"\n查询：{q}")
    rows = show(
        cur,
        """
        SELECT b.title, b.category,
               ROUND(1 - Cosine_distance(e.embedding, %s), 4) AS similarity
        FROM corpus_book b
        JOIN corpus_embedding e ON e.book_id = b.book_id
        ORDER BY Cosine_distance(e.embedding, %s)
        LIMIT 8
        """,
        (qv, qv),
    )
    kept = [r for r in rows if float(r[2]) >= 0.55]
    dropped = [r for r in rows if float(r[2]) < 0.55]
    print(f"\n  阈值 0.55：保留 {len(kept)} 条，过滤 {len(dropped)} 条")
    for r in dropped:
        print(f"    [过滤] {r[0]}  similarity={r[2]}")
    print("  说明：阈值必须按模型实测分布设定，不能照搬其他模型的数值")

    section("5. 语义检索 + 结构化过滤")
    q = "想了解中国历史与社会的书"
    qv = embedding.to_sql_vector(embedding.embed_query(q))
    print(f"\n查询：{q}")
    print("\n(1) 不加过滤：语义 Top-5")
    show(
        cur,
        """
        SELECT b.title, b.category, b.pub_year, b.available_copies,
               ROUND(1 - Cosine_distance(e.embedding, %s), 4) AS similarity
        FROM corpus_book b
        JOIN corpus_embedding e ON e.book_id = b.book_id
        ORDER BY Cosine_distance(e.embedding, %s)
        LIMIT 5
        """,
        (qv, qv),
    )
    print("\n(2) 叠加条件：category='历史' AND 可借>0 AND 出版年>=1950")
    show(
        cur,
        """
        SELECT b.title, b.category, b.pub_year, b.available_copies,
               ROUND(1 - Cosine_distance(e.embedding, %s), 4) AS similarity
        FROM corpus_book b
        JOIN corpus_embedding e ON e.book_id = b.book_id
        WHERE b.category = %s AND b.available_copies > 0 AND b.pub_year >= 1950
        ORDER BY Cosine_distance(e.embedding, %s)
        LIMIT 5
        """,
        (qv, "历史", qv),
    )
    print("  说明：向量负责'像不像'，SQL 条件负责'能不能借、属于哪类'，两者在同一条 SQL 里完成")

    section("6. 相似图书推荐（种子：《三体》，排除自身）")
    show(
        cur,
        """
        SELECT b.title, b.category,
               ROUND(1 - Cosine_distance(e.embedding,
                     (SELECT embedding FROM corpus_embedding
                      WHERE book_id = (SELECT book_id FROM corpus_book WHERE title = %s))), 4) AS similarity
        FROM corpus_book b
        JOIN corpus_embedding e ON e.book_id = b.book_id
        WHERE b.title <> %s
        ORDER BY similarity DESC
        LIMIT 4
        """,
        ("三体", "三体"),
    )

    cur.close()
    conn.close()
    print("\n实验 3 第 2 步完成。")


def _parse_vector(raw):
    """把驱动返回的向量还原成 float 列表（可能是字符串或 bytes）。"""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="ignore")
    if isinstance(raw, str):
        raw = raw.strip().strip("[]")
        return [float(x) for x in raw.split(",") if x.strip()]
    return [float(x) for x in raw]


def cosine(a, b):
    num = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return num / (na * nb) if na and nb else 0.0


if __name__ == "__main__":
    main_guard(run)
