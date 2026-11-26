"""实验 0 · 第 2 步：向量列、向量索引、中文语义检索

流程：中文文本 -> bge-small-zh-v1.5(512 维) -> 写入 VECTOR(512) 列
      -> VECTOR INDEX(HNSW/余弦) -> Top-K 检索 -> 叠加结构化过滤

关键点：只有带 APPROXIMATE 的 ORDER BY 才会走 HNSW 向量索引；
        不写 APPROXIMATE 是精确全表扫描（结果相同，代价不同）。

运行：
    .venv\\Scripts\\python.exe labs\\lab0_02_vector.py
"""

import embedding
from lab0_common import connect, main_guard, section, show

BOOKS = [
    ("三体", "科幻小说", "刘慈欣", "人类文明与三体文明的接触与对抗，涉及黑暗森林法则与宇宙社会学。"),
    ("银河帝国：基地", "科幻小说", "阿西莫夫", "银河帝国衰落后，心理史学预测黑暗时代，基地计划拯救文明。"),
    ("仿生人会梦见电子羊吗", "科幻小说", "菲利普·迪克", "未来社会人类与人造生命的边界，探讨人性与共情。"),
    ("人工智能：一种现代方法", "计算机", "Russell", "系统介绍搜索、推理、机器学习与智能体设计的经典教材。"),
    ("机器学习", "计算机", "周志华", "西瓜书，讲解监督学习、无监督学习与模型评估。"),
    ("数据库系统概论", "计算机", "王珊", "关系模型、SQL、事务与并发控制、数据库设计理论。"),
    ("活着", "文学", "余华", "一个人在中国社会变迁中的苦难与生存意志。"),
]

QUERY = "有没有关于人工智能和对未来社会影响的科幻小说"


def run():
    conn = connect()
    cur = conn.cursor()
    cur.execute("USE lab0")

    section("1. 创建带向量列和向量索引的表")
    cur.execute("DROP TABLE IF EXISTS demo_book_vec")
    cur.execute(
        f"""
        CREATE TABLE demo_book_vec (
            book_id    INT PRIMARY KEY,
            title      VARCHAR(100) NOT NULL,
            category   VARCHAR(30)  NOT NULL,
            author     VARCHAR(50)  NOT NULL,
            summary    VARCHAR(500) NOT NULL,
            available  TINYINT      NOT NULL DEFAULT 1,
            embedding  VECTOR({embedding.DIM}),
            VECTOR INDEX vidx_embedding (embedding) WITH (distance=cosine, type=hnsw, lib=vsag)
        ) COMMENT '实验0 向量检索演示表'
        """
    )
    print(f"\n[OK] 表已创建，向量列 VECTOR({embedding.DIM})，HNSW 向量索引使用余弦距离")
    show(cur, "SHOW INDEX FROM demo_book_vec")

    section("2. 生成中文向量")
    texts = [f"{t}。{s}" for t, c, a, s in BOOKS]
    vectors = embedding.embed_documents(texts)
    print(f"\n[Embedding] 模型 = {embedding.MODEL_NAME}，维度 = {len(vectors[0])}")
    print(f"            首条向量前 6 维 = {[round(x, 4) for x in vectors[0][:6]]}")

    section("3. 写入数据（向量与业务字段存在同一张表）")
    cur.executemany(
        "INSERT INTO demo_book_vec (book_id, title, category, author, summary, available, embedding) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        [
            (i + 1, t, c, a, s, 1 if i % 3 else 0, embedding.to_sql_vector(vectors[i]))
            for i, (t, c, a, s) in enumerate(BOOKS)
        ],
    )
    conn.commit()
    show(cur, "SELECT book_id, title, category, author, available FROM demo_book_vec")

    section("4. 语义检索：自然语言 -> Top-5（余弦距离越小越相似）")
    qvec = embedding.to_sql_vector(embedding.embed_query(QUERY))
    print(f"\n查询：{QUERY}")
    show(
        cur,
        """
        SELECT book_id, title, category,
               ROUND(Cosine_distance(embedding, %s), 4) AS distance,
               ROUND(1 - Cosine_distance(embedding, %s), 4) AS similarity
        FROM demo_book_vec
        ORDER BY distance
        LIMIT 5
        """,
        (qvec, qvec),
    )

    section("5. 走 HNSW 索引的近似检索（APPROXIMATE）")
    show(
        cur,
        """
        SELECT book_id, title, available,
               ROUND(Cosine_distance(embedding, %s), 4) AS distance
        FROM demo_book_vec
        ORDER BY Cosine_distance(embedding, %s) APPROXIMATE
        LIMIT 3
        """,
        (qvec, qvec),
    )
    print("\n执行计划（应出现 VECTOR INDEX SCAN）：")
    cur.execute(
        "EXPLAIN SELECT book_id FROM demo_book_vec "
        "ORDER BY Cosine_distance(embedding, %s) APPROXIMATE LIMIT 3",
        (qvec,),
    )
    for r in cur.fetchall():
        print("   ", r[0])
    print("\n去掉 APPROXIMATE 后的执行计划（全表扫描）：")
    cur.execute(
        "EXPLAIN SELECT book_id FROM demo_book_vec ORDER BY Cosine_distance(embedding, %s) LIMIT 3",
        (qvec,),
    )
    for r in cur.fetchall()[:5]:
        print("   ", r[0])

    section("6. 语义检索 + 结构化过滤（仅看可借 + 指定类别）")
    show(
        cur,
        """
        SELECT book_id, title, category, available,
               ROUND(Cosine_distance(embedding, %s), 4) AS distance
        FROM demo_book_vec
        WHERE available = 1 AND category = %s
        ORDER BY distance
        LIMIT 3
        """,
        (qvec, "科幻小说"),
    )

    section("7. 相似图书推荐：以《三体》为种子，排除自身")
    show(
        cur,
        """
        SELECT book_id, title, category,
               ROUND(Cosine_distance(embedding,
                     (SELECT embedding FROM demo_book_vec WHERE title = %s)), 4) AS distance
        FROM demo_book_vec
        WHERE title <> %s
        ORDER BY distance
        LIMIT 3
        """,
        ("三体", "三体"),
    )

    section("8. 三种距离函数对比（同一查询向量）")
    show(
        cur,
        """
        SELECT title,
               ROUND(Cosine_distance(embedding, %s), 4) AS cosine_distance,
               ROUND(L2_distance(embedding, %s), 4)     AS l2_distance,
               ROUND(Inner_product(embedding, %s), 4)   AS inner_product
        FROM demo_book_vec
        ORDER BY cosine_distance
        LIMIT 3
        """,
        (qvec, qvec, qvec),
    )

    section("9. 向量维度约束验证")
    try:
        cur.execute(
            "INSERT INTO demo_book_vec (book_id, title, category, author, summary, embedding) "
            "VALUES (99, '维度错误', '测试', 'x', 'x', %s)",
            (embedding.to_sql_vector([0.1, 0.2, 0.3]),),
        )
        conn.commit()
        print("\n[维度不符] 未被拦截（异常！）")
    except Exception as e:
        conn.rollback()
        print(f"\n[维度不符] 被数据库拦截 -> {type(e).__name__}: {e.args[1] if len(e.args) > 1 else e}")

    cur.close()
    conn.close()
    print("\n实验 0 第 2 步完成。")


if __name__ == "__main__":
    main_guard(run)
