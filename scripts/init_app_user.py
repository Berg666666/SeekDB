"""创建/更新应用最小权限数据库账号（仅 SELECT/INSERT/UPDATE/DELETE）。

用法：
    .venv\\Scripts\\python.exe scripts\\init_app_user.py

管理员连接参数取 SEEKDB_ADMIN_USER / SEEKDB_ADMIN_PASSWORD（默认 root 空密码）；
应用账号取 APP_DB_USER / APP_DB_PASSWORD（默认 libapp / libapp_dev_password）。
"""

import os
import re
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pymysql  # noqa: E402

from app.config import _load_dotenv  # noqa: E402

DEFAULT_APP_USER = "libapp"
DEFAULT_APP_PASSWORD = "libapp_dev_password"
_IDENT_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")


def _lit(value):
    return "'" + pymysql.converters.escape_string(str(value)) + "'"


def ensure_app_user(conn=None, verbose=True):
    _load_dotenv(Path(ROOT) / ".env")
    host = os.getenv("SEEKDB_HOST", "127.0.0.1")
    port = int(os.getenv("SEEKDB_PORT", "2881"))
    admin_user = os.getenv("SEEKDB_ADMIN_USER", "root")
    admin_password = os.getenv("SEEKDB_ADMIN_PASSWORD", "")
    app_user = os.getenv("APP_DB_USER", DEFAULT_APP_USER)
    app_password = os.getenv("APP_DB_PASSWORD", DEFAULT_APP_PASSWORD)
    db_name = os.getenv("SEEKDB_DB", "library")

    if not _IDENT_RE.match(app_user):
        raise ValueError("APP_DB_USER 只能包含字母、数字、下划线（1~32 位）")
    if not _IDENT_RE.match(db_name):
        raise ValueError("SEEKDB_DB 只能是合法数据库名")
    if not app_password:
        raise ValueError("APP_DB_PASSWORD 不能为空")

    own = conn is None
    if own:
        conn = pymysql.connect(
            host=host, port=port, user=admin_user, password=admin_password,
            charset="utf8mb4", autocommit=True,
            connect_timeout=int(os.getenv("SEEKDB_CONNECT_TIMEOUT", "5")),
        )
    try:
        cur = conn.cursor()
        user_lit = _lit(app_user)
        pwd_lit = _lit(app_password)
        cur.execute(
            f"CREATE USER IF NOT EXISTS {user_lit}@'%' IDENTIFIED BY {pwd_lit}"
        )
        try:
            cur.execute(f"ALTER USER {user_lit}@'%' IDENTIFIED BY {pwd_lit}")
        except pymysql.err.MySQLError:
            cur.execute(
                f"SET PASSWORD FOR {user_lit}@'%' = PASSWORD({pwd_lit})"
            )
        cur.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{db_name}`.* "
            f"TO {user_lit}@'%'"
        )
        cur.execute("FLUSH PRIVILEGES")
        cur.close()
        if verbose:
            print(f"应用账号已就绪：{app_user}（仅 SELECT/INSERT/UPDATE/DELETE on {db_name}.*）")
            if app_password == DEFAULT_APP_PASSWORD:
                print("提示：当前使用默认开发口令，正式部署请设置 APP_DB_PASSWORD 并同步 SEEKDB_PASSWORD")
    finally:
        if own:
            conn.close()


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ensure_app_user()


if __name__ == "__main__":
    main()
