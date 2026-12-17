"""中文文本向量化工具（实验 0 / 综合应用共用）。

模型：BAAI/bge-small-zh-v1.5（512 维），通过 pyseekdb 的 MnnEmbeddingFunction
从 Hugging Face 下载 ONNX 并本地转换为 MNN 运行时，无需 PyTorch。

国内网络默认走 hf-mirror 镜像，可用 HF_ENDPOINT 覆盖。
BGE 系列要求查询侧加指令前缀，文档侧不加，这里已封装。
"""

import math
import os
import threading

DIM = 512
MODEL_NAME = "bge-small-zh-v1.5"
MODEL_ID = "Xenova/bge-small-zh-v1.5"
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

_embedder = None
_embedder_lock = threading.Lock()
# MNN 运行时不是线程安全的：FastAPI 的同步路由在线程池里并发执行，
# 多个请求同时首次加载模型或推理会相互踩踏，这里把初始化与推理都串行化。
_infer_lock = threading.Lock()


def get_embedder():
    global _embedder
    if _embedder is None:
        with _embedder_lock:
            if _embedder is None:
                from pyseekdb.utils.embedding_functions.mnn_embedding_function import MnnEmbeddingFunction

                _embedder = MnnEmbeddingFunction(
                    model_name=MODEL_NAME,
                    hf_model_id=MODEL_ID,
                    dimension=DIM,
                )
    return _embedder


def _encode(texts):
    embedder = get_embedder()
    with _infer_lock:
        return embedder(list(texts))


def normalize(vec):
    """L2 归一化：归一化后 Inner_product 等于余弦相似度，L2 距离也与余弦单调对应。"""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0:
        return list(vec)
    return [x / norm for x in vec]


def embed_documents(texts):
    return [normalize(list(map(float, v))) for v in _encode(texts)]


def embed_query(text):
    return normalize(list(map(float, _encode([QUERY_PREFIX + text])[0])))


def to_sql_vector(vec):
    """转成 seekdb 的向量字面量 '[0.1,0.2,...]'。"""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
