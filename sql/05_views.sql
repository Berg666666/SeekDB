-- ============================================================================
-- 智能图书馆管理系统 · 视图与安全机制
-- 前置：01_schema.sql / 02_index.sql / 03_seed.sql
--
-- 视图的作用
--   1. 把分散在多张表的复杂 JOIN 固定下来，前端与报表复用同一口径
--   2. 收敛可见字段：视图内已过滤 status='ON_SHELF'，避免各处漏写条件
--   3. 调整口径时只改视图，不必改应用代码
--
-- 两条重要约定（审查后修正）
--   A. 罚款必须先在子查询里聚合成「每借阅一行」，再与借阅表关联。
--      直接 JOIN fine_record 会让「一次借阅两条罚款」的借阅在视图中出现两行，
--      导致列表重复、COUNT 虚增（实测：total_borrow 31 -> 32）。
--   B. 逾期天数用 CURDATE() 实时计算，不写死日期；
--      写死日期会让视图在基线日期之后返回错误的逾期天数。
-- ============================================================================

USE library;

-- ----------------------------------------------------------------------------
-- V1. 公开图书视图
--     只暴露在架图书的公开信息，并聚合作者；读者端列表与语义检索共用
--     注意：available_copies=0 的书仍在视图中（在架但已借完），
--           需要「仅看可借」时额外加 available_copies > 0
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_book_public AS
SELECT b.book_id,
       b.isbn,
       b.title,
       c.name                                        AS category,
       b.publisher,
       b.publish_year,
       b.price,
       b.description,
       b.total_copies,
       b.available_copies,
       b.cover_path,
       GROUP_CONCAT(a.name ORDER BY ba.author_order) AS authors
FROM book b
JOIN category c          ON c.category_id = b.category_id
LEFT JOIN book_author ba ON ba.book_id = b.book_id
LEFT JOIN author a       ON a.author_id = ba.author_id
WHERE b.status = 'ON_SHELF'
GROUP BY b.book_id, b.isbn, b.title, c.name, b.publisher, b.publish_year,
         b.price, b.description, b.total_copies, b.available_copies, b.cover_path;

-- ----------------------------------------------------------------------------
-- V2. 借阅概要视图
--     借阅 + 读者 + 图书 + 类别，罚款按借阅聚合，保证「一次借阅一行」
--     fine_status 汇总口径：存在未缴则 UNPAID，否则 PAID；无罚款为 '-'
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_borrow_summary AS
SELECT br.borrow_id,
       br.reader_id,
       r.reader_no,
       u.real_name                                   AS reader_name,
       br.book_id,
       bk.title                                      AS book_title,
       ca.name                                       AS category,
       br.borrow_date,
       br.due_date,
       br.return_date,
       br.renew_count,
       br.status,
       br.active_flag,
       CASE WHEN br.active_flag = 1 AND br.due_date < CURDATE()
            THEN DATEDIFF(CURDATE(), br.due_date) ELSE 0 END AS overdue_days,
       COALESCE(f.fine_count, 0)                     AS fine_count,
       COALESCE(f.fine_amount, 0)                    AS fine_amount,
       COALESCE(f.fine_status, '-')                  AS fine_status
FROM borrow_record br
JOIN reader    r  ON r.reader_id = br.reader_id
JOIN sys_user  u  ON u.user_id = r.user_id
JOIN book      bk ON bk.book_id = br.book_id
JOIN category  ca ON ca.category_id = bk.category_id
LEFT JOIN (
    -- 先聚合：每个借阅一行，避免一次借阅多条罚款导致行重复
    SELECT borrow_id,
           COUNT(*)    AS fine_count,
           SUM(amount) AS fine_amount,
           CASE WHEN SUM(CASE WHEN status = 'UNPAID' THEN 1 ELSE 0 END) > 0
                THEN 'UNPAID' ELSE 'PAID' END AS fine_status
    FROM fine_record
    GROUP BY borrow_id
) f ON f.borrow_id = br.borrow_id;

-- ----------------------------------------------------------------------------
-- V3. 逾期清单视图
--     在借且已过应还日期，附逾期天数与预计罚款（0.2 元/天）
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_overdue AS
SELECT borrow_id, reader_no, reader_name, book_title, category,
       due_date, overdue_days,
       -- 0.20 是 SQL 侧的基准值，保证 04_queries.sql 的演示查询自洽。
       -- 应用侧的「预计罚款」按 FINE_PER_DAY 配置重算（stats_service.overdue_list），
       -- 两边口径不同时要以配置为准——启动日志会对不一致告警。
       ROUND(overdue_days * 0.20, 2) AS estimated_fine
FROM v_borrow_summary
WHERE active_flag = 1 AND overdue_days > 0;

-- ----------------------------------------------------------------------------
-- V4. 读者借阅统计视图
--     借阅与罚款各自预聚合后关联，读者一行，不会因明细条数不同而虚增
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_reader_stat AS
SELECT r.reader_id,
       r.reader_no,
       u.real_name                                   AS reader_name,
       r.max_borrow,
       r.status                                      AS reader_status,
       r.expire_date,
       COALESCE(b.total_borrow, 0)                   AS total_borrow,
       COALESCE(b.active_borrow, 0)                  AS active_borrow,
       COALESCE(b.overdue_borrow, 0)                 AS overdue_borrow,
       COALESCE(f.unpaid_fine, 0)                    AS unpaid_fine
FROM reader r
JOIN sys_user u ON u.user_id = r.user_id
LEFT JOIN (
    SELECT reader_id,
           COUNT(*)                                         AS total_borrow,
           SUM(CASE WHEN active_flag = 1 THEN 1 ELSE 0 END)  AS active_borrow,
           SUM(CASE WHEN active_flag = 1 AND due_date < CURDATE()
                    THEN 1 ELSE 0 END)                       AS overdue_borrow
    FROM borrow_record
    GROUP BY reader_id
) b ON b.reader_id = r.reader_id
LEFT JOIN (
    SELECT br.reader_id, SUM(f.amount) AS unpaid_fine
    FROM fine_record f
    JOIN borrow_record br ON br.borrow_id = f.borrow_id
    WHERE f.status = 'UNPAID'
    GROUP BY br.reader_id
) f ON f.reader_id = r.reader_id;

-- ----------------------------------------------------------------------------
-- V5. 读者维护视图
--     后台读者管理需要同时看到「账号」与「档案」两个层面：
--       user_status   ACTIVE/DISABLED  → 能不能登录
--       reader_status NORMAL/FROZEN    → 能不能借书
--     若直接在 v_reader_stat 上再 JOIN sys_user，会与它内部的聚合重复，
--     因此这里单独建一个口径明确的管理视图。
-- ----------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_reader_admin AS
SELECT r.reader_id,
       r.user_id,
       u.username,
       u.real_name                                   AS reader_name,
       u.phone,
       r.reader_no,
       r.max_borrow,
       r.status                                      AS reader_status,
       u.status                                      AS user_status,
       r.register_date,
       r.expire_date,
       COALESCE(b.active_borrow, 0)                   AS active_borrow,
       COALESCE(b.total_borrow, 0)                    AS total_borrow,
       COALESCE(b.overdue_borrow, 0)                  AS overdue_borrow,
       COALESCE(f.unpaid_fine, 0)                     AS unpaid_fine
FROM reader r
JOIN sys_user u ON u.user_id = r.user_id
LEFT JOIN (
    SELECT reader_id,
           SUM(CASE WHEN active_flag = 1 THEN 1 ELSE 0 END)  AS active_borrow,
           COUNT(*)                                          AS total_borrow,
           SUM(CASE WHEN active_flag = 1 AND due_date < CURDATE()
                    THEN 1 ELSE 0 END)                       AS overdue_borrow
    FROM borrow_record
    GROUP BY reader_id
) b ON b.reader_id = r.reader_id
LEFT JOIN (
    SELECT br.reader_id, SUM(f.amount) AS unpaid_fine
    FROM fine_record f
    JOIN borrow_record br ON br.borrow_id = f.borrow_id
    WHERE f.status = 'UNPAID'
    GROUP BY br.reader_id
) f ON f.reader_id = r.reader_id;

-- ----------------------------------------------------------------------------
-- V6. 最佳实践说明（对应报告模板 6.3 安全机制）
--
--   数据库账号最小权限：应用使用独立账号，仅授予 library 库的
--   SELECT / INSERT / UPDATE / DELETE，不授予 DROP / ALTER / GRANT。
--   已由 scripts/init_app_user.py 落实（init_db.py 调用），默认账号 libapp：
--     CREATE USER 'libapp'@'%' IDENTIFIED BY '<强口令>';
--     GRANT SELECT, INSERT, UPDATE, DELETE ON library.* TO 'libapp'@'%';
--     FLUSH PRIVILEGES;
--
--   权限控制的三层落实：
--     1. 会话层：SessionMiddleware 保存 user_id，每次请求校验账号状态
--     2. 服务层：require_admin / require_reader 依赖注入校验角色
--     3. 数据层：本人数据一律用会话中的 reader_id 拼 WHERE，不接受前端传入
-- ----------------------------------------------------------------------------
