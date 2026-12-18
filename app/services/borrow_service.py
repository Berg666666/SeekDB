"""借阅、归还、续借、遗失、罚款 —— 全部事务逻辑集中在此。

统一约定：
- 每个操作一个短事务，事务内先 `SELECT ... FOR UPDATE` 锁住要改的行；
- 校验失败直接抛 BusinessError，事务自动回滚，调用方只负责展示提示；
- 审计日志与业务同事务写入，业务回滚则日志一并回滚；
- 加锁顺序固定且无环：借书是 `book → reader`（`borrow_record` 只做无锁快照读 + 新行插入，
  不需要加锁）；还书 / 登记遗失是 `borrow_record → book`；续借、结清罚款只锁 `borrow_record`。
  不存在"A 持 book 等 borrow_record、B 持 borrow_record 等 book"的环。

库存不变量（贯穿全部操作）：`available_copies = total_copies - 在借记录数`
  借出：在借 +1，available -1
  归还：在借 -1，available +1
  遗失：在借 -1，total -1，**available 不变**
        —— 因为这一册在借出时就已从"可借"里扣掉了，注销只减少馆藏总数
"""

from datetime import timedelta

from .. import db
from ..config import SCHEMA_MAX_RENEW, settings
from ..errors import BusinessError
from ..sorting import BORROW_SORTER, page_window
from . import log_service

REASON_LABEL = {"OVERDUE": "逾期", "LOST": "遗失", "DAMAGED": "损坏"}
STATUS_LABEL = {"BORROWED": "在借", "RETURNED": "已归还", "LOST": "遗失"}

# sql/01_schema.sql 的 ck_br_renew 把 renew_count 限制在 0~2，配置填更大也只会撞 CHECK。
# 这里统一收敛到数据库能接受的范围，启动日志会告警（见 main._check_config）。
MAX_RENEW = max(1, min(settings.max_renew, SCHEMA_MAX_RENEW))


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
@db.retry_on_conflict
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

        if settings.block_borrow_on_overdue:
            cur.execute(
                "SELECT COUNT(*) AS n, MIN(due_date) AS earliest FROM borrow_record "
                "WHERE reader_id = %s AND active_flag = 1 AND due_date < %s",
                (reader_id, today),
            )
            overdue = cur.fetchone()
            if overdue["n"]:
                raise BusinessError(
                    f"您有 {overdue['n']} 册图书已逾期未还"
                    f"（最早应还日期 {overdue['earliest']}），请先归还后再借阅"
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


def _load_borrow_for_update(cur, borrow_id, expect_reader_id=None):
    """加锁读取借阅记录，并按需校验归属。

    `expect_reader_id` 非 None 表示读者本人操作：必须确认这条借阅属于他。
    不加这一层，读者只要改 URL 里的 borrow_id 就能归还/续借别人的书（IDOR）。
    """
    cur.execute(
        "SELECT borrow_id, book_id, reader_id, borrow_date, due_date, return_date, "
        "       renew_count, status, active_flag "
        "FROM borrow_record WHERE borrow_id = %s FOR UPDATE",
        (borrow_id,),
    )
    rec = cur.fetchone()
    if not rec:
        raise BusinessError("借阅记录不存在", status=404)
    if expect_reader_id is not None and rec["reader_id"] != expect_reader_id:
        # 对外统一说「不存在」，避免被用于探测他人借阅
        raise BusinessError("借阅记录不存在", status=404)
    return rec


# ---------------------------------------------------------------------------
# 还书
# ---------------------------------------------------------------------------
@db.retry_on_conflict
def return_book(borrow_id, operator_id, ip=None, expect_reader_id=None):
    with db.transaction() as cur:
        rec = _load_borrow_for_update(cur, borrow_id, expect_reader_id)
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
@db.retry_on_conflict
def renew_book(borrow_id, operator_id, ip=None, expect_reader_id=None):
    with db.transaction() as cur:
        rec = _load_borrow_for_update(cur, borrow_id, expect_reader_id)
        if rec["status"] != "BORROWED" or rec["active_flag"] != 1:
            raise BusinessError("只有「在借」状态的记录可以续借")
        if rec["renew_count"] >= MAX_RENEW:
            raise BusinessError(f"每册最多续借 {MAX_RENEW} 次，已达上限")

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
@db.retry_on_conflict
def mark_lost(borrow_id, operator_id, ip=None):
    with db.transaction() as cur:
        rec = _load_borrow_for_update(cur, borrow_id)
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


@db.retry_on_conflict
def mark_damaged(borrow_id, operator_id, ip=None):
    """登记损坏：书留在馆藏继续流通，按书价比例收取赔偿。

    与「遗失」的区别是这一册并没有消失，所以 total_copies 不变、
    available_copies +1；库存不变量 available = total - 在借 依然成立。

    赔偿金额按 DAMAGED_RATIO（默认 50%）计算，且属于「需馆员核实」的
    罚款原因：读者不能自助缴纳（见 SELF_PAY_REASONS），只能柜台结算。
    """
    with db.transaction() as cur:
        rec = _load_borrow_for_update(cur, borrow_id)
        if rec["status"] != "BORROWED" or rec["active_flag"] != 1:
            raise BusinessError("只有「在借」状态的记录可以登记损坏")

        cur.execute(
            "SELECT title, price FROM book WHERE book_id = %s FOR UPDATE",
            (rec["book_id"],),
        )
        book = cur.fetchone()
        price = (
            float(book["price"]) if book["price"] is not None
            else settings.fallback_price
        )
        amount = round(price * settings.damaged_ratio, 2)
        today = _today(cur)

        if amount > 0:
            cur.execute(
                "INSERT INTO fine_record (borrow_id, amount, reason, status) "
                "VALUES (%s, %s, 'DAMAGED', 'UNPAID')",
                (borrow_id, amount),
            )
        cur.execute(
            "UPDATE borrow_record SET status = 'RETURNED', return_date = %s, "
            "active_flag = NULL WHERE borrow_id = %s",
            (today, borrow_id),
        )
        # 与还书一致：这一册回到可借库；total_copies 不动（书还在馆里）
        cur.execute(
            "UPDATE book SET available_copies = available_copies + 1 WHERE book_id = %s",
            (rec["book_id"],),
        )
        log_service.write(
            cur, operator_id, "MARK_DAMAGED", "borrow_record", borrow_id,
            f"reader_id={rec['reader_id']} book_id={rec['book_id']} fine={amount}", ip,
        )

    return {"borrow_id": borrow_id, "title": book["title"], "fine_amount": amount}


# ---------------------------------------------------------------------------
# 罚款
# ---------------------------------------------------------------------------
PAY_CHANNEL_LABEL = {"COUNTER": "柜台代缴", "ONLINE": "读者自助"}

# 允许读者自助缴纳的罚款原因。
# 遗失/损坏赔偿需要馆员核实实物（是否真的丢了、损坏程度），
# 不能让人在网页上自己定价结案，所以只能柜台处理。
SELF_PAY_REASONS = ("OVERDUE",)

REASON_TEXT = {"OVERDUE": "逾期", "LOST": "遗失", "DAMAGED": "损坏"}


def _load_fine_for_update(cur, fine_id, expect_reader_id=None):
    """加锁读取罚款，并按需校验归属。

    expect_reader_id 非 None 表示「读者自助操作」：必须确认这笔罚款
    属于该读者。否则任何人只要猜/改 URL 里的 fine_id 就能操作别人的记录（IDOR）。
    """
    cur.execute(
        "SELECT f.fine_id, f.borrow_id, f.amount, f.reason, f.status, "
        "       br.reader_id "
        "FROM fine_record f JOIN borrow_record br ON br.borrow_id = f.borrow_id "
        "WHERE f.fine_id = %s FOR UPDATE",
        (fine_id,),
    )
    fine = cur.fetchone()
    if not fine:
        # 不区分「不存在」与「不属于你」，避免被用来探测他人数据
        raise BusinessError("罚款记录不存在或不属于当前读者", status=404)
    if expect_reader_id is not None and fine["reader_id"] != expect_reader_id:
        raise BusinessError("罚款记录不存在或不属于当前读者", status=404)
    return fine


@db.retry_on_conflict
def pay_fine(fine_id, operator_id, ip=None, channel="COUNTER", expect_reader_id=None):
    """结算单笔罚款。

    channel           COUNTER 柜台代缴 / ONLINE 读者自助
    expect_reader_id  非 None 时校验罚款归属（读者自助必传）
    """
    if channel not in PAY_CHANNEL_LABEL:
        raise BusinessError("缴费渠道参数无效")

    with db.transaction() as cur:
        fine = _load_fine_for_update(cur, fine_id, expect_reader_id)

        if fine["status"] == "PAID":
            raise BusinessError("该笔罚款已缴纳，无需重复操作")
        if channel == "ONLINE" and fine["reason"] not in SELF_PAY_REASONS:
            raise BusinessError(
                f"{REASON_TEXT.get(fine['reason'], fine['reason'])}赔偿需要馆员核实，"
                "请到馆柜台办理"
            )

        cur.execute(
            "UPDATE fine_record SET status = 'PAID', paid_at = NOW(), "
            "       pay_channel = %s, paid_by = %s WHERE fine_id = %s",
            (channel, operator_id, fine_id),
        )
        log_service.write(
            cur, operator_id, "PAY_FINE", "fine_record", fine_id,
            f"amount={fine['amount']} reason={fine['reason']} "
            f"borrow_id={fine['borrow_id']} channel={channel}", ip,
        )

    return {
        "fine_id": fine_id,
        "amount": fine["amount"],
        "reason": fine["reason"],
        "channel": channel,
        "reader_id": fine["reader_id"],
    }


@db.retry_on_conflict
def pay_all_fines(reader_id, operator_id, ip=None, channel="ONLINE",
                  expect_reader_id=None):
    """一次性结清该读者的全部「可自助缴纳」罚款。

    只结清 OVERDUE：把需要馆员核实的遗失/损坏赔偿也自动划走，
    等于绕过了上面那条业务规则。返回还剩多少需要到馆处理。
    """
    if channel not in PAY_CHANNEL_LABEL:
        raise BusinessError("缴费渠道参数无效")
    if expect_reader_id is not None and expect_reader_id != reader_id:
        raise BusinessError("罚款记录不存在或不属于当前读者", status=404)

    with db.transaction() as cur:
        cur.execute(
            "SELECT f.fine_id, f.amount, f.reason "
            "FROM fine_record f JOIN borrow_record br ON br.borrow_id = f.borrow_id "
            "WHERE br.reader_id = %s AND f.status = 'UNPAID' FOR UPDATE",
            (reader_id,),
        )
        rows = cur.fetchall()
        payable = [r for r in rows if r["reason"] in SELF_PAY_REASONS]
        manual = [r for r in rows if r["reason"] not in SELF_PAY_REASONS]

        if not payable:
            if manual:
                raise BusinessError(
                    "剩余罚款需要馆员核实，请到馆柜台办理"
                )
            raise BusinessError("当前没有未缴罚款")

        total = sum(float(r["amount"]) for r in payable)
        ids = [r["fine_id"] for r in payable]
        placeholders = ",".join(["%s"] * len(ids))
        cur.execute(
            f"UPDATE fine_record SET status = 'PAID', paid_at = NOW(), "
            f"       pay_channel = %s, paid_by = %s "
            f"WHERE fine_id IN ({placeholders})",
            tuple([channel, operator_id] + ids),
        )
        log_service.write(
            cur, operator_id, "PAY_FINE", "reader", reader_id,
            f"fines={len(ids)} amount={total:.2f} channel={channel} "
            f"manual_left={len(manual)}", ip,
        )

    return {
        "count": len(ids),
        "amount": round(total, 2),
        "manual_count": len(manual),
        "manual_amount": round(sum(float(r["amount"]) for r in manual), 2),
    }


@db.retry_on_conflict
def pay_fines_of_borrow(borrow_id, operator_id, ip=None, channel="COUNTER"):
    """后台按「一次借阅」结清罚款。

    一次借阅可能同时有逾期与损坏两笔罚款，逐笔点太慢，因此提供按借阅结清。
    柜台结清不限制原因（馆员当面核实过实物）。
    """
    if channel not in PAY_CHANNEL_LABEL:
        raise BusinessError("缴费渠道参数无效")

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
            "UPDATE fine_record SET status = 'PAID', paid_at = NOW(), "
            "       pay_channel = %s, paid_by = %s "
            "WHERE borrow_id = %s AND status = 'UNPAID'",
            (channel, operator_id, borrow_id),
        )
        log_service.write(
            cur, operator_id, "PAY_FINE", "borrow_record", borrow_id,
            f"fines={row['n']} amount={row['amt']} channel={channel}", ip,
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
    """读者的罚款明细。

    排序不能写 `ORDER BY f.status`：字符串比较下 'PAID' < 'UNPAID'，
    会把已缴的排到前面，未缴的反被压到下面。
    """
    rows = db.query_all(
        "SELECT f.fine_id, f.amount, f.reason, f.status, f.created_at, f.paid_at, "
        "       f.pay_channel, u.real_name AS paid_by_name, "
        "       b.title AS book_title, br.borrow_id "
        "FROM fine_record f "
        "JOIN borrow_record br ON br.borrow_id = f.borrow_id "
        "JOIN book b ON b.book_id = br.book_id "
        "LEFT JOIN sys_user u ON u.user_id = f.paid_by "
        "WHERE br.reader_id = %s "
        "ORDER BY CASE WHEN f.status = 'UNPAID' THEN 0 ELSE 1 END, f.fine_id DESC",
        (reader_id,),
    )
    for row in rows:
        row["self_payable"] = row["reason"] in SELF_PAY_REASONS
    return rows


def borrow_form_options():
    """管理员代办借书表单：可选读者与当前有可借复本的在架图书。"""
    readers = db.query_all(
        "SELECT r.reader_id, r.reader_no, u.real_name, r.status, "
        "       u.status AS user_status, (r.expire_date < CURDATE()) AS expired "
        "FROM reader r JOIN sys_user u ON u.user_id = r.user_id "
        "ORDER BY r.reader_no"
    )
    books = db.query_all(
        "SELECT b.book_id, b.title, c.name AS category, "
        "       b.available_copies, b.total_copies "
        "FROM book b JOIN category c ON c.category_id = b.category_id "
        "WHERE b.status = 'ON_SHELF' AND b.available_copies > 0 "
        "ORDER BY b.title, b.book_id"
    )
    return readers, books


def all_borrows(keyword=None, status=None, sort=None, dir=None,
                page=1, page_size=25):
    """管理员用的全量借阅列表。

    排序走 `sorting.BORROW_SORTER` 白名单：前端只传字段键，
    SQL 片段由服务端给出，`ORDER BY` 不拼接任何用户输入。

    未指定排序时保持「在借优先，再按应还日期」——这是柜台最常用的视角；
    一旦显式点了某一列，就按该列整体排序（不再把在借记录单独提到最前），
    否则"按读者名排序"看起来会像只排了在借那一部分。
    """
    from .book_service import _escape_like

    where = []
    params = {}
    if keyword:
        where.append("(book_title LIKE %(kw)s OR reader_no LIKE %(kw)s "
                     "OR reader_name LIKE %(kw)s)")
        params["kw"] = f"%{_escape_like(keyword)}%"
    if status == "ACTIVE":
        where.append("active_flag = 1")
    elif status == "OVERDUE":
        where.append("active_flag = 1 AND overdue_days > 0")
    elif status in STATUS_LABEL:
        where.append("status = %(st)s")
        params["st"] = status

    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    total = db.query_value(
        "SELECT COUNT(*) AS n FROM v_borrow_summary" + where_sql, params, default=0
    )
    win = page_window(total, page, page_size)

    key, dirn, order = BORROW_SORTER.resolve(sort, dir)
    if not BORROW_SORTER.is_valid(sort):
        # 没传排序、或传了非法键：都用「在借优先，再按应还日期」这个复合序。
        # 非法键必须与「没传」表现一致，否则改一下 URL 就能让列表跳到
        # 另一个默认次序（看着像数据错乱）。
        order = "active_flag DESC, due_date, borrow_id DESC"

    rows = db.query_all(
        "SELECT borrow_id, reader_id, book_id, reader_no, reader_name, book_title, "
        "       category, borrow_date, due_date, return_date, renew_count, status, "
        "       active_flag, overdue_days, fine_amount, fine_status "
        "FROM v_borrow_summary" + where_sql +
        " ORDER BY " + order +
        " LIMIT %(limit)s OFFSET %(offset)s",
        dict(params, limit=win["page_size"], offset=win["offset"]),
    )
    return {"rows": rows, "sort": key, "dir": dirn, **win}
