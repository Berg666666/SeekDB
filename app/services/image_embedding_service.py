"""CLIP image embeddings for visual cover search."""

import hashlib
import io
import math
import os
import threading
from pathlib import Path

from ..config import settings
from ..errors import BusinessError

MODEL_NAME = settings.image_model_name
DIM = 512
ALLOWED_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})
_model = None
_processor = None
_model_lock = threading.Lock()

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")


def _pil():
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise BusinessError(
            "图片检索依赖 Pillow 未安装，请执行 pip install -r requirements.txt",
            status=503,
        ) from exc
    return Image, ImageOps, UnidentifiedImageError


def decode_image(data):
    """Validate an image and normalize it to RGB without writing it to disk."""
    if not data:
        raise BusinessError("请选择一张图片")
    if len(data) > settings.image_upload_max_bytes:
        raise BusinessError(
            f"图片不能超过 {settings.image_upload_max_bytes // (1024 * 1024)} MB"
        )
    Image, ImageOps, UnidentifiedImageError = _pil()
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.format not in ALLOWED_FORMATS:
                raise BusinessError("仅支持 JPEG、PNG 或 WebP 图片")
            width, height = source.size
            if width < 1 or height < 1 or width * height > settings.image_max_pixels:
                raise BusinessError(
                    f"图片尺寸无效或超过 {settings.image_max_pixels // 1_000_000} 百万像素"
                )
            source.load()
            image = ImageOps.exif_transpose(source)
            if "A" in image.getbands() or "transparency" in image.info:
                rgba = image.convert("RGBA")
                background = Image.new("RGBA", rgba.size, "white")
                background.alpha_composite(rgba)
                return background.convert("RGB")
            return image.convert("RGB")
    except BusinessError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise BusinessError("图片无法读取，请确认文件完整且格式受支持") from exc


def cover_path(cover_path_value):
    """Resolve only a filename from the database's relative cover path."""
    if not cover_path_value:
        return None
    root = settings.covers_dir.resolve()
    path = (root / Path(cover_path_value).name).resolve()
    if path.parent != root:
        return None
    return path


def _get_model():
    global _model, _processor
    if _model is None:
        with _model_lock:
            if _model is None:
                try:
                    import torch
                    from transformers import CLIPModel, CLIPProcessor
                except ImportError as exc:
                    raise BusinessError(
                        "图片搜索依赖未安装，请按 requirements.txt 安装 torch、"
                        "transformers 和 Pillow",
                        status=503,
                    ) from exc
                _processor = CLIPProcessor.from_pretrained(MODEL_NAME)
                _model = CLIPModel.from_pretrained(MODEL_NAME)
                _model.to(torch.device("cpu"))
                _model.eval()
    return _model, _processor


def embed_images(images):
    """Encode RGB PIL images with the same CLIP image tower and preprocessing."""
    model, processor = _get_model()
    import torch

    inputs = processor(images=images, return_tensors="pt")
    with torch.inference_mode():
        features = model.get_image_features(**inputs)
    if not isinstance(features, torch.Tensor) or features.ndim != 2:
        raise RuntimeError("CLIP 图像编码器返回了不受支持的特征格式")
    vectors = []
    for row in features.cpu().tolist():
        if len(row) != DIM:
            raise RuntimeError(
                f"图像模型输出维度为 {len(row)}，但图像向量表要求 {DIM} 维"
            )
        norm = math.sqrt(sum(float(value) ** 2 for value in row))
        if not norm:
            raise RuntimeError("图像模型返回了零向量")
        vectors.append([float(value) / norm for value in row])
    return vectors


def to_sql_vector(vector):
    return "[" + ",".join(f"{value:.6f}" for value in vector) + "]"


def source_hash(data):
    return hashlib.sha256(MODEL_NAME.encode("utf-8") + b"\0" + data).hexdigest()


def embed_query_image(data):
    return to_sql_vector(embed_images([decode_image(data)])[0])
