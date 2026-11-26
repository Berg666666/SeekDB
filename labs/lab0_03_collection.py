"""实验 0 · 第 3 步：pyseekdb Collection API（SDK 方式）

对照指导手册的 pyseekdb 快速体验，但使用**服务器模式**连接（Windows 不支持嵌入式）。
演示：建库 -> 建集合 -> 写入文本+metadata -> 语义检索 -> metadata 过滤 -> 混合检索。

运行：
    .venv\\Scripts\\python.exe labs\\lab0_03_collection.py
"""

import os

import embedding
import pyseekdb
from lab0_common import DB_CONF, main_guard, section

DB_NAME = "lab0_coll"
COLL_NAME = "book_semantic"

DOCS = [
    ("三体", {"category": "科幻小说", "year": 2008, "author": "刘慈欣"},
     "人类文明与三体文明的接触与对抗，黑暗森林法则，宇宙社会学，宏大的未来想象。"),
    ("银河帝国：基地", {"category": "科幻小说", "year": 1951, "author": "阿西莫夫"},
     "银河帝国衰落后，心理史学预测黑暗时代，基地计划拯救文明。"),
    ("仿生人会梦见电子羊吗", {"category": "科幻小说", "year": 1968, "author": "菲利普·迪克"},
     "未来社会人类与人造生命的边界，探讨人性与共情。"),
    ("人工智能：一种现代方法", {"category": "计算机", "year": 2020, "author": "Russell"},
     "系统介绍搜索、推理、机器学习与智能体设计的经典教材。"),
    ("机器学习", {"category": "计算机", "year": 2016, "author": "周志华"},
     "讲解监督学习、无监督学习与模型评估，中文教材。"),
    ("活着", {"category": "文学", "year": 1993, "author": "余华"},
     "一个人在中国社会变迁中的苦难与生存意志。"),
]


def run():
    section("1. 建立连接（服务器模式）")
    admin = pyseekdb.AdminClient(
        host=DB_CONF["host"], port=DB_CONF["port"],
        user=DB_CONF["user"], password=DB_CONF["password"],
    )
    print(f"\nAdminClient -> {DB_CONF['host']}:{DB_CONF['port']}")
    try:
        admin.delete_database(DB_NAME)
        print(f"[清理] 删除旧数据库 {DB_NAME}")
    except Exception:
        pass
    admin.create_database(DB_NAME)
    print(f"[建库] {DB_NAME}")

    client = pyseekdb.Client(
        host=DB_CONF["host"], port=DB_CONF["port"],
        user=DB_CONF["user"], password=DB_CONF["password"],
        database=DB_NAME,
    )

    section("2. 创建集合（指定中文 Embedding Function）")
    ef = embedding.get_embedder()
    try:
        client.delete_collection(COLL_NAME)
    except Exception:
        pass
    coll = client.create_collection(name=COLL_NAME, embedding_function=ef)
    print(f"\n[建集合] {COLL_NAME}，维度 = {ef.dimension}，模型 = {ef.model_name}")

    section("3. 写入文档（自动向量化，metadata 存业务属性）")
    coll.add(
        ids=[f"book_{i+1}" for i in range(len(DOCS))],
        documents=[d[2] for d in DOCS],
        metadatas=[d[1] for d in DOCS],
    )
    print(f"\n[写入] {len(DOCS)} 条")
    print("说明：documents 用于生成向量；metadata 只能做标量过滤，不能代替关系表设计")

    section("4. 语义检索：query_texts 自动向量化")
    query = "推荐有关人工智能与未来社会的科幻小说"
    res = coll.query(query_texts=[query], n_results=3)
    print(f"\n查询：{query}")
    for i, (doc_id, meta, dist, doc) in enumerate(
        zip(res["ids"][0], res["metadatas"][0], res["distances"][0], res["documents"][0])
    ):
        print(f"  {i+1}. {doc_id} | {meta['category']} | {meta['author']} | distance={dist:.4f}")
        print(f"     {doc}")

    section("5. metadata 过滤 + 语义检索")
    res = coll.query(
        query_texts=["人工智能"],
        where={"category": "计算机"},
        n_results=3,
    )
    print("\n查询：人工智能（仅 category=计算机）")
    for doc_id, meta, dist in zip(res["ids"][0], res["metadatas"][0], res["distances"][0]):
        print(f"  {doc_id} | {meta['category']} | {meta['author']} | distance={dist:.4f}")

    section("6. 混合检索：关键词 + 向量，RRF 融合")
    res = coll.hybrid_search(
        query={"where_document": {"$contains": "未来"}, "n_results": 10},
        knn={"query_texts": ["未来社会与人工智能"], "n_results": 10},
        rank={"rrf": {}},
        n_results=3,
    )
    print('\nquery.where_document.$contains = "未来" + knn("未来社会与人工智能")')
    for doc_id, meta in zip(res["ids"][0], res["metadatas"][0]):
        print(f"  {doc_id} | {meta['category']} | {meta['author']}")

    section("7. 清理")
    client.delete_collection(COLL_NAME)
    admin.delete_database(DB_NAME)
    print(f"\n[清理完成] 已删除集合 {COLL_NAME} 与数据库 {DB_NAME}")
    print("\n实验 0 第 3 步完成。")


if __name__ == "__main__":
    main_guard(run)
