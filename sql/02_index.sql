-- ============================================================================
-- 智能图书馆管理系统 · 索引设计
-- 前置：01_schema.sql
--
-- 设计原则
--   1. 联合索引按「等值列在前、范围列在后」，遵守最左前缀
--   2. 条件列不使用函数（如 DATE(borrow_date)），否则索引失效
--   3. 索引不是越多越好：book 写操作会维护所有二级索引，只建真实查询用到的
--   4. 唯一约束（uk_username/uk_isbn/uk_active 等）已在 01_schema.sql 定义，
--      这里只补充「为查询性能而建」的索引
--   5. 向量索引不支持 ALTER，已在 01_schema.sql 内联；此处只补全文索引
-- ============================================================================

USE library;

-- ----------------------------------------------------------------------------
-- book
-- ----------------------------------------------------------------------------

-- 书名前缀查询（"数据库%"）。用前缀索引限制长度，避免整列索引过大
ALTER TABLE book ADD INDEX idx_book_title (title(64));

-- 「某类别下的在架图书」：category_id 等值 + status 等值，最左前缀可单独用 category_id
ALTER TABLE book ADD INDEX idx_book_cat_status (category_id, status);

-- 「仅看可借」筛选与库存概览：status 等值 + available_copies 范围
ALTER TABLE book ADD INDEX idx_book_status_avail (status, available_copies);

-- 按出版年筛选（年代区间查询）
ALTER TABLE book ADD INDEX idx_book_year (publish_year);

-- 中文全文索引（ngram 解析器）：作为关键词检索基线
-- 注意：默认解析器按空格分词，对中文返回空结果，必须指定 ngram
ALTER TABLE book ADD FULLTEXT INDEX ft_book_text (title, description) WITH PARSER ngram;

-- ----------------------------------------------------------------------------
-- book_author
-- ----------------------------------------------------------------------------

-- 按作者查书。主键 (book_id, author_id) 以 book_id 打头，无法覆盖「已知作者查书」方向
ALTER TABLE book_author ADD INDEX idx_ba_author (author_id);

-- ----------------------------------------------------------------------------
-- borrow_record（数据量最大、查询最频繁）
-- ----------------------------------------------------------------------------

-- 「我的借阅」「某读者在借数量校验」
ALTER TABLE borrow_record ADD INDEX idx_br_reader_status (reader_id, status);

-- 「某书的在借记录」「删除图书前校验」
ALTER TABLE borrow_record ADD INDEX idx_br_book_status (book_id, status);

-- 逾期清单扫描：status 等值 + due_date 范围
ALTER TABLE borrow_record ADD INDEX idx_br_due (status, due_date);

-- 借阅日期区间统计（本月/上月借阅量）
ALTER TABLE borrow_record ADD INDEX idx_br_date (borrow_date);

-- ----------------------------------------------------------------------------
-- fine_record
-- ----------------------------------------------------------------------------

-- 未缴罚款列表 / 按状态汇总金额
ALTER TABLE fine_record ADD INDEX idx_fine_status (status);
ALTER TABLE fine_record ADD INDEX idx_fine_borrow (borrow_id);

-- ----------------------------------------------------------------------------
-- operation_log
-- ----------------------------------------------------------------------------

-- 按人按时间审计
ALTER TABLE operation_log ADD INDEX idx_log_user_time (user_id, created_at);
ALTER TABLE operation_log ADD INDEX idx_log_action_time (action, created_at);
