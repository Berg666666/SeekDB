"""借阅、归还、续借、遗失、罚款 —— 全部事务逻辑集中在此。

统一约定：
- 每个操作一个短事务，事务内先 `SELECT ... FOR UPDATE` 锁住要改的行；
- 校验失败直接抛 BusinessError，事务自动回滚，调用方只负责展示提示；
- 审计日志与业务同事务写入，业务回滚则日志一并回滚；
- 加锁顺序固定为「book → reader → borrow_record」，避免并发时形成死锁环。

库存不变量（贯穿全部操作）：`available_copies = total_copies - 在借记录数`
  借出：在借 +1，available -1
  归还：在借 -1，available +1
  遗失：在借 -1，total -1，**available 不变**
        —— 因为这一册在借出时就已从"可借"里扣掉了，注销只减少馆藏总数
"""

from datetime import timedelta

from .. import db
from ..config import settings
from ..errors import BusinessError
from . import log_service

REASON_LABEL = {"OVERDUE": "逾期", "LOST": "遗失", "DAMAGED": "损坏"}
STATUS_LABEL = {"BORROWED": "在借", "RETURNED": "已归还", "LOST": "遗失"}


def _today(cur):
    """以数据库时间为准：应用与数据库分处 Windows/WSL，避免两边时钟不一致。"""
    cur.execute("SELECT CURDATE() AS today")
    return cur.fetchone()["today"]


def _price_of(cur, book_id):
    cur.execute("SELECT price FROM book WHERE book_id = %s", (book_id,))
    row = cur.fetchone()
    price = row["price"] if row else None
    return float(price) if price is not None else settings.fallback_price


# ---------------------------------------------------------------------------
# 借书
# ---------------------------------------------------------------------------
def borrow_book(reader_id, book_id, operator_id, ip=None):
    with db.transaction() as cur:
        cur.execute(
            "SELECT book_id, title, total_copies, available_copies, status "
            "FROM book WHERE book_id = %s FOR UPDATE",
            (book_id,),
        )
        book = cur.fetchone()
        if not book:
            raise BusinessError("图书不存在", status=404)
        if book["status"] != "ON_SHELF":
            raise BusinessError(f"《{book['title']}》已下架，暂不可借阅")
        if book["available_copies"] <= 0:
            raise BusinessError(f"《{book['title']}》的可借复本已全部借出，请稍后再试")

        cur.execute(
            "SELECT reader_id, reader_no, status, max_borrow, expire_date "
            "FROM reader WHERE reader_id = %s FOR UPDATE",
            (reader_id,),
        )
        reader = cur.fetchone()
        if not reader:
            raise BusinessError("读者档案不存在", status=404)
        if reader["status"] != "NORMAL":
            raise BusinessError("读者证已被冻结，请到馆办理解冻后再借阅", status=403)

        today = _today(cur)
        if reader["expire_date"] < today:
            raise BusinessError(
                f"读者证已于 {reader['expire_date']} 过期，请先办理续期", status=403
            )

        cur.execute(
            "SELECT borrow_id FROM borrow_record "
            "WHERE reader_id = %s AND book_id = %s AND active_flag = 1",
            (reader_id, book_id),
        )
        if cur.fetchone():
            raise BusinessError(f"您已借出《{book['title']}》，同一本书不能重复借阅")

        cur.execute(
            "SELECT COUNT(*) AS n FROM borrow_record "
            "WHERE reader_id = %s AND active_flag = 1",
            (reader_id,),
        )
        active = cur.fetchone()["n"]
        if active >= reader["max_borrow"]:
            raise BusinessError(
                f"已达借阅上限（{active}/{reader['max_borrow']} 册），请先归还再借"
            )

        if settings.block_borrow_on_unpaid:
            cur.execute(
                "SELECT COALESCE(SUM(f.amount), 0) AS amt "
                "FROM fine_record f JOIN borrow_record br ON br.borrow_id = f.borrow_id "
                "WHERE br.reader_id = %s AND f.status = 'UNPAID'",
                (reader_id,),
            )
            unpaid = cur.fetchone()["amt"]
            if unpaid and float(unpaid) > 0:
                raise BusinessError(
                    f"尚有未缴罚款 {float(unpaid):.2f} 元，请先到馆缴纳后再借阅"
                )

        due_date = today + timedelta(days=settings.borrow_days)
        cur.execute(
            "INSERT INTO borrow_record "
            "(reader_id, book_id, borrow_date, due_date, status, operator_id, active_flag) "
            "VALUES (%s, %s, %s, %s, 'BORROWED', %s, 1)",
            (reader_id, book_id, today, due_date, operator_id),
        )
        borrow_id = cur.lastrowid
        cur.execute(
            "UPDATE book SET available_copies = available_copies - 1 WHERE book_id = %s",
            (book_id,),
        )
        log_service.write(
            cur, operator_id, "BORROW", "borrow_record", borrow_id,
            f"reader_id={reader_id} book_id={book_id} due={due_date}", ip,
        )

    return {"borrow_id": borrow_id, "title": book["title"], "due_date": due_date}


# ---------------------------------------------------------------------------
# 还书
# ---------------------------------------------------------------------------
def return_book(borrow_id, operator_id, ip=None):
    with db.transaction() as cur:
        cur.execute(
            "SELECT borrow_id, book_id, reader_id, due_date, status, active_flag "
            "FROM borrow_record WHERE borrow_id = %s FOR UPDATE",
            (borrow_id,),
        )
        rec = cur.fetchone()
        if not rec:
            raise BusinessError("借阅记录不存在", status=404)
        if rec["status"] != "BORROWED" or rec["active_flag"] != 1:
            raise BusinessError(
                f"该借阅当前状态为「{STATUS_LABEL.get(rec['status'], rec['status'])}」，"
                "不能重复归还"
            )

        cur.execute("SELECT title FROM book WHERE book_id = %s", (rec["book_id"],))
        title = cur.fetchone()["title"]

        today = _today(cur)
        overdue_days = max(0, (today - rec["due_date"]).days)
        fine_amount = round(overdue_days * settings.fine_per_day, 2)

        if fine_amount > 0:
            cur.execute(
                "INSERT INTO fine_record (borrow_id, amount, reason, status) "
                "VALUES (%s, %s, 'OVERDUE', 'UNPAID')",
                (borrow_id, fine_amount),
            )

        cur.execute(
            "UPDATE borrow_record SET status = 'RETURNED', return_date = %s, "
            "active_flag = NULL WHERE borrow_id = %s",
            (today, borrow_id),
        )
        cur.execute(
            "UPDATE book SET available_copies = available_copies + 1 WHERE book_id = %s",
            (rec["book_id"],),
        )
        log_service.write(
            cur, operator_id, "RETURN", "borrow_record", borrow_id,
            f"reader_id={rec['reader_id']} book_id={rec['book_id']} "
            f"overdue_days={overdue_days} fine={fine_amount}", ip,
        )

    return {
        "borrow_id": borrow_id,
        "title": title,
        "overdue_days": overdue_days,
        "fine_amount": fine_amount,
    }


# ---------------------------------------------------------------------------
# 续借
# ---------------------------------------------------------------------------
def renew_book(borrow_id, operator_id, ip=None):
    with db.transaction() as cur:
        cur.execute(
            "SELECT borrow_id, book_id, reader_id, due_date, renew_count, "
            "       status, active_flag "
            "FROM borrow_record WHERE borrow_id = %s FOR UPDATE",
            (borrow_id,),
        )
        rec = cur.fetchone()
        if not rec:
            raise BusinessError("借阅记录不存在", status=404)
        if rec["status"] != "BORROWED" or rec["active_flag"] != 1:
            raise BusinessError("只有「在借」状态的记录可以续借")
        if rec["renew_count"] >= settings.max_renew:
            raise BusinessError(f"每册最多续借 {settings.max_renew} 次，已达上限")

        today = _today(cur)
        if rec["due_date"] < today:
            raise BusinessError(
                f"该书已逾期 {(today - rec['due_date']).days} 天，逾期图书不能续借，请先归还"
            )

        new_due = rec["due_date"] + timedelta(days=settings.borrow_days)
        cur.execute(
            "UPDATE borrow_record SET renew_count = renew_count + 1, due_date = %s "
            "WHERE borrow_id = %s",
            (new_due, borrow_id),
        )
        cur.execute("SELECT title FROM book WHERE book_id = %s", (rec["book_id"],))
        title = cur.fetchone()["title"]
        log_service.write(
            cur, operator_id, "RENEW", "borrow_record", borrow_id,
            f"reader_id={rec['reader_id']} new_due={new_due} "
            f"renew={rec['renew_count'] + 1}", ip,
        )

    return {
        "borrow_id": borrow_id,
        "title": title,
        "due_date": new_due,
        "renew_count": rec["renew_count"] + 1,
    }


# ---------------------------------------------------------------------------
# 遗失
# ---------------------------------------------------------------------------
def mark_lost(borrow_id, operator_id, ip=None):
    with db.transaction() as cur:
        cur.execute(
            "SELECT borrow_id, book_id, reader_id, status, active_flag "
            "FROM borrow_record WHERE borrow_id = %s FOR UPDATE",
            (borrow_id,),
        )
        rec = cur.fetchone()
        if not rec:
            raise BusinessError("借阅记录不存在", status=404)
        if rec["status"] != "BORROWED" or rec["active_flag"] != 1:
            raise BusinessError("只有「在借」状态的记录可以登记遗失")

        cur.execute(
            "SELECT title, price, total_copies FROM book WHERE book_id = %s FOR UPDATE",
            (rec["book_id"],),
        )
        book = cur.fetchone()
        if book["total_copies"] <= 1:
            raise BusinessError(
                f"《{book['title']}》馆藏仅剩 1 册，遗失注销后将无库存；"
                "请改用「下架」处理该图书"
            )

        amount = round(_price_of(cur, rec["book_id"]) * settings.lost_multiplier, 2)
        cur.execute(
            "INSERT INTO fine_record (borrow_id, amount, reason, status) "
            "VALUES (%s, %s, 'LOST', 'UNPAID')",
            (borrow_id, amount),
        )
        cur.execute(
            "UPDATE borrow_record SET status = 'LOST', return_date = NULL, "
            "active_flag = NULL WHERE borrow_id = %s",
            (borrow_id,),
        )
        # 借出时 available 已扣过，注销只减少馆藏总数，从而保持
        # available = total - 在借 这一不变量
        cur.execute(
            "UPDATE book SET total_copies = total_copies - 1 WHERE book_id = %s",
            (rec["book_id"],),
        )
        log_service.write(
            cur, operator_id, "MARK_LOST", "borrow_record", borrow_id,
            f"reader_id={rec['reader_id']} book_id={rec['book_id']} fine={amount}", ip,
        )

    return {"borrow_id": borrow_id, "title": book["title"], "fine_amount": amount}


# ---------------------------------------------------------------------------
# 罚款
# ---------------------------------------------------------------------------
def pay_fine(fine_id, operator_id, ip=None):
    with db.transaction() as cur:
        cur.execute(
            "SELECT fine_id, borrow_id, amount, status FROM fine_record "
            "WHERE fine_id = %s FOR UPDATE",
            (fine_id,),
        )
        fine = cur.fetchone()
        if not fine:
            raise BusinessError("罚款记录不存在", status=404)
        if fine["status"] == "PAID":
            raise BusinessError("该笔罚款已缴纳，无需重复操作")
        cur.execute(
            "UPDATE fine_record SET status = 'PAID', paid_at = NOW() WHERE fine_id = %s",
            (fine_id,),
        )
        log_service.write(
            cur, operator_id, "PAY_FINE", "fine_record", fine_id,
            f"amount={fine['amount']} borrow_id={fine['borrow_id']}", ip,
        )
    return {"fine_id": fine_id, "amount": fine["amount"]}


def pay_fines_of_borrow(borrow_id, operator_id, ip=None):
    """后台按「一次借阅」结清罚款。

    一次借阅可能同时有逾期与损坏两笔罚款，逐笔点太慢，
    因此提供按借阅结清；单笔接口 pay_fine 仍保留。
    """
    with db.transaction() as cur:
        cur.execute(
            "SELECT borrow_id FROM borrow_record WHERE borrow_id = %s FOR UPDATE",
            (borrow_id,),
        )
        if not cur.fetchone():
            raise BusinessError("借阅记录不存在", status=404)

        cur.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(amount), 0) AS amt "
            "FROM fine_record WHERE borrow_id = %s AND status = 'UNPAID'",
            (borrow_id,),
        )
        row = cur.fetchone()
        if row["n"] == 0:
            raise BusinessError("该借阅没有未缴罚款")

        cur.execute(
            "UPDATE fine_record SET status = 'PAID', paid_at = NOW() "
            "WHERE borrow_id = %s AND status = 'UNPAID'",
            (borrow_id,),
        )
        log_service.write(
            cur, operator_id, "PAY_FINE", "borrow_record", borrow_id,
            f"fines={row['n']} amount={row['amt']}", ip,
        )
    return {"borrow_id": borrow_id, "count": row["n"], "amount": row["amt"]}


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def reader_profile(reader_id):
    return db.query_one(
        "SELECT r.reader_id, r.reader_no, r.max_borrow, r.status, r.register_date, "
        "       r.expire_date, u.real_name, u.username, u.phone, "
        "       (SELECT COUNT(*) FROM borrow_record b "
        "         WHERE b.reader_id = r.reader_id AND b.active_flag = 1) AS active_borrow, "
        "       (SELECT COALESCE(SUM(f.amount), 0) FROM fine_record f "
        "         JOIN borrow_record b2 ON b2.borrow_id = f.borrow_id "
        "        WHERE b2.reader_id = r.reader_id AND f.status = 'UNPAID') AS unpaid_fine "
        "FROM reader r JOIN sys_user u ON u.user_id = r.user_id "
        "WHERE r.reader_id = %s",
        (reader_id,),
    )


def my_borrows(reader_id, include_finished=True):
    sql = (
        "SELECT borrow_id, reader_id, book_id, book_title, category, "
        "       borrow_date, due_date, return_date, "
        "       renew_count, status, active_flag, overdue_days, "
        "       fine_count, fine_amount, fine_status "
        "FROM v_borrow_summary WHERE reader_id = %s"
    )
    if not include_finished:
        sql += " AND active_flag = 1"
    sql += " ORDER BY active_flag DESC, due_date, borrow_id DESC"
    return db.query_all(sql, (reader_id,))


def my_fines(reader_id):
    return db.query_all(
        "SELECT f.fine_id, f.amount, f.reason, f.status, f.created_at, f.paid_at, "
        "       b.title AS book_title, br.borrow_id "
        "FROM fine_record f "
        "JOIN borrow_record br ON br.borrow_id = f.borrow_id "
        "JOIN book b ON b.book_id = br.book_id "
        "WHERE br.reader_id = %s ORDER BY f.status, f.fine_id DESC",
        (reader_id,),
    )


def all_borrows(keyword=None, status=None, limit=100):
    """管理员用的全量借阅列表。"""
    where = []
    params = {}
    if keyword:
        where.append("(book_title LIKE %(kw)s OR reader_no LIKE %(kw)s "
                     "OR reader_name LIKE %(kw)s)")
        params["kw"] = f"%{keyword}%"
    if status == "ACTIVE":
        where.append("active_flag = 1")
    elif status == "OVERDUE":
        where.append("active_flag = 1 AND overdue_days > 0")
    elif status in STATUS_LABEL:
        where.append("status = %(st)s")
        params["st"] = status

    sql = ("SELECT borrow_id, reader_id, book_id, reader_no, reader_name, book_title, "
           "       category, borrow_date, due_date, return_date, renew_count, status, "
           "       active_flag, overdue_days, fine_amount, fine_status "
           "FROM v_borrow_summary")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY active_flag DESC, due_date, borrow_id DESC LIMIT %(limit)s"
    params["limit"] = limit
    return db.query_all(sql, params)
