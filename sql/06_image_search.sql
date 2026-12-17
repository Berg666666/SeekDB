-- 非破坏性迁移：单独启用图像封面检索，不要通过重跑 01_schema.sql 应用。
-- 向量维度与 IMAGE_MODEL_NAME=openai/clip-vit-base-patch32 的图像特征一致。
CREATE TABLE IF NOT EXISTS book_image_embedding (
    book_id     INT PRIMARY KEY,
    source_hash CHAR(64) NOT NULL,
    model_name  VARCHAR(120) NOT NULL,
    dim         SMALLINT NOT NULL,
    embedding   VECTOR(512),
    updated_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_image_emb_book FOREIGN KEY (book_id)
        REFERENCES book (book_id) ON DELETE CASCADE,
    VECTOR INDEX vidx_book_image (embedding)
        WITH (distance=cosine, type=hnsw, lib=vsag)
) COMMENT='图书封面图像向量（CLIP，HNSW 余弦索引）';
