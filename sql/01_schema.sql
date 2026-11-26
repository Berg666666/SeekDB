-- ============================================================================
-- 智能图书馆管理系统 · 建库建表
-- 数据库：SeekDB 1.4.0 (MySQL 5.7 协议兼容)
--
-- 方言限制（实测，详见 docs/阶段三-数据库实现.md 第 5 节）
--   1. ENUM 列一旦建立索引，用字符串等值查询会返回 1210 Invalid argument；
--      因此本设计统一用 VARCHAR(16) + CHECK 约束表达枚举，功能等价且可查询。
--   2. 向量索引不支持 ALTER TABLE ADD VECTOR INDEX，必须内联在 CREATE TABLE。
--
-- 说明：本文件只建表与约束；普通索引/全文索引见 02_index.sql。
-- 执行顺序：01_schema.sql -> 02_index.sql -> 03_seed.sql
-- ============================================================================

DROP DATABASE IF EXISTS library;
CREATE DATABASE library DEFAULT CHARSET utf8mb4;
USE library;

-- ----------------------------------------------------------------------------
-- 1. 系统用户
--    两类角色：ADMIN（管理员/馆员）、READER（读者）
--    只有 READER 会关联 reader 档案行，ADMIN 没有档案
-- ----------------------------------------------------------------------------
CREATE TABLE sys_user (
    user_id       INT AUTO_INCREMENT PRIMARY KEY,
    username      VARCHAR(50)  NOT NULL,
    password_hash VARCHAR(100) NOT NULL COMMENT 'bcrypt 哈希，不存明文',
    role          VARCHAR(16)  NOT NULL,
    real_name     VARCHAR(50)  NOT NULL,
    phone         VARCHAR(20)  NULL,
    status        VARCHAR(16)  NOT NULL DEFAULT 'ACTIVE'
                  COMMENT '禁用后不可登录，但历史记录保留',
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_username (username),
    CONSTRAINT ck_user_role   CHECK (role   IN ('ADMIN','READER')),
    CONSTRAINT ck_user_status CHECK (status IN ('ACTIVE','DISABLED'))
) COMMENT='系统用户（管理员/读者）';

-- ----------------------------------------------------------------------------
-- 2. 读者档案
--    max_borrow 为借阅上限；status 冻结后不可再借
-- ----------------------------------------------------------------------------
CREATE TABLE reader (
    reader_id     INT AUTO_INCREMENT PRIMARY KEY,
    user_id       INT NOT NULL,
    reader_no     VARCHAR(20) NOT NULL COMMENT '读者证号',
    max_borrow    INT NOT NULL DEFAULT 5,
    status        VARCHAR(16) NOT NULL DEFAULT 'NORMAL',
    register_date DATE NOT NULL,
    expire_date   DATE NOT NULL,
    UNIQUE KEY uk_reader_no (reader_no),
    UNIQUE KEY uk_reader_user (user_id),
    CONSTRAINT fk_reader_user FOREIGN KEY (user_id)
        REFERENCES sys_user (user_id) ON DELETE CASCADE,
    CONSTRAINT ck_reader_max CHECK (max_borrow BETWEEN 1 AND 20),
    CONSTRAINT ck_reader_dates CHECK (expire_date > register_date),
    CONSTRAINT ck_reader_status CHECK (status IN ('NORMAL','FROZEN'))
) COMMENT='读者档案';

-- ----------------------------------------------------------------------------
-- 3. 图书类别
--    parent_id 自关联，预留二级分类能力；当前 9 个类别均为一级
-- ----------------------------------------------------------------------------
CREATE TABLE category (
    category_id INT AUTO_INCREMENT PRIMARY KEY,
    name        VARCHAR(30) NOT NULL,
    parent_id   INT NULL,
    description VARCHAR(200) NULL,
    UNIQUE KEY uk_category_name (name),
    CONSTRAINT fk_category_parent FOREIGN KEY (parent_id)
        REFERENCES category (category_id) ON DELETE SET NULL
) COMMENT='图书类别';

-- ----------------------------------------------------------------------------
-- 4. 作者
--    与图书是多对多（通过 book_author），支持合著
-- ----------------------------------------------------------------------------
CREATE TABLE author (
    author_id INT AUTO_INCREMENT PRIMARY KEY,
    name      VARCHAR(60) NOT NULL,
    country   VARCHAR(30) NULL,
    bio       VARCHAR(300) NULL,
    UNIQUE KEY uk_author_name (name)
) COMMENT='作者';

-- ----------------------------------------------------------------------------
-- 5. 图书
--    price 允许 NULL：素材库中 7 本书缺定价，不臆造
--    available_copies 由借还事务维护，CHECK 保证永不为负、不超过总册
--    source_book_code 保留素材库原始编号 B001..B100，便于追溯
-- ----------------------------------------------------------------------------
CREATE TABLE book (
    book_id          INT AUTO_INCREMENT PRIMARY KEY,
    isbn             VARCHAR(20)  NOT NULL,
    title            VARCHAR(150) NOT NULL,
    publisher        VARCHAR(80)  NOT NULL,
    publish_year     SMALLINT     NOT NULL,
    category_id      INT          NOT NULL,
    price            DECIMAL(8,2) NULL,
    description      VARCHAR(600) NOT NULL,
    total_copies     INT NOT NULL DEFAULT 1,
    available_copies INT NOT NULL DEFAULT 1,
    status           VARCHAR(16) NOT NULL DEFAULT 'ON_SHELF',
    cover_path       VARCHAR(120) NULL COMMENT '相对 assets/book_library 的封面路径',
    source_book_code VARCHAR(10)  NULL COMMENT '素材库原始编号',
    created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                     ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_isbn (isbn),
    CONSTRAINT fk_book_category FOREIGN KEY (category_id)
        REFERENCES category (category_id) ON DELETE RESTRICT,
    CONSTRAINT ck_book_copies CHECK (available_copies BETWEEN 0 AND total_copies),
    CONSTRAINT ck_book_total CHECK (total_copies >= 1),
    CONSTRAINT ck_book_year CHECK (publish_year BETWEEN 1000 AND 2100),
    CONSTRAINT ck_book_price CHECK (price IS NULL OR price >= 0),
    CONSTRAINT ck_book_status CHECK (status IN ('ON_SHELF','OFF_SHELF'))
) COMMENT='图书';

-- ----------------------------------------------------------------------------
-- 6. 图书-作者（多对多）
--    author_order 记录署名顺序，主键 (book_id, author_id) 防重复署名
-- ----------------------------------------------------------------------------
CREATE TABLE book_author (
    book_id      INT NOT NULL,
    author_id    INT NOT NULL,
    author_order TINYINT NOT NULL DEFAULT 1,
    PRIMARY KEY (book_id, author_id),
    CONSTRAINT fk_ba_book FOREIGN KEY (book_id)
        REFERENCES book (book_id) ON DELETE CASCADE,
    CONSTRAINT fk_ba_author FOREIGN KEY (author_id)
        REFERENCES author (author_id) ON DELETE RESTRICT,
    CONSTRAINT ck_ba_order CHECK (author_order >= 1)
) COMMENT='图书作者关联（支持合著）';

-- ----------------------------------------------------------------------------
-- 7. 借阅记录
--    active_flag：在借时为 1，结束时置 NULL
--      -> uk_active(reader_id, book_id, active_flag) 让数据库层面
--         阻止同一读者对同一本书重复在借，同时允许保留多条历史记录
--         （唯一索引允许多个 NULL）
--    ck_br_active 强制 status 与 active_flag 语义一致，防止手工写错
-- ----------------------------------------------------------------------------
CREATE TABLE borrow_record (
    borrow_id   INT AUTO_INCREMENT PRIMARY KEY,
    reader_id   INT NOT NULL,
    book_id     INT NOT NULL,
    borrow_date DATE NOT NULL,
    due_date    DATE NOT NULL COMMENT '借出日 + 30 天；续借顺延',
    return_date DATE NULL,
    renew_count TINYINT NOT NULL DEFAULT 0,
    status      VARCHAR(16) NOT NULL DEFAULT 'BORROWED',
    operator_id INT NULL COMMENT '经办馆员，代办时记录',
    active_flag TINYINT NULL,
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uk_active (reader_id, book_id, active_flag),
    CONSTRAINT fk_br_reader FOREIGN KEY (reader_id)
        REFERENCES reader (reader_id) ON DELETE RESTRICT,
    CONSTRAINT fk_br_book FOREIGN KEY (book_id)
        REFERENCES book (book_id) ON DELETE RESTRICT,
    CONSTRAINT fk_br_operator FOREIGN KEY (operator_id)
        REFERENCES sys_user (user_id) ON DELETE SET NULL,
    CONSTRAINT ck_br_renew CHECK (renew_count BETWEEN 0 AND 2),
    CONSTRAINT ck_br_dates CHECK (
        due_date >= borrow_date
        AND (return_date IS NULL OR return_date >= borrow_date)
    ),
    CONSTRAINT ck_br_active CHECK (
        (status = 'BORROWED' AND active_flag = 1)
        OR (status <> 'BORROWED' AND active_flag IS NULL)
    ),
    CONSTRAINT ck_br_status CHECK (status IN ('BORROWED','RETURNED','LOST'))
) COMMENT='借阅记录';

-- ----------------------------------------------------------------------------
-- 8. 罚款记录
--    逾期 0.2 元/天；遗失按书价 2 倍；损坏按书价 50%
--    书价为 NULL 时由服务层按类别均价兜底（见文档说明）
--
--    结算字段成组出现，由 ck_fine_paid 强制：状态与结算信息不能各说各话
--      status='PAID'   -> paid_at / pay_channel 必须齐全
--      status='UNPAID' -> 三者必须全为 NULL（不能留半缴状态）
--    pay_channel 区分「柜台代缴」与「读者自助」，便于统计自助缴费占比；
--    paid_by 记录结算人，读者自助时就是读者本人。
--    注意：paid_by 用 ON DELETE SET NULL 且**不进入** ck_fine_paid，
--          否则注销账号会因把 paid_by 置空而违反 CHECK。
-- ----------------------------------------------------------------------------
CREATE TABLE fine_record (
    fine_id     INT AUTO_INCREMENT PRIMARY KEY,
    borrow_id   INT NOT NULL,
    amount      DECIMAL(8,2) NOT NULL,
    reason      VARCHAR(16) NOT NULL,
    status      VARCHAR(16) NOT NULL DEFAULT 'UNPAID',
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    paid_at     DATETIME NULL,
    pay_channel VARCHAR(16) NULL COMMENT 'COUNTER 柜台代缴 / ONLINE 读者自助',
    paid_by     INT NULL COMMENT '结算人 user_id；读者自助时为本人',
    CONSTRAINT fk_fine_borrow FOREIGN KEY (borrow_id)
        REFERENCES borrow_record (borrow_id) ON DELETE CASCADE,
    CONSTRAINT fk_fine_paid_by FOREIGN KEY (paid_by)
        REFERENCES sys_user (user_id) ON DELETE SET NULL,
    CONSTRAINT ck_fine_amount CHECK (amount >= 0),
    CONSTRAINT ck_fine_reason CHECK (reason IN ('OVERDUE','LOST','DAMAGED')),
    CONSTRAINT ck_fine_status CHECK (status IN ('UNPAID','PAID')),
    CONSTRAINT ck_fine_channel CHECK (
        pay_channel IS NULL OR pay_channel IN ('COUNTER','ONLINE')
    ),
    CONSTRAINT ck_fine_paid CHECK (
        (status = 'PAID' AND paid_at IS NOT NULL AND pay_channel IS NOT NULL)
        OR (status = 'UNPAID' AND paid_at IS NULL AND pay_channel IS NULL)
    )
) COMMENT='罚款记录';

-- ----------------------------------------------------------------------------
-- 9. 图书语义向量
--    source_hash = SHA-256(source_text)，用于增量重建：内容没变就不重算向量
--    ON DELETE CASCADE：删书时向量同步清理
--    注意：SeekDB 不支持 ALTER TABLE ADD VECTOR INDEX，向量索引必须在此内联创建
-- ----------------------------------------------------------------------------
CREATE TABLE book_embedding (
    book_id     INT PRIMARY KEY,
    source_text VARCHAR(900) NOT NULL,
    source_hash CHAR(64)     NOT NULL,
    model_name  VARCHAR(60)  NOT NULL,
    dim         SMALLINT     NOT NULL,
    embedding   VECTOR(512),
    updated_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_emb_book FOREIGN KEY (book_id)
        REFERENCES book (book_id) ON DELETE CASCADE,
    VECTOR INDEX vidx_embedding (embedding)
        WITH (distance=cosine, type=hnsw, lib=vsag)
) COMMENT='图书语义向量（HNSW 余弦索引）';

-- ----------------------------------------------------------------------------
-- 10. 操作日志
--     user_id 置空而非级联删除，保留审计痕迹
-- ----------------------------------------------------------------------------
CREATE TABLE operation_log (
    log_id      BIGINT AUTO_INCREMENT PRIMARY KEY,
    user_id     INT NULL,
    action      VARCHAR(40) NOT NULL COMMENT '如 LOGIN/BORROW/RETURN/BOOK_DELETE',
    target_type VARCHAR(30) NULL,
    target_id   VARCHAR(40) NULL,
    detail      VARCHAR(1000) NULL COMMENT 'JSON 文本',
    ip          VARCHAR(45) NULL,
    created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_log_user FOREIGN KEY (user_id)
        REFERENCES sys_user (user_id) ON DELETE SET NULL
) COMMENT='操作日志（审计）';
