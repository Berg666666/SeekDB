"""数据库访问层：连接池 + 事务上下文 + 只读查询辅助。

三条约定：
1. 所有 SQL 一律参数化（pymysql 用 %s 占位），禁止字符串拼接；
2. 写操作必须走 transaction()，异常自动回滚，绝不依赖调用方记得 commit；
3. 连接归还前统一 rollback，避免上一位使用者的未提交事务污染下一位。
"""

import functools
import queue
import threading
import time
from contextlib import contextmanager

import pymysql
from pymysql.cursors import DictCursor

from .config import settings


def _conf():
    return dict(
        host=settings.db_host,
        port=settings.db_port,
        user=settings.db_user,
        password=settings.db_password,
        database=settings.db_name,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=False,
        connect_timeout=settings.db_connect_timeout,
        read_timeout=60,
        write_timeout=60,
    )


class _Pool:
    """极简连接池。seekdb 建连有握手开销，页面一次请求常含 3~5 条查询，复用连接更稳。"""

    def __init__(self, size, conf):
        self._size = max(1, size)
        self._conf = conf
        self._idle = queue.LifoQueue()
        self._count = 0          # 当前已创建的连接数
        self._lock = threading.Lock()

    def _open(self):
        return pymysql.connect(**self._conf)

    def acquire(self):
        while True:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                with self._lock:
                    if self._count < self._size:
                        self._count += 1
                        try:
                            return self._open()
                        except Exception:
                            # 建连失败必须归还名额，否则反复失败会把连接池计数占满
                            self._count -= 1
                            raise
                try:
                    conn = self._idle.get(timeout=10)
                except queue.Empty:
                    # 等待超时说明池内连接都在忙或卡死，按数据库不可用处理（503）
                    raise pymysql.err.OperationalError(
                        2003, "连接池等待超时，数据库可能不可用或负载过高"
                    ) from None
            try:
                conn.ping(reconnect=True)
                return conn
            except Exception:
                self._discard(conn)

    def _discard(self, conn):
        with self._lock:
            self._count -= 1
        try:
            conn.close()
        except Exception:
            pass

    def release(self, conn):
        try:
            conn.rollback()
        except Exception:
            self._discard(conn)
            return
        self._idle.put(conn)

    def close_all(self):
        while True:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                break
            with self._lock:
                self._count -= 1
            try:
                conn.close()
            except Exception:
                pass


_pool = None
_pool_lock = threading.Lock()

# 并发写冲突：1213 死锁、1205 锁等待超时。
# 这两类错误的共同点是**事务已被数据库整体回滚**，所以重试整个操作是安全的。
RETRYABLE_CODES = (1213, 1205)


def retry_on_conflict(func=None, *, attempts=2):
    """数据库并发冲突时重试整个业务操作。

    只包住「一个短事务」级别的函数（借书 / 还书 / 续借 / 登记遗失 / 缴罚款）：
    这些函数每次调用都自己开事务，第一次失败时事务已回滚，重试不会留下半截数据。
    重试仍失败则把异常抛给上层，由 main.py 翻译成友好提示。
    """

    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            for attempt in range(attempts):
                try:
                    return fn(*args, **kwargs)
                except pymysql.err.OperationalError as exc:
                    code = exc.args[0] if exc.args else None
                    if attempt + 1 >= attempts or code not in RETRYABLE_CODES:
                        raise
                    time.sleep(0.05 * (attempt + 1))

        return wrapper

    return decorate(func) if func is not None else decorate


def _get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = _Pool(settings.db_pool_size, _conf())
    return _pool


def init_pool():
    """启动时预热一个连接，数据库不可达可以立刻发现。"""
    return ping()


def close_pool():
    global _pool
    if _pool is not None:
        _pool.close_all()
        _pool = None


def ping():
    try:
        query_one("SELECT 1 AS ok")
        return True
    except Exception:
        return False


@contextmanager
def transaction():
    """写操作统一入口：正常提交，异常回滚并向上抛。"""
    conn = _get_pool().acquire()
    cur = conn.cursor()
    try:
        yield cur
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        cur.close()
        _get_pool().release(conn)


@contextmanager
def cursor():
    """只读查询统一入口。"""
    conn = _get_pool().acquire()
    cur = conn.cursor()
    try:
        yield cur
    finally:
        cur.close()
        _get_pool().release(conn)


def query_all(sql, params=None):
    with cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def query_one(sql, params=None):
    with cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def query_value(sql, params=None, default=None):
    row = query_one(sql, params)
    if not row:
        return default
    value = next(iter(row.values()))
    return default if value is None else value


def execute(sql, params=None):
    """单条写语句（自带事务），返回影响行数。"""
    with transaction() as cur:
        cur.execute(sql, params)
        return cur.rowcount
