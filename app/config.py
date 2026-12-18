"""应用配置。

所有配置项都可用环境变量覆盖（便于现场验收时切换数据库地址），
默认值直接指向阶段三已经初始化好的 seekdb 实例。
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent

# 数据库侧基准值（sql/01_schema.sql 的 ck_br_renew、sql/05_views.sql 的 v_overdue 写死）。
# 应用配置若与之不一致，这里只告警并按数据库能接受的范围收敛，见 main.py 的启动自检。
SCHEMA_MAX_RENEW = 2
SCHEMA_FINE_PER_DAY = 0.20


def _load_dotenv(path):
    """极简 .env 读取（KEY=VALUE），不为一个功能引入额外依赖。

    已存在的环境变量优先，因此命令行临时覆盖总是生效。
    """
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(PROJECT_ROOT / ".env")


def _env_int(name, default):
    try:
        return int(os.getenv(name, ""))
    except ValueError:
        return default


def _env_float(name, default):
    try:
        return float(os.getenv(name, ""))
    except ValueError:
        return default


class Settings:
    app_name = "智能图书馆管理系统"
    app_version = "1.0.0"

    # --- 数据库 -------------------------------------------------------------
    db_host = os.getenv("SEEKDB_HOST", "127.0.0.1")
    db_port = _env_int("SEEKDB_PORT", 2881)
    # 默认使用最小权限应用账号（由 scripts/init_app_user.py 创建），不再默认 root
    db_user = os.getenv("SEEKDB_USER", "libapp")
    db_password = os.getenv("SEEKDB_PASSWORD", "libapp_dev_password")
    db_name = os.getenv("SEEKDB_DB", "library")
    db_pool_size = _env_int("SEEKDB_POOL_SIZE", 8)
    db_connect_timeout = _env_int("SEEKDB_CONNECT_TIMEOUT", 5)

    # --- 会话 ---------------------------------------------------------------
    session_secret = os.getenv("SESSION_SECRET", "dev-only-please-change-me")
    session_max_age = _env_int("SESSION_MAX_AGE", 8 * 3600)
    # 走 HTTPS 时置 1：Cookie 加 Secure，避免会话凭证走明文链路
    session_https_only = os.getenv("SESSION_HTTPS_ONLY", "0") == "1"
    # 是否把异常原文显示在页面上。默认关闭，细节只进服务端日志。
    debug_errors = os.getenv("DEBUG_ERRORS", "0") == "1"
    # OpenAPI 文档默认关闭，避免未登录访客探测全部路由结构
    api_docs_enabled = os.getenv("API_DOCS_ENABLED", "0") == "1"

    # --- 借阅规则（与 sql/01_schema.sql、docs/阶段三-数据库实现.md 一致） ----
    borrow_days = _env_int("BORROW_DAYS", 30)
    max_renew = _env_int("MAX_RENEW", 2)
    fine_per_day = _env_float("FINE_PER_DAY", 0.20)
    lost_multiplier = _env_float("LOST_MULTIPLIER", 2.0)
    damaged_ratio = _env_float("DAMAGED_RATIO", 0.5)
    fallback_price = _env_float("FALLBACK_PRICE", 45.0)
    block_borrow_on_unpaid = os.getenv("BLOCK_BORROW_ON_UNPAID", "1") == "1"
    block_borrow_on_overdue = os.getenv("BLOCK_BORROW_ON_OVERDUE", "1") == "1"

    # --- 语义检索 -----------------------------------------------------------
    semantic_threshold = _env_float("SEMANTIC_THRESHOLD", 0.55)
    semantic_top_k = _env_int("SEMANTIC_TOP_K", 10)

    # --- 封面图片检索 -------------------------------------------------------
    image_model_name = os.getenv("IMAGE_MODEL_NAME", "openai/clip-vit-base-patch32")
    image_similarity_threshold = _env_float("IMAGE_SIMILARITY_THRESHOLD", 0.20)
    image_upload_max_bytes = _env_int("IMAGE_UPLOAD_MAX_BYTES", 10 * 1024 * 1024)
    image_max_pixels = _env_int("IMAGE_MAX_PIXELS", 20_000_000)

    # --- 分页与静态资源 -----------------------------------------------------
    page_size = _env_int("PAGE_SIZE", 12)
    covers_dir = PROJECT_ROOT / "assets" / "book_library" / "covers"


settings = Settings()
