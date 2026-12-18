"""实验 3 · 第 3 步：关键词检索 vs 语义检索 vs 混合检索，并量化评估

对照三种方法（同一批 10 条标注查询、同一语料）：
  基线 A  关键词：MATCH ... AGAINST（ngram 全文索引，中文字符二元切分）
  方法 B  语义  ：bge-small-zh 向量 + HNSW 余弦 Top-K
  方法 C  混合  ：两路结果做 RRF 融合

指标：Recall@5、Hit@5、MRR@5

运行：
    .venv\\Scripts\\python.exe labs\\lab3_03_compare.py
"""

import embedding
import lab3_corpus
from lab0_common import connect, main_guard, section

DB = "lab3"
K = 5
RRF_K = 60


def keyword_search(cur, query, k=K):
    cur.execute(
        "SELECT b.title FROM corpus_book b "
        "WHERE MATCH(b.title, b.description) AGAINST(%s IN NATURAL LANGUAGE MODE) "
        "ORDER BY MATCH(b.title, b.description) AGAINST(%s IN NATURAL LANGUAGE MODE) DESC "
        "LIMIT %s",
        (query, query, k),
    )
    return [r[0] for r in cur.fetchall()]


def semantic_search(cur, query, k=K):
    qv = embedding.to_sql_vector(embedding.embed_query(query))
    cur.execute(
        "SELECT b.title FROM corpus_book b "
        "JOIN corpus_embedding e ON e.book_id = b.book_id "
        "ORDER BY Cosine_distance(e.embedding, %s) APPROXIMATE LIMIT %s",
        (qv, k),
    )
    return [r[0] for r in cur.fetchall()]


def rrf_fuse(ranked_lists, k=K, rrf_k=RRF_K):
    """Reciprocal Rank Fusion：score = Σ 1/(rrf_k + rank)"""
    scores = {}
    for lst in ranked_lists:
        for rank, title in enumerate(lst, start=1):
            scores[title] = scores.get(title, 0.0) + 1.0 / (rrf_k + rank)
    return [t for t, _ in sorted(scores.items(), key=lambda x: -x[1])][:k]


def evaluate(results, truth):
    """返回 (hit, recall, rr)"""
    truth = set(truth)
    hit = 1 if set(results) & truth else 0
    recall = len(set(results) & truth) / len(truth)
    rr = 0.0
    for i, t in enumerate(results, start=1):
        if t in truth:
            rr = 1.0 / i
            break
    return hit, recall, rr


def run():
    conn = connect()
    cur = conn.cursor()
    cur.execute(f"USE {DB}")

    section("1. 词汇不匹配场景：关键词检索零命中，语义检索命中")
    print("\n说明：本系统给关键词基线加了 ngram 解析器（中文字符二元切分），")
    print("      因此连'入侵'这类局部词都能命中，基线并不弱。")
    print("      真正的失效场景是查询与语料**没有任何二字词重合**：")
    q = "为什么动物会牺牲自己帮助同类"
    print(f"\n查询：{q}")
    kw = keyword_search(cur, q, 5)
    sem = semantic_search(cur, q, 5)
    print(f"  关键词(ngram 全文)：{kw if kw else '（0 条结果）'}")
    print(f"  语义检索          ：{sem}")
    print("  原因：语料中没有'动物''牺牲''帮助''同类'任何二字词，")
    print("        但《自私的基因》讲的正是利他行为的演化解释——只有语义能建立联系")

    section("2. 逐条查询对照（各取 Top-3，* 表示命中标注答案）")
    for i, (query, truth) in enumerate(lab3_corpus.QRELS, start=1):
        print(f"\n[{i}] {query}")
        for name, lst in (
            ("关键词", keyword_search(cur, query, 3)),
            ("语义  ", semantic_search(cur, query, 3)),
        ):
            shown = " ".join(("*" + t) if t in truth else t for t in lst) if lst else "（0 条结果）"
            print(f"    {name}：{shown}")
        print(f"    标注  ：{'、'.join(truth)}")

    section(f"3. 指标评估（Recall@{K} / Hit@{K} / MRR@{K}，共 {len(lab3_corpus.QRELS)} 条查询）")
    stats = {"关键词": [], "语义": [], "混合": []}
    for query, truth in lab3_corpus.QRELS:
        kw = keyword_search(cur, query, K)
        sem = semantic_search(cur, query, K)
        fused = rrf_fuse([kw, sem], K)
        for name, lst in (("关键词", kw), ("语义", sem), ("混合", fused)):
            stats[name].append(evaluate(lst, truth))

    n = len(lab3_corpus.QRELS)
    print(f"\n{'方法':<8}{'Recall@5':>11}{'Hit@5':>10}{'MRR@5':>10}")
    print("-" * 40)
    for name in ("关键词", "语义", "混合"):
        rows = stats[name]
        recall = sum(r[1] for r in rows) / n
        hit = sum(r[0] for r in rows) / n
        mrr = sum(r[2] for r in rows) / n
        print(f"{name:<8}{recall:>11.3f}{hit:>10.3f}{mrr:>10.3f}")

    print("\n逐条明细（Recall@5）：")
    print(f"{'查询':<32}{'关键词':>8}{'语义':>8}{'混合':>8}")
    print("-" * 56)
    for i, (query, truth) in enumerate(lab3_corpus.QRELS):
        print(f"{query[:15]:<32}{stats['关键词'][i][1]:>8.2f}{stats['语义'][i][1]:>8.2f}{stats['混合'][i][1]:>8.2f}")

    section("4. 结论（依据上表实测值）")
    metric = {}
    for name in ("关键词", "语义", "混合"):
        rows = stats[name]
        metric[name] = (
            sum(r[1] for r in rows) / n,
            sum(r[0] for r in rows) / n,
            sum(r[2] for r in rows) / n,
        )
    kw_r, _, kw_m = metric["关键词"]
    sem_r, _, sem_m = metric["语义"]
    hyb_r, _, hyb_m = metric["混合"]
    missed = [
        f"第 {i} 条「{query[:18]}」"
        for i, ((query, truth), row) in enumerate(
            zip(lab3_corpus.QRELS, stats["语义"]), start=1)
        if row[1] < 1.0
    ]
    print(f"""
  1. 关键词基线（ngram 全文）Recall@5 = {kw_r:.3f}、MRR@5 = {kw_m:.3f}，
     对含专有名词/书名的查询有效，但对"零字面重合"的查询会直接 0 命中。
  2. 语义检索 Recall@5 = {sem_r:.3f}、MRR@5 = {sem_m:.3f}，能召回同义表述与跨类别同主题内容；
     {('未完全召回标注答案的查询：' + '、'.join(missed)) if missed else '本轮全部查询都覆盖了标注答案'}。
  3. 混合检索 RRF 融合后 Recall@5 = {hyb_r:.3f}、MRR@5 = {hyb_m:.3f}；
     两路结果互补时混合通常能同时提升召回与排序。
  4. 语义检索必须叠加结构化过滤（可借、类别、年代），否则会召回"很相关但借不到"的书。
""")

    cur.close()
    conn.close()
    print("实验 3 第 3 步完成。")


if __name__ == "__main__":
    main_guard(run)
