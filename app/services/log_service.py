"""审计日志。

关键写操作必须与业务处于同一事务：业务回滚则日志一并回滚，
保证「有操作必有记录、无操作必无记录」。
"""

from .. import db

DETAIL_MAX = 1000


def write(cur, user_id, action, target_type=None, target_id=None, detail=None, ip=None):
    """在调用方的事务里写一条日志（cur 必须来自 db.transaction()）。"""
    if detail is not None:
        detail = detail[:DETAIL_MAX]
    cur.execute(
        "INSERT INTO operation_log (user_id, action, target_type, target_id, detail, ip) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (
            user_id,
            action,
            target_type,
            None if target_id is None else str(target_id)[:40],
            detail,
            ip,
        ),
    )


def record(user_id, action, target_type=None, target_id=None, detail=None, ip=None):
    """独立记录（登录失败等没有业务事务的场景），失败不能影响主流程。"""
    try:
        with db.transaction() as cur:
            write(cur, user_id, action, target_type, target_id, detail, ip)
    except Exception:
        pass


def recent(limit=20):
    return db.query_all(
        "SELECT l.log_id, l.action, l.target_type, l.target_id, l.detail, l.created_at, "
        "       u.username, u.real_name "
        "FROM operation_log l "
        "LEFT JOIN sys_user u ON u.user_id = l.user_id "
        "ORDER BY l.log_id DESC LIMIT %s",
        (limit,),
    )
