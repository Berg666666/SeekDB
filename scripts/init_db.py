"""初始化数据库：依次执行 sql/01_schema.sql -> 02_index.sql -> 03_seed.sql。

可重复执行（01 会 DROP DATABASE，03 会先 TRUNCATE）。

用法：
    python scripts/init_db.py
    python scripts/init_db.py --skip-seed      # 只建表与索引
"""

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "labs"))

from lab0_common import DB_CONF  # noqa: E402

import pymysql  # noqa: E402

SQL_DIR = os.path.join(ROOT, "sql")


def split_statements(sql):
    """按分号切分，跳过字符串字面量与注释中的分号。"""
    stmts, buf = [], []
    i, n = 0, len(sql)
    quote = None
    while i < n:
        ch = sql[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(sql[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and sql[i:i + 2] == "--":
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if ch == "/" and sql[i:i + 2] == "/*":
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == ";":
            s = "".join(buf).strip()
            if s:
                stmts.append(s)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    s = "".join(buf).strip()
    if s:
        stmts.append(s)
    return stmts


def run_file(cur, path, verbose=False):
    with open(path, encoding="utf-8") as fh:
        sql = fh.read()
    stmts = split_statements(sql)
    ok = 0
    t0 = time.time()
    for i, st in enumerate(stmts, start=1):
        try:
            cur.execute(st)
            ok += 1
            if verbose:
                head = " ".join(st.split())[:90]
                print(f"    [{i:>3}/{len(stmts)}] OK  {head}")
        except Exception as e:
            msg = e.args[1] if len(e.args) > 1 else str(e)
            head = " ".join(st.split())[:200]
            print(f"\n[失败] {os.path.basename(path)} 第 {i} 条语句：")
            print(f"       {head}")
            print(f"       错误：{msg}")
            raise
    return ok, time.time() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-seed", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    files = ["01_schema.sql", "02_index.sql"]
    if not args.skip_seed:
        files.append("03_seed.sql")
    # 视图只依赖表结构，不依赖种子数据；--skip-seed 也必须创建
    files.append("05_views.sql")
    # 图像检索表使用 CREATE TABLE IF NOT EXISTS，非破坏性，默认一并创建
    files.append("06_image_search.sql")

    # 建库/建表/授权使用管理员账号；应用运行账号（最小权限 libapp）由脚本创建
    admin_user = os.getenv("SEEKDB_ADMIN_USER", "root")
    admin_password = os.getenv("SEEKDB_ADMIN_PASSWORD", "")
    print(f"连接 {DB_CONF['host']}:{DB_CONF['port']}  user={admin_user}")
    conn = pymysql.connect(**{**DB_CONF, "user": admin_user,
                              "password": admin_password,
                              "autocommit": True, "local_infile": False})
    cur = conn.cursor()
    try:
        for f in files:
            path = os.path.join(SQL_DIR, f)
            print(f"\n>>> {f}")
            n, cost = run_file(cur, path, verbose=args.verbose)
            print(f"    完成 {n} 条语句，耗时 {cost:.2f}s")

        print("\n>>> 应用最小权限账号")
        try:
            from init_app_user import ensure_app_user
            ensure_app_user(conn)
        except Exception as exc:
            print(f"    创建应用账号失败（不影响建库）：{exc}")

        print("\n=== 数据统计 ===")
        cur.execute("USE library")
        tables = ["sys_user", "reader", "category", "author", "book", "book_author",
                  "borrow_record", "fine_record", "book_embedding", "operation_log",
                  "book_image_embedding"]
        for t in tables:
            cur.execute(f"SELECT COUNT(*) FROM {t}")
            print(f"  {t:<16}{cur.fetchone()[0]:>6} 行")

        print("\n=== 关键一致性检查 ===")
        cur.execute("""
            SELECT COUNT(*) FROM (
              SELECT b.book_id
              FROM book b LEFT JOIN borrow_record br
                ON br.book_id = b.book_id AND br.active_flag = 1
              GROUP BY b.book_id, b.total_copies, b.available_copies
              HAVING COUNT(br.borrow_id) <> b.total_copies - b.available_copies
            ) x
        """)
        n = cur.fetchone()[0]
        print(f"  库存与在借记录不一致的图书：{n} 本  {'OK' if n == 0 else '需要检查'}")

        cur.execute("SELECT COUNT(*) FROM borrow_record WHERE active_flag = 1")
        active = cur.fetchone()[0]
        cur.execute("SELECT SUM(total_copies - available_copies) FROM book")
        expect = cur.fetchone()[0]
        print(f"  在借记录 {active} / 应为 {expect}  {'OK' if active == expect else '不一致'}")

        cur.execute("SELECT COUNT(*) FROM reader r WHERE "
                    "(SELECT COUNT(*) FROM borrow_record b "
                    " WHERE b.reader_id=r.reader_id AND b.active_flag=1) > r.max_borrow")
        n = cur.fetchone()[0]
        print(f"  超借阅上限的读者：{n} 位  {'OK' if n == 0 else '需要检查'}")

        cur.execute("SELECT COUNT(*) FROM borrow_record WHERE due_date < CURDATE() "
                    "AND active_flag = 1")
        print(f"  当前逾期未还：{cur.fetchone()[0]} 条")

        # 遗失副本必须已从馆藏注销：不变量 available = total - 在借 对含遗失记录的书同样成立
        cur.execute("""
            SELECT COUNT(*) FROM book b
            WHERE b.book_id IN (SELECT DISTINCT book_id FROM borrow_record WHERE status='LOST')
              AND b.total_copies - b.available_copies <>
                  (SELECT COUNT(*) FROM borrow_record x
                    WHERE x.book_id = b.book_id AND x.active_flag = 1)
        """)
        n = cur.fetchone()[0]
        print(f"  含遗失记录但库存不守恒的图书：{n} 本  {'OK' if n == 0 else '需要检查'}")

        cur.execute("SELECT status, COUNT(*), SUM(amount) FROM fine_record GROUP BY status")
        for st, c, amt in cur.fetchall():
            print(f"  罚款 {st}: {c} 条，合计 {amt} 元")

        cur.execute("SELECT COUNT(*) FROM book WHERE price IS NULL")
        print(f"  价格缺失的图书：{cur.fetchone()[0]} 本（罚款计算需兜底）")

        print("\n=== 视图检查 ===")
        for v in ("v_book_public", "v_borrow_summary", "v_overdue",
                  "v_reader_stat", "v_reader_admin"):
            cur.execute(f"SELECT COUNT(*) FROM {v}")
            print(f"  {v:<20}{cur.fetchone()[0]:>6} 行")

        # 视图行数必须与源表一致（防止 JOIN 放大）
        cur.execute("SELECT COUNT(*) FROM borrow_record")
        src = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM v_borrow_summary")
        vc = cur.fetchone()[0]
        print(f"  v_borrow_summary 行数 {vc} vs borrow_record {src}  "
              f"{'OK' if vc == src else '行重复！'}")

        cur.execute("SELECT SUM(total_borrow) FROM v_reader_stat")
        vs = cur.fetchone()[0]
        print(f"  v_reader_stat 合计 total_borrow {vs} vs 实际 {src}  "
              f"{'OK' if vs == src else '虚增！'}")

        # 管理视图与统计视图必须口径一致（两者都从 borrow_record 聚合）
        cur.execute("SELECT COUNT(*) FROM v_reader_admin")
        na = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM v_reader_stat")
        ns = cur.fetchone()[0]
        print(f"  v_reader_admin {na} 行 vs v_reader_stat {ns} 行  "
              f"{'OK' if na == ns else '不一致！'}")
        cur.execute("SELECT SUM(total_borrow) FROM v_reader_admin")
        print(f"  v_reader_admin 合计 total_borrow {cur.fetchone()[0]} vs 实际 {src}")

        print("\n初始化完成。下一步：")
        print("  1. python scripts/sync_embeddings.py")
        print("  2. python scripts/sync_image_embeddings.py")
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
