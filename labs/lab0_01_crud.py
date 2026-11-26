"""实验 0 · 第 1 步：建库建表 + 增删改查 + 事务回滚

运行：
    .venv\\Scripts\\python.exe labs\\lab0_01_crud.py
"""

from lab0_common import connect, main_guard, section, show


def run():
    conn = connect()
    cur = conn.cursor()

    section("1. 连接与版本信息")
    show(cur, "SELECT VERSION() AS version")
    show(cur, "SELECT @@transaction_isolation AS isolation_level")

    section("2. 建库建表（DDL）")
    show(cur, "DROP DATABASE IF EXISTS lab0")
    show(cur, "CREATE DATABASE lab0 DEFAULT CHARSET utf8mb4")
    cur.execute("USE lab0")
    show(
        cur,
        """
        CREATE TABLE demo_book (
            book_id     INT AUTO_INCREMENT PRIMARY KEY,
            isbn        VARCHAR(20)  NOT NULL,
            title       VARCHAR(100) NOT NULL,
            category    VARCHAR(30)  NOT NULL,
            price       DECIMAL(8,2) NOT NULL DEFAULT 0.00,
            stock       INT          NOT NULL DEFAULT 0,
            created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uk_isbn (isbn),
            KEY idx_category (category),
            CONSTRAINT ck_price CHECK (price >= 0),
            CONSTRAINT ck_stock CHECK (stock >= 0)
        ) COMMENT '实验0 演示表'
        """,
    )

    section("3. 插入数据（INSERT）")
    show(
        cur,
        "INSERT INTO demo_book (isbn, title, category, price, stock) VALUES "
        "(%s, %s, %s, %s, %s), (%s, %s, %s, %s, %s), (%s, %s, %s, %s, %s)",
        (
            "9787111000001", "数据库系统概论", "计算机", 59.00, 5,
            "9787111000002", "深入理解计算机系统", "计算机", 139.00, 2,
            "9787020000003", "三体", "科幻小说", 23.00, 8,
        ),
    )
    conn.commit()
    show(cur, "SELECT book_id, isbn, title, category, price, stock FROM demo_book")

    section("4. 更新数据（UPDATE）")
    show(cur, "UPDATE demo_book SET stock = stock - 1 WHERE isbn = %s", ("9787111000002",))
    show(cur, "SELECT isbn, title, stock FROM demo_book WHERE category = %s", ("计算机",))
    conn.commit()

    section("5. 条件查询 / 聚合统计 / 排序")
    show(
        cur,
        """
        SELECT category, COUNT(*) AS 品种数, SUM(stock) AS 总库存, ROUND(AVG(price), 2) AS 均价
        FROM demo_book
        GROUP BY category
        ORDER BY 总库存 DESC
        """,
    )
    show(cur, "SELECT title, price FROM demo_book WHERE price BETWEEN 20 AND 100 ORDER BY price")
    show(cur, "SELECT title FROM demo_book WHERE title LIKE %s", ("%系统%",))

    section("6. 约束生效验证（唯一键 / CHECK）")
    for desc, sql, params in [
        ("重复 ISBN", "INSERT INTO demo_book (isbn, title, category, price, stock) VALUES (%s,%s,%s,%s,%s)",
         ("9787111000001", "重复书", "计算机", 10, 1)),
        ("负库存", "UPDATE demo_book SET stock = -1 WHERE book_id = 1", None),
    ]:
        try:
            cur.execute(sql, params)
            conn.commit()
            print(f"\n[{desc}] 未被拦截（异常！）")
        except Exception as e:
            conn.rollback()
            print(f"\n[{desc}] 被数据库拦截 -> {type(e).__name__}: {e.args[1] if len(e.args) > 1 else e}")

    section("7. 事务：借出 3 本却库存不足，整体回滚")
    cur.execute("SELECT stock FROM demo_book WHERE isbn = %s", ("9787020000003",))
    before = cur.fetchone()[0]
    print(f"\n操作前库存 = {before}")
    try:
        cur.execute("UPDATE demo_book SET stock = stock - 3 WHERE isbn = %s", ("9787020000003",))
        cur.execute("SELECT stock FROM demo_book WHERE isbn = %s", ("9787020000003",))
        mid = cur.fetchone()[0]
        print(f"事务中库存 = {mid}（尚未提交）")
        raise RuntimeError("业务校验失败：库存不足，放弃本次操作")
    except RuntimeError as e:
        conn.rollback()
        print(f"捕获异常 -> {e} -> rollback()")
    cur.execute("SELECT stock FROM demo_book WHERE isbn = %s", ("9787020000003",))
    after = cur.fetchone()[0]
    print(f"回滚后库存 = {after}  (一致: {before == after})")

    section("8. 删除数据（DELETE）")
    show(cur, "DELETE FROM demo_book WHERE category = %s", ("科幻小说",))
    conn.commit()
    show(cur, "SELECT COUNT(*) AS remain FROM demo_book")
    show(cur, "SHOW INDEX FROM demo_book")

    cur.close()
    conn.close()
    print("\n实验 0 第 1 步完成。")


if __name__ == "__main__":
    main_guard(run)
