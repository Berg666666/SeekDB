"""统计报表。

注意 A4 审查留下的教训：同一查询里既有「一对多」的借阅 JOIN，又要 SUM(book.total_copies)
时，总册数会被借阅明细的行数放大。这里一律先把借阅聚合到「每本书一行」的子查询，
再与图书关联，保证一个聚合只面对一个事实粒度。
"""

from .. import db
from ..config import settings
from . import log_service


def dashboard():
    return db.query_one(
        """
        SELECT (SELECT COUNT(*) FROM book WHERE status = 'ON_SHELF')  AS title_on_shelf,
               (SELECT COUNT(*) FROM book)                            AS title_total,
               (SELECT COALESCE(SUM(total_copies), 0) FROM book)      AS copy_total,
               (SELECT COALESCE(SUM(available_copies), 0) FROM book)  AS copy_available,
               (SELECT COUNT(*) FROM reader)                          AS reader_total,
               (SELECT COUNT(*) FROM borrow_record WHERE active_flag = 1) AS borrow_active,
               (SELECT COUNT(*) FROM borrow_record)                   AS borrow_total,
               (SELECT COUNT(*) FROM v_overdue)                       AS overdue_count,
               (SELECT COALESCE(SUM(amount), 0) FROM fine_record
                 WHERE status = 'UNPAID')                             AS unpaid_fine,
               (SELECT COUNT(*) FROM book_embedding)                  AS embedding_count
        """
    )


def top_books(limit=10, on_shelf_only=False):
    """热门图书聚合口径（借阅次数降序）。

    读者端首页传 on_shelf_only=True：下架图书不对读者展示，
    但排序与统计口径仍与后台共用同一实现，避免两处 SQL 分叉。
    """
    where = "WHERE b.status = 'ON_SHELF' " if on_shelf_only else ""
    return db.query_all(
        "SELECT b.book_id, b.title, c.name AS category, b.available_copies, "
        "       COUNT(r.borrow_id) AS borrow_count "
        "FROM book b "
        "JOIN category c ON c.category_id = b.category_id "
        "LEFT JOIN borrow_record r ON r.book_id = b.book_id "
        + where +
        "GROUP BY b.book_id, b.title, c.name, b.available_copies "
        "ORDER BY borrow_count DESC, b.book_id LIMIT %s",
        (limit,),
    )


def category_stats():
    return db.query_all(
        """
        SELECT c.name AS category,
               COUNT(b.book_id)                            AS title_count,
               COALESCE(SUM(b.total_copies), 0)            AS copy_count,
               COALESCE(SUM(b.available_copies), 0)        AS available_count,
               COALESCE(SUM(br.borrow_count), 0)           AS borrow_count
        FROM category c
        LEFT JOIN book b ON b.category_id = c.category_id
        LEFT JOIN (
            SELECT book_id, COUNT(*) AS borrow_count
            FROM borrow_record GROUP BY book_id
        ) br ON br.book_id = b.book_id
        GROUP BY c.category_id, c.name
        ORDER BY borrow_count DESC, c.category_id
        """
    )


def monthly_trend(months=6):
    # INTERVAL 的月份数不能用 %s 占位（会被当成常量表达式），
    # 这里先转成 int 再拼进 SQL——和白名单排序是同一套思路：只允许整数。
    months = max(1, min(int(months or 6), 60))
    return db.query_all(
        "SELECT DATE_FORMAT(borrow_date, '%Y-%m') AS ym, COUNT(*) AS borrow_count "
        "FROM borrow_record "
        f"WHERE borrow_date >= DATE_SUB(CURDATE(), INTERVAL {months} MONTH) "
        "GROUP BY ym ORDER BY ym"
    )


def overdue_list(limit=20):
    rows = db.query_all(
        "SELECT reader_no, reader_name, book_title, due_date, overdue_days, "
        "       estimated_fine FROM v_overdue "
        "ORDER BY overdue_days DESC LIMIT %s",
        (limit,),
    )
    # 视图里的 estimated_fine 是 0.20 元/天 的 SQL 基准值，而实际扣款跟随
    # FINE_PER_DAY 配置。这里按同一口径重算，避免「预计」和「实收」对不上
    # （视图本身保留不动，sql/04_queries.sql 的演示仍基于它）。
    for row in rows:
        row["estimated_fine"] = round(
            int(row["overdue_days"] or 0) * settings.fine_per_day, 2
        )
    return rows


def reader_stats(limit=10):
    return db.query_all(
        "SELECT reader_id, reader_no, reader_name, max_borrow, active_borrow, "
        "       total_borrow, overdue_borrow, unpaid_fine "
        "FROM v_reader_stat ORDER BY total_borrow DESC LIMIT %s",
        (limit,),
    )


def readers():
    return db.query_all(
        "SELECT reader_id, reader_no, reader_name, max_borrow, reader_status, "
        "       expire_date, active_borrow, total_borrow, overdue_borrow, unpaid_fine "
        "FROM v_reader_stat ORDER BY reader_no"
    )


def recent_logs(limit=30):
    return log_service.recent(limit)
