"""执行 sql/04_queries.sql 并格式化输出，同时注入语义检索用的查询向量。

用法：
    python scripts/run_queries.py                    # 全部
    python scripts/run_queries.py --only A           # 只跑纯 SQL 部分
    python scripts/run_queries.py --only B --query "想看点外星文明入侵的小说"
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "labs"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import embedding  # noqa: E402
from init_db import split_statements  # noqa: E402
from lab0_common import connect, setup_console  # noqa: E402

SQL_PATH = os.path.join(ROOT, "sql", "04_queries.sql")
DEFAULT_QUERY = "想看点人类文明被外星文明入侵后如何抗争的科幻小说"


def label_of(stmt):
    """从语句前的注释里取标题（如 A3）。"""
    return None


def print_result(cur, stmt, idx):
    """执行并打印；EXPLAIN 结果压缩为执行计划文本。"""
    cur.execute(stmt)
    if not cur.description:
        print(f"  （影响 {cur.rowcount} 行）")
        return
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    if not rows:
        print("  （无结果）")
        return
    # EXPLAIN：计划表格为单列宽文本，需完整打印（不按列宽截断）
    if len(cols) == 1 and cols[0] in ("EXPLAIN", "Query Plan", "explain"):
        for r in rows:
            val = r[0]
            if val is None:
                continue
            for ln in str(val).split("\n"):
                if ln.strip().startswith("Outputs & filters"):
                    return
                print("  " + ln.rstrip())
        return
    widths = []
    for i, c in enumerate(cols):
        m = len(c)
        for r in rows[:40]:
            v = "NULL" if r[i] is None else (f"{r[i]:.4f}" if isinstance(r[i], float) else str(r[i]))
            m = max(m, min(len(v), 40))
        widths.append(min(m, 40))
    print("  " + " | ".join(c[:40].ljust(widths[i]) for i, c in enumerate(cols)))
    print("  " + "-+-".join("-" * w for w in widths))
    for r in rows[:40]:
        cells = []
        for i, v in enumerate(r):
            if v is None:
                s = "NULL"
            elif isinstance(v, float):
                s = f"{v:.4f}"
            else:
                s = str(v)
            if len(s) > 40:
                s = s[:37] + "..."
            cells.append(s.ljust(widths[i]))
        print("  " + " | ".join(cells))
    if len(rows) > 40:
        print(f"  ... 共 {len(rows)} 行")


def main():
    setup_console()
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["A", "B"], default=None)
    ap.add_argument("--query", default=DEFAULT_QUERY)
    args = ap.parse_args()

    sql = open(SQL_PATH, encoding="utf-8").read()
    stmts = split_statements(sql)

    conn = connect("library")
    cur = conn.cursor()

    if args.only in (None, "B"):
        print(f"生成查询向量：{args.query}")
        qv = embedding.to_sql_vector(embedding.embed_query(args.query))
        cur.execute("USE library")
        cur.execute("SET @qvec = %s", (qv,))
        print(f"  维度 {embedding.DIM}\n")

    # 按注释切块：重新扫描原文，保留每段前的中文标题
    blocks = []
    cur_label = None
    for line in sql.split("\n"):
        s = line.strip()
        if s.startswith("-- ") and (s[3:5] in ("A1", "A2", "A3", "A4", "A5", "A6", "A7",
                                                "A8", "A9", "A1", "B1", "B2", "B3", "B4")):
            cur_label = s[3:].strip()
        blocks.append(line)
    # 用行号把语句与标签对应
    labeled = []
    counter = 0
    label = None
    for line in sql.split("\n"):
        s = line.strip()
        if s.startswith("--") and len(s) > 4 and s[3] in "AB" and s[4].isdigit():
            label = s[3:]
    # 简化：直接按语句顺序编号执行
    for i, st in enumerate(stmts, start=1):
        head = " ".join(st.split())
        if head.startswith("USE ") or head.startswith("SET @qvec"):
            continue
        is_b = "@qvec" in st
        if args.only == "A" and is_b:
            continue
        if args.only == "B" and not is_b:
            continue
        title = head[:70]
        print("=" * 78)
        print(f"[{i}] {title}")
        print("=" * 78)
        try:
            print_result(cur, st, i)
        except Exception as e:
            msg = e.args[1] if len(e.args) > 1 else str(e)
            print(f"  [错误] {msg}")
        print()

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
