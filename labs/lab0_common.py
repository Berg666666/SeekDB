"""实验 0 公共工具：统一连接参数与输出格式。

所有实验脚本都从环境变量读取连接信息，默认连接本机 WSL 中的 seekdb：
    SEEKDB_HOST=127.0.0.1  SEEKDB_PORT=2881  SEEKDB_USER=root  SEEKDB_PASSWORD=
"""

import os
import subprocess
import sys
from pathlib import Path

import pymysql


def _load_dotenv():
    """读取项目根目录 .env；已存在的环境变量优先（与 app.config 一致）。"""
    path = Path(__file__).resolve().parents[1] / ".env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

# 实验与建库脚本需要 DDL 权限，优先使用 .env 中的管理员账号；
# 应用运行账号（SEEKDB_USER=libapp）只有 DML 权限，不能用于建库/建表。
if os.getenv("SEEKDB_ADMIN_USER"):
    _user = os.getenv("SEEKDB_ADMIN_USER")
    _password = os.getenv("SEEKDB_ADMIN_PASSWORD", "")
else:
    _user = os.getenv("SEEKDB_USER", "root")
    _password = os.getenv("SEEKDB_PASSWORD", "")

DB_CONF = dict(
    host=os.getenv("SEEKDB_HOST", "127.0.0.1"),
    port=int(os.getenv("SEEKDB_PORT", "2881")),
    user=_user,
    password=_password,
    charset="utf8mb4",
)


def connect(database=None, autocommit=False):
    conf = dict(DB_CONF, autocommit=autocommit)
    if database:
        conf["database"] = database
    return pymysql.connect(**conf)


def section(title):
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def show(cur, sql, params=None, limit=10):
    """执行查询并打印结果表格。"""
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description] if cur.description else []
    rows = cur.fetchall()
    print(f"\nSQL> {' '.join(sql.split())}")
    if not cols:
        print(f"    affected rows = {cur.rowcount}")
        return rows
    print("    " + " | ".join(cols))
    print("    " + "-+-".join("-" * max(len(c), 6) for c in cols))
    for r in rows[:limit]:
        cells = []
        for v in r:
            if isinstance(v, float):
                cells.append(f"{v:.4f}")
            elif v is None:
                cells.append("NULL")
            else:
                cells.append(str(v))
        print("    " + " | ".join(cells))
    if len(rows) > limit:
        print(f"    ... ({len(rows)} rows total)")
    return rows


def setup_console():
    """Windows 控制台默认是 GBK(936)，中文会乱码。统一切到 UTF-8。"""
    if os.name == "nt":
        try:
            subprocess.run(["chcp", "65001"], shell=True, capture_output=True)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


setup_console()


def main_guard(fn):
    """统一的异常出口：打印友好的错误信息而不是完整堆栈。"""
    setup_console()
    try:
        fn()
    except pymysql.err.OperationalError as e:
        code = e.args[0] if e.args else "?"
        msg = e.args[1] if len(e.args) > 1 else e
        print(f"\n[连接失败] {code}: {msg}")
        print("请先启动数据库：powershell -ExecutionPolicy Bypass -File scripts/start_db.ps1")
        sys.exit(1)
    except pymysql.err.MySQLError as e:
        msg = e.args[1] if len(e.args) > 1 else e
        print(f"\n[SQL 错误] {e.args[0]}: {msg}")
        sys.exit(1)
