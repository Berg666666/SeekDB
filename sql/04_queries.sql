-- ============================================================================
-- 智能图书馆管理系统 · 演示查询集
-- 前置：01_schema.sql / 02_index.sql / 03_seed.sql / sync_embeddings.py
--
-- 用法一（推荐，带格式化输出与执行计划）：
--     python scripts/run_queries.py
-- 用法二（手工）：
--     mysql -h127.0.0.1 -P2881 -uroot library < sql/04_queries.sql
--
-- 说明：B 部分的向量查询依赖会话变量 @qvec（512 维查询向量文本），
--       由 scripts/run_queries.py 在运行前注入；手工执行时 B 部分会因
--       @qvec 为 NULL 而无结果，属预期。
-- ============================================================================

USE library;

-- ============================================================================
-- A 部分：纯 SQL（多表关联 + 聚合统计 + 索引验证）
-- ============================================================================

-- A1. 多表 JOIN：图书 + 类别 + 作者（多对多聚合）
--     展示 book / category / book_author / author 四表关联
--     注意：SEPARATOR 必须写在 ORDER BY 之后，顺序颠倒才是真正的语法错误
SELECT b.book_id,
       b.title,
       c.name                                        AS 类别,
       GROUP_CONCAT(a.name ORDER BY ba.author_order SEPARATOR '、') AS 作者,
       b.publisher,
       b.publish_year,
       b.available_copies,
       b.total_copies
FROM book b
JOIN category c        ON c.category_id = b.category_id
LEFT JOIN book_author ba ON ba.book_id = b.book_id
LEFT JOIN author a       ON a.author_id = ba.author_id
WHERE b.status = 'ON_SHELF'
GROUP BY b.book_id, b.title, c.name, b.publisher, b.publish_year,
         b.available_copies, b.total_copies
ORDER BY b.book_id
LIMIT 10;

-- A2. 多表 JOIN：某读者的完整借阅档案（读者 + 用户 + 图书 + 类别 + 罚款）
--     注意：罚款必须先在子查询里按借阅聚合，否则「一次借阅两条罚款」
--           （如逾期 + 损坏）会让同一条借阅在结果里出现两行
SELECT br.borrow_id,
       bk.title                                   AS 书名,
       ca.name                                    AS 类别,
       br.borrow_date,
       br.due_date,
       br.return_date,
       br.renew_count                             AS 续借次数,
       br.status                                  AS 状态,
       CASE WHEN br.active_flag = 1 AND br.due_date < CURDATE()
            THEN DATEDIFF(CURDATE(), br.due_date) ELSE 0 END AS 逾期天数,
       COALESCE(f.fine_count, 0)                  AS 罚款笔数,
       COALESCE(f.fine_amount, 0)                 AS 罚款金额,
       COALESCE(f.fine_status, '-')               AS 罚款状态
FROM borrow_record br
JOIN reader  r  ON r.reader_id = br.reader_id
JOIN sys_user u ON u.user_id = r.user_id
JOIN book    bk ON bk.book_id = br.book_id
JOIN category ca ON ca.category_id = bk.category_id
LEFT JOIN (
    SELECT borrow_id, COUNT(*) AS fine_count, SUM(amount) AS fine_amount,
           CASE WHEN SUM(CASE WHEN status = 'UNPAID' THEN 1 ELSE 0 END) > 0
                THEN 'UNPAID' ELSE 'PAID' END AS fine_status
    FROM fine_record GROUP BY borrow_id
) f ON f.borrow_id = br.borrow_id
WHERE u.username = 'reader01'
ORDER BY br.borrow_date DESC;

-- A3. 聚合统计：热门图书 Top 10（按历史借阅次数）
SELECT bk.book_id,
       bk.title,
       ca.name              AS 类别,
       COUNT(br.borrow_id)  AS 借阅次数,
       SUM(CASE WHEN br.active_flag = 1 THEN 1 ELSE 0 END) AS 当前在借
FROM borrow_record br
JOIN book bk     ON bk.book_id = br.book_id
JOIN category ca ON ca.category_id = bk.category_id
GROUP BY bk.book_id, bk.title, ca.name
ORDER BY 借阅次数 DESC, bk.book_id
LIMIT 10;

-- A4. 聚合统计：各类别借阅量与馆藏周转
--     注意：不能 book JOIN borrow_record 后直接 SUM(total_copies)，
--           因为一本书有 N 条借阅就会被重复计 N 次（实测虚增约 5 倍）。
--           正确做法是「图书」与「借阅」各自先聚合，再按类别关联。
SELECT ca.name                                                AS 类别,
       b.book_cnt                                             AS 品种数,
       b.copy_cnt                                             AS 总册数,
       COALESCE(br.borrow_cnt, 0)                             AS 累计借阅,
       ROUND(COALESCE(br.borrow_cnt, 0) / b.copy_cnt, 2)      AS 每册周转次数
FROM category ca
JOIN (
    SELECT category_id, COUNT(*) AS book_cnt, SUM(total_copies) AS copy_cnt
    FROM book GROUP BY category_id
) b  ON b.category_id = ca.category_id
LEFT JOIN (
    SELECT bk.category_id, COUNT(*) AS borrow_cnt
    FROM borrow_record br JOIN book bk ON bk.book_id = br.book_id
    GROUP BY bk.category_id
) br ON br.category_id = ca.category_id
ORDER BY 累计借阅 DESC;

-- A5. 聚合统计：按月借阅趋势（近 6 个月）
SELECT DATE_FORMAT(borrow_date, '%Y-%m') AS 月份,
       COUNT(*)                          AS 借阅笔数
FROM borrow_record
WHERE borrow_date >= DATE_SUB(CURDATE(), INTERVAL 6 MONTH)
  AND borrow_date <= CURDATE()
GROUP BY DATE_FORMAT(borrow_date, '%Y-%m')
ORDER BY 月份;

-- A6. 逾期清单（在借且已过期）
SELECT br.borrow_id,
       r.reader_no,
       u.real_name                AS 读者,
       bk.title                   AS 书名,
       br.due_date                AS 应还日期,
       DATEDIFF(CURDATE(), br.due_date)   AS 逾期天数,
       ROUND(DATEDIFF(CURDATE(), br.due_date) * 0.20, 2) AS 预计罚款
FROM borrow_record br
JOIN reader    r  ON r.reader_id = br.reader_id
JOIN sys_user  u  ON u.user_id = r.user_id
JOIN book      bk ON bk.book_id = br.book_id
WHERE br.active_flag = 1
  AND br.due_date < CURDATE()
ORDER BY 逾期天数 DESC;

-- A7. 库存概览 + 预警（可借为 0 或在架率低于 30%）
SELECT bk.book_id,
       bk.title,
       bk.total_copies,
       bk.available_copies,
       ROUND(bk.available_copies / bk.total_copies * 100, 1) AS 在架率百分比,
       CASE WHEN bk.available_copies = 0 THEN '全部借出'
            WHEN bk.available_copies / bk.total_copies < 0.3 THEN '库存紧张'
            ELSE '正常' END AS 预警
FROM book bk
WHERE bk.status = 'ON_SHELF'
  AND bk.available_copies / bk.total_copies < 0.3
ORDER BY 在架率百分比
LIMIT 15;

-- A8. 罚款汇总（按读者 + 状态）
SELECT r.reader_no,
       u.real_name                          AS 读者,
       SUM(CASE WHEN f.status = 'UNPAID' THEN 1 ELSE 0 END)     AS 未缴笔数,
       SUM(CASE WHEN f.status = 'UNPAID' THEN f.amount ELSE 0 END) AS 未缴金额,
       SUM(CASE WHEN f.status = 'PAID'   THEN f.amount ELSE 0 END) AS 已缴金额
FROM fine_record f
JOIN borrow_record br ON br.borrow_id = f.borrow_id
JOIN reader        r  ON r.reader_id = br.reader_id
JOIN sys_user      u  ON u.user_id = r.user_id
GROUP BY r.reader_no, u.real_name
HAVING 未缴笔数 > 0
ORDER BY 未缴金额 DESC;

-- A9. 索引使用验证：按类别 + 在架状态筛选
EXPLAIN SELECT book_id, title
FROM book
WHERE category_id = 1 AND status = 'ON_SHELF'
ORDER BY title
LIMIT 10;

-- A10. 索引使用验证：逾期清单扫描
EXPLAIN SELECT borrow_id
FROM borrow_record
WHERE status = 'BORROWED' AND due_date < CURDATE();

-- A11. 索引使用验证：按作者查书
EXPLAIN SELECT b.title
FROM book b
JOIN book_author ba ON ba.book_id = b.book_id
WHERE ba.author_id = 1;

-- A12. 视图：公开图书（前端列表与语义检索共用的口径）
SELECT book_id, title, category, authors, available_copies
FROM v_book_public
WHERE available_copies > 0
ORDER BY book_id
LIMIT 8;

-- A13. 视图：逾期清单（在借超期 + 预计罚款）
SELECT reader_no, reader_name, book_title, due_date, overdue_days, estimated_fine
FROM v_overdue
ORDER BY overdue_days DESC
LIMIT 10;

-- A14. 视图：读者借阅额度使用情况（含未缴罚款）
SELECT reader_no, reader_name, max_borrow, active_borrow,
       total_borrow, overdue_borrow, unpaid_fine
FROM v_reader_stat
ORDER BY unpaid_fine DESC, active_borrow DESC
LIMIT 10;

-- ============================================================================
-- B 部分：向量语义检索（依赖 @qvec）
-- ============================================================================

-- B1. 语义检索 Top-5（走 HNSW 向量索引）
SELECT bk.book_id,
       bk.title,
       ca.name                                       AS 类别,
       bk.available_copies,
       bk.status,
       ROUND(1 - Cosine_distance(e.embedding, @qvec), 4) AS 匹配度
FROM book bk
JOIN book_embedding e  ON e.book_id = bk.book_id
JOIN category ca       ON ca.category_id = bk.category_id
WHERE bk.status = 'ON_SHELF'
ORDER BY Cosine_distance(e.embedding, @qvec) APPROXIMATE
LIMIT 5;

-- B2. 语义检索 + 结构化过滤（仅看可借 + 指定类别）
SELECT bk.book_id,
       bk.title,
       bk.available_copies,
       ROUND(1 - Cosine_distance(e.embedding, @qvec), 4) AS 匹配度
FROM book bk
JOIN book_embedding e ON e.book_id = bk.book_id
WHERE bk.status = 'ON_SHELF'
  AND bk.available_copies > 0
  AND bk.category_id = 1
ORDER BY Cosine_distance(e.embedding, @qvec)
LIMIT 5;

-- B3. 相似图书推荐（种子 book_id = 1《三体》，排除自身）
SELECT bk.book_id,
       bk.title,
       ca.name AS 类别,
       ROUND(1 - Cosine_distance(
             e.embedding,
             (SELECT embedding FROM book_embedding WHERE book_id = 1)), 4) AS 相似度
FROM book bk
JOIN book_embedding e ON e.book_id = bk.book_id
JOIN category ca      ON ca.category_id = bk.category_id
WHERE bk.book_id <> 1
  AND bk.status = 'ON_SHELF'
ORDER BY 相似度 DESC
LIMIT 6;

-- B4. 向量检索执行计划（应出现 VECTOR INDEX SCAN）
EXPLAIN SELECT bk.book_id
FROM book bk
JOIN book_embedding e ON e.book_id = bk.book_id
ORDER BY Cosine_distance(e.embedding, @qvec) APPROXIMATE
LIMIT 5;
