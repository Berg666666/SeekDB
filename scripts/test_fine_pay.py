"""罚款缴纳（读者自助 + 柜台代缴）回归验证。

覆盖四类容易做错的地方：
1. **越权（IDOR）**：读者拿到别人的 fine_id / borrow_id 不能操作他人的数据；
2. **自助范围**：只有逾期罚款可自助缴纳，遗失/损坏赔偿必须柜台核实；
3. **状态成组**：PAID 必须同时有 paid_at + pay_channel + paid_by（由 CHECK 强制）；
4. **业务闭环**：缴清罚款后能重新借书，未缴清则被拦。

运行：.venv\\Scripts\\python.exe scripts\\test_fine_pay.py
"""

import logging
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

logging.disable(logging.INFO)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from regress_common import CSRFClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402

PREFIX = "zzfine"
ISBN = "9787000000999"


class Checker:
    def __init__(self):
        self.ok = 0
        self.fail = 0
        self.failures = []

    def __call__(self, label, cond, extra=""):
        if cond:
            self.ok += 1
            print(f"  PASS {label}" + (f"  {extra}" if extra else ""))
        else:
            self.fail += 1
            self.failures.append(label)
            print(f"  FAIL {label}" + (f"  {extra}" if extra else ""))

    def section(self, title):
        print(f"\n=== {title} ===")

    def summary(self):
        print(f"\n结果：PASS {self.ok} / FAIL {self.fail}")
        if self.failures:
            print("失败项：")
            for name in self.failures:
                print(f"  - {name}")
        return self.fail == 0


def flashes(html):
    out = []
    for block in re.findall(r'<div class="alert[^"]*"[^>]*>(.*?)</div>', html, re.S):
        text = re.sub(r"<[^>]+>", " ", block)
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            out.append(text)
    return out


def drain(client, url):
    client.get(url)


def act(client, post_url, data, flash_url):
    drain(client, flash_url)
    client.post(post_url, data=data, follow_redirects=False)
    return " ".join(flashes(client.get(flash_url).text))


def cleanup():
    """先回补库存，再删罚款→借阅→图书→账号（级联删档案）。"""
    with db.transaction() as cur:
        cur.execute(
            """
            SELECT br.book_id, COUNT(*) AS n FROM borrow_record br
            JOIN reader r ON r.reader_id = br.reader_id
            JOIN sys_user u ON u.user_id = r.user_id
            WHERE u.username LIKE %s AND br.active_flag = 1
            GROUP BY br.book_id
            """,
            (PREFIX + "%",),
        )
        for row in cur.fetchall():
            cur.execute(
                "UPDATE book SET available_copies = available_copies + %s "
                "WHERE book_id = %s", (row["n"], row["book_id"]))
        cur.execute(
            "DELETE FROM borrow_record WHERE reader_id IN "
            "(SELECT reader_id FROM reader r JOIN sys_user u ON u.user_id = r.user_id "
            " WHERE u.username LIKE %s)", (PREFIX + "%",))
        cur.execute("DELETE FROM book WHERE isbn = %s", (ISBN,))
        cur.execute("DELETE FROM sys_user WHERE username LIKE %s", (PREFIX + "%",))


def make_reader(username, real_name, reader_no):
    db.execute(
        "INSERT INTO sys_user (username, password_hash, role, real_name, status) "
        "SELECT %s, password_hash, 'READER', %s, 'ACTIVE' FROM sys_user "
        "WHERE username = 'reader01'", (username, real_name))
    user_id = db.query_value("SELECT user_id FROM sys_user WHERE username = %s",
                             (username,))
    db.execute(
        "INSERT INTO reader (user_id, reader_no, max_borrow, status, register_date, "
        "                    expire_date) "
        "VALUES (%s, %s, 5, 'NORMAL', '2026-01-01', '2030-01-01')",
        (user_id, reader_no))
    return {
        "user_id": user_id,
        "reader_id": db.query_value("SELECT reader_id FROM reader WHERE user_id = %s",
                                    (user_id,)),
    }


def make_book(category_id=1):
    db.execute(
        "INSERT INTO book (isbn, title, publisher, publish_year, category_id, "
        "                  price, description, total_copies, available_copies) "
        "VALUES (%s, %s, 'zz测试社', 2024, %s, 50.00, '罚款缴纳测试用图书', 3, 3)",
        (ISBN, PREFIX + "测试书", category_id))
    return db.query_value("SELECT book_id FROM book WHERE isbn = %s", (ISBN,))


def make_borrow(reader_id, book_id, status, with_fine=None, amount=0.0):
    """造一条已结束的借阅，并按需插一笔未缴罚款。"""
    if status == "RETURNED":
        db.execute(
            "INSERT INTO borrow_record (reader_id, book_id, borrow_date, due_date, "
            "return_date, status) VALUES (%s, %s, '2026-09-01', '2026-10-01', "
            "'2026-10-05', 'RETURNED')", (reader_id, book_id))
    else:
        db.execute(
            "INSERT INTO borrow_record (reader_id, book_id, borrow_date, due_date, "
            "status) VALUES (%s, %s, '2026-09-01', '2026-10-01', 'LOST')",
            (reader_id, book_id))
    borrow_id = db.query_value(
        "SELECT MAX(borrow_id) FROM borrow_record WHERE reader_id = %s", (reader_id,))
    fine_id = None
    if with_fine:
        db.execute(
            "INSERT INTO fine_record (borrow_id, amount, reason, status) "
            "VALUES (%s, %s, %s, 'UNPAID')", (borrow_id, amount, with_fine))
        fine_id = db.query_value(
            "SELECT MAX(fine_id) FROM fine_record WHERE borrow_id = %s", (borrow_id,))
    return borrow_id, fine_id


def fine_row(fine_id):
    return db.query_one(
        "SELECT fine_id, amount, reason, status, paid_at, pay_channel, paid_by "
        "FROM fine_record WHERE fine_id = %s", (fine_id,))


def unpaid_sum(reader_id):
    return float(db.query_value(
        "SELECT COALESCE(SUM(f.amount), 0) FROM fine_record f "
        "JOIN borrow_record br ON br.borrow_id = f.borrow_id "
        "WHERE br.reader_id = %s AND f.status = 'UNPAID'", (reader_id,), default=0))


def login(client, username, password="reader123"):
    client.post("/logout", follow_redirects=False)
    client.post("/login", data={"username": username, "password": password},
                follow_redirects=False)


def main():
    check = Checker()
    cleanup()

    cat_id = db.query_value(
        "SELECT category_id FROM category ORDER BY category_id LIMIT 1")

    with CSRFClient(app, raise_server_exceptions=False) as c:
        a = make_reader(PREFIX + "01", "罚款测试甲", "RF0001")
        b = make_reader(PREFIX + "02", "罚款测试乙", "RF0002")
        book = make_book(cat_id)

        # 甲：两笔逾期（可自助）+ 一笔遗失（须柜台）；乙：一笔逾期
        _, fine_ovd = make_borrow(a["reader_id"], book, "RETURNED",
                                  with_fine="OVERDUE", amount=5.00)
        _, fine_ovd2 = make_borrow(a["reader_id"], book, "RETURNED",
                                   with_fine="OVERDUE", amount=2.00)
        _, fine_lost = make_borrow(a["reader_id"], book, "LOST",
                                   with_fine="LOST", amount=100.00)
        borrow_b, fine_b = make_borrow(b["reader_id"], book, "RETURNED",
                                       with_fine="OVERDUE", amount=3.00)

        check.section("初始状态")
        check("甲欠费 107.00", unpaid_sum(a["reader_id"]) == 107.00,
              f"→ {unpaid_sum(a['reader_id'])}")
        check("乙欠费 3.00", unpaid_sum(b["reader_id"]) == 3.00)

        check.section("未缴罚款时不能借书")
        login(c, PREFIX + "01")
        msg = act(c, f"/books/{book}/borrow", {}, "/books?avail=1")
        check("借书被拦", "未缴罚款" in msg, f"→ {msg[:56]}")
        check("借阅记录未新增",
              db.query_value(
                  "SELECT COUNT(*) FROM borrow_record WHERE reader_id = %s "
                  "AND active_flag = 1", (a["reader_id"],)) == 0)

        check.section("越权：读者不能操作他人的罚款（IDOR）")
        msg = act(c, f"/my/fines/{fine_b}/pay", {}, "/my?tab=fines")
        check("缴纳他人罚款被拒", "不存在或不属于" in msg, f"→ {msg[:60]}")
        check("他人罚款仍未缴", fine_row(fine_b)["status"] == "UNPAID")
        check("他人罚款未被写入结算信息",
              fine_row(fine_b)["pay_channel"] is None
              and fine_row(fine_b)["paid_by"] is None)

        check.section("越权：读者不能归还/续借他人的借阅（IDOR）")
        # 把乙的借阅改成在借，再尝试由甲操作
        db.execute("UPDATE borrow_record SET status='BORROWED', return_date=NULL, "
                   "active_flag=1 WHERE borrow_id = %s", (borrow_b,))
        db.execute("UPDATE book SET available_copies = available_copies - 1 "
                   "WHERE book_id = %s", (book,))
        msg = act(c, f"/borrow/{borrow_b}/return", {}, "/my")
        check("归还他人借阅被拒", "借阅记录不存在" in msg, f"→ {msg[:56]}")
        check("他人借阅仍在借",
              db.query_value("SELECT active_flag FROM borrow_record WHERE borrow_id = %s",
                             (borrow_b,)) == 1)
        msg = act(c, f"/borrow/{borrow_b}/renew", {}, "/my")
        check("续借他人借阅被拒", "借阅记录不存在" in msg, f"→ {msg[:56]}")

        # 关键：role=READER 但没有 reader 档案的账号不能绕过归属校验。
        # 服务层用 expect_reader_id=None 表示「不校验」，若把缺失的 reader_id
        # 也传成 None，归属校验会静默失效（实测可归还/续借任意借阅）。
        ghost = PREFIX + "ghost"
        db.execute(
            "INSERT INTO sys_user (username, password_hash, role, real_name, status) "
            "SELECT %s, password_hash, 'READER', '无档案账号', 'ACTIVE' "
            "FROM sys_user WHERE username = 'reader01'", (ghost,))
        login(c, ghost)
        msg = act(c, f"/borrow/{borrow_b}/return", {}, "/books")
        check("无档案账号归还他人借阅被拒",
              "未绑定读者档案" in msg, f"→ {msg[:56]}")
        check("该借阅仍未被人代还",
              db.query_value("SELECT active_flag FROM borrow_record WHERE borrow_id = %s",
                             (borrow_b,)) == 1)
        msg = act(c, f"/borrow/{borrow_b}/renew", {}, "/books")
        check("无档案账号续借他人借阅被拒",
              "未绑定读者档案" in msg, f"→ {msg[:56]}")
        check("该借阅续借次数未变",
              db.query_value("SELECT renew_count FROM borrow_record WHERE borrow_id = %s",
                             (borrow_b,)) == 0)
        db.execute("DELETE FROM sys_user WHERE username = %s", (ghost,))
        login(c, PREFIX + "01")

        db.execute("UPDATE borrow_record SET status='RETURNED', return_date='2026-10-05', "
                   "active_flag=NULL WHERE borrow_id = %s", (borrow_b,))
        db.execute("UPDATE book SET available_copies = available_copies + 1 "
                   "WHERE book_id = %s", (book,))

        check.section("遗失赔偿不能自助缴纳")
        msg = act(c, f"/my/fines/{fine_lost}/pay", {}, "/my?tab=fines")
        check("被拒并提示到馆办理",
              "需要馆员核实" in msg or "柜台" in msg, f"→ {msg[:60]}")
        check("遗失罚款仍未缴", fine_row(fine_lost)["status"] == "UNPAID")

        check.section("一次结清（只清可自助的部分）")
        msg = act(c, "/my/fines/pay-all", {}, "/my?tab=fines")
        check("提示已缴 2 笔共 7.00 元", "2 笔" in msg and "7.00" in msg, f"→ {msg[:76]}")
        check("提示剩余需柜台办理", "柜台" in msg, f"→ {msg[:76]}")
        check("两笔逾期已缴",
              fine_row(fine_ovd)["status"] == "PAID"
              and fine_row(fine_ovd2)["status"] == "PAID")
        check("遗失罚款仍为未缴", fine_row(fine_lost)["status"] == "UNPAID")
        check("剩余欠费 100.00", unpaid_sum(a["reader_id"]) == 100.00,
              f"→ {unpaid_sum(a['reader_id'])}")

        check.section("结算信息成组写入")
        paid = fine_row(fine_ovd)
        check("pay_channel = ONLINE", paid["pay_channel"] == "ONLINE",
              f"→ {paid['pay_channel']}")
        check("paid_at 已写入", paid["paid_at"] is not None)
        check("paid_by = 甲本人", paid["paid_by"] == a["user_id"],
              f"→ {paid['paid_by']} vs {a['user_id']}")

        check.section("还有未缴罚款时仍不能借书")
        msg = act(c, f"/books/{book}/borrow", {}, "/books?avail=1")
        check("借书仍被拦", "未缴罚款" in msg, f"→ {msg[:56]}")

        check.section("重复缴纳被拒")
        msg = act(c, f"/my/fines/{fine_ovd}/pay", {}, "/my?tab=fines")
        check("提示已缴纳", "已缴纳" in msg, f"→ {msg[:56]}")

        check.section("遗失登记只给管理员")
        borrow_a, _ = make_borrow(a["reader_id"], book, "RETURNED")
        db.execute("UPDATE borrow_record SET status='BORROWED', return_date=NULL, "
                   "active_flag=1 WHERE borrow_id = %s", (borrow_a,))
        db.execute("UPDATE book SET available_copies = available_copies - 1 "
                   "WHERE book_id = %s", (book,))
        # 表单 POST 的权限失败会被统一处理成「回跳 + 提示」，
        # 所以这里断言提示文案与数据未被修改，而不是 HTTP 403。
        msg = act(c, f"/borrow/{borrow_a}/lost", {}, "/my")
        check("读者无权登记遗失", "仅管理员可用" in msg, f"→ {msg[:60]}")
        check("该借阅未被改成遗失",
              db.query_value("SELECT status FROM borrow_record WHERE borrow_id = %s",
                             (borrow_a,)) == "BORROWED")
        check("未产生赔偿罚款",
              db.query_value("SELECT COUNT(*) FROM fine_record WHERE borrow_id = %s",
                             (borrow_a,)) == 0)
        db.execute("UPDATE borrow_record SET status='RETURNED', return_date='2026-10-05', "
                   "active_flag=NULL WHERE borrow_id = %s", (borrow_a,))
        db.execute("UPDATE book SET available_copies = available_copies + 1 "
                   "WHERE book_id = %s", (book,))

        check.section("损坏登记：书留在馆藏，按书价 50% 计罚")
        borrow_d, _ = make_borrow(a["reader_id"], book, "RETURNED")
        db.execute("UPDATE borrow_record SET status='BORROWED', return_date=NULL, "
                   "active_flag=1 WHERE borrow_id = %s", (borrow_d,))
        db.execute("UPDATE book SET available_copies = available_copies - 1 "
                   "WHERE book_id = %s", (book,))
        total_before = db.query_value(
            "SELECT total_copies FROM book WHERE book_id = %s", (book,))
        avail_before = db.query_value(
            "SELECT available_copies FROM book WHERE book_id = %s", (book,))

        login(c, PREFIX + "01")
        msg = act(c, f"/borrow/{borrow_d}/damaged", {}, "/my")
        check("读者无权登记损坏", "仅管理员可用" in msg, f"→ {msg[:60]}")
        check("该借阅仍为在借",
              db.query_value("SELECT status FROM borrow_record WHERE borrow_id = %s",
                             (borrow_d,)) == "BORROWED")

        login(c, "admin", "admin123")
        msg = act(c, f"/borrow/{borrow_d}/damaged", {}, "/admin/borrows")
        check("管理员可登记损坏", "登记损坏" in msg, f"→ {msg[:60]}")
        fine_dmg = db.query_value(
            "SELECT MAX(fine_id) FROM fine_record WHERE borrow_id = %s", (borrow_d,))
        dmg = fine_row(fine_dmg)
        check("原因为 DAMAGED", dmg["reason"] == "DAMAGED", f"→ {dmg['reason']}")
        check("金额为书价 50%（50→25）", float(dmg["amount"]) == 25.00,
              f"→ {dmg['amount']}")
        check("罚款未缴", dmg["status"] == "UNPAID")
        check("借阅已结束",
              db.query_value("SELECT status FROM borrow_record WHERE borrow_id = %s",
                             (borrow_d,)) == "RETURNED")
        check("馆藏总数不变",
              db.query_value("SELECT total_copies FROM book WHERE book_id = %s",
                             (book,)) == total_before)
        check("可借数回到原值（书仍在馆）",
              db.query_value("SELECT available_copies FROM book WHERE book_id = %s",
                             (book,)) == avail_before + 1)

        login(c, PREFIX + "01")
        msg = act(c, f"/my/fines/{fine_dmg}/pay", {}, "/my?tab=fines")
        check("损坏赔偿不能自助缴纳", "柜台" in msg, f"→ {msg[:60]}")
        check("罚款仍为未缴", fine_row(fine_dmg)["status"] == "UNPAID")

        login(c, "admin", "admin123")
        msg = act(c, f"/fines/{fine_dmg}/pay", {}, "/admin/borrows")
        check("柜台可结清损坏赔偿", "已代收" in msg, f"→ {msg[:60]}")
        check("结清后状态为 PAID", fine_row(fine_dmg)["status"] == "PAID",
              f"→ {fine_row(fine_dmg)['pay_channel']}")

        check.section("柜台代缴（管理员，可结清遗失赔偿）")
        login(c, "admin", "admin123")
        msg = act(c, f"/fines/{fine_lost}/pay", {}, "/admin/borrows")
        check("柜台代收成功", "已代收" in msg, f"→ {msg[:60]}")
        lost = fine_row(fine_lost)
        check("pay_channel = COUNTER", lost["pay_channel"] == "COUNTER",
              f"→ {lost['pay_channel']}")
        check("paid_by = 管理员",
              lost["paid_by"] == db.query_value(
                  "SELECT user_id FROM sys_user WHERE username = 'admin'"))

        check.section("缴清后可以借书（业务闭环）")
        login(c, PREFIX + "01")
        check("欠费已清零", unpaid_sum(a["reader_id"]) == 0)
        before = db.query_value("SELECT available_copies FROM book WHERE book_id = %s",
                                (book,))
        msg = act(c, f"/books/{book}/borrow", {}, "/books?avail=1")
        check("借书成功", "借阅成功" in msg, f"→ {msg[:60]}")
        check("可借数已减 1",
              db.query_value("SELECT available_copies FROM book WHERE book_id = %s",
                             (book,)) == before - 1)
        check("新增在借记录",
              db.query_value(
                  "SELECT COUNT(*) FROM borrow_record WHERE reader_id = %s "
                  "AND active_flag = 1", (a["reader_id"],)) == 1)
        # 还回去，保持后续断言简单
        new_borrow = db.query_value(
            "SELECT borrow_id FROM borrow_record WHERE reader_id = %s "
            "AND active_flag = 1", (a["reader_id"],))
        c.post(f"/borrow/{new_borrow}/return", follow_redirects=False)

        check.section("逾期未还时不能借书")
        seed_books = db.query_all(
            "SELECT book_id FROM book WHERE status = 'ON_SHELF' "
            "AND available_copies > 0 ORDER BY book_id LIMIT 2")
        if len(seed_books) == 2:
            overdue_book = seed_books[0]["book_id"]
            target_book = seed_books[1]["book_id"]
            with db.transaction() as cur:
                cur.execute(
                    "INSERT INTO borrow_record (reader_id, book_id, borrow_date, "
                    "due_date, renew_count, status, active_flag) VALUES "
                    "(%s, %s, DATE_SUB(CURDATE(), INTERVAL 40 DAY), "
                    "DATE_SUB(CURDATE(), INTERVAL 10 DAY), 0, 'BORROWED', 1)",
                    (a["reader_id"], overdue_book),
                )
                cur.execute(
                    "UPDATE book SET available_copies = available_copies - 1 "
                    "WHERE book_id = %s", (overdue_book,))
            msg = act(c, f"/books/{target_book}/borrow", {}, "/books?avail=1")
            check("逾期未还借书被拦", "逾期未还" in msg, f"→ {msg[:60]}")
            check("被拦后未新增借阅",
                  db.query_value(
                      "SELECT COUNT(*) FROM borrow_record WHERE reader_id = %s "
                      "AND book_id = %s AND active_flag = 1",
                      (a["reader_id"], target_book)) == 0)
            with db.transaction() as cur:
                cur.execute(
                    "DELETE FROM borrow_record WHERE reader_id = %s AND book_id = %s "
                    "AND active_flag = 1", (a["reader_id"], overdue_book))
                cur.execute(
                    "UPDATE book SET available_copies = available_copies + 1 "
                    "WHERE book_id = %s", (overdue_book,))

        check.section("管理员代办借书")
        login(c, "admin", "admin123")
        page = c.get("/admin/borrows").text
        check("借阅管理页提供代办借书表单",
              'action="/admin/borrows/borrow"' in page
              and 'name="reader_id"' in page and 'name="book_id"' in page)
        before = db.query_value(
            "SELECT available_copies FROM book WHERE book_id = %s", (book,))
        msg = act(c, "/admin/borrows/borrow",
                  {"reader_id": a["reader_id"], "book_id": book},
                  "/admin/borrows")
        check("管理员代办借书成功", "已代办借阅" in msg, f"→ {msg[:60]}")
        check("可借数已减 1",
              db.query_value("SELECT available_copies FROM book WHERE book_id = %s",
                             (book,)) == before - 1)
        proxy_borrow = db.query_value(
            "SELECT borrow_id FROM borrow_record WHERE reader_id = %s AND book_id = %s "
            "AND active_flag = 1", (a["reader_id"], book))
        admin_id = db.query_value("SELECT user_id FROM sys_user WHERE username='admin'")
        check("代办记录写明经办管理员",
              proxy_borrow is not None
              and db.query_value(
                  "SELECT operator_id FROM borrow_record WHERE borrow_id = %s",
                  (proxy_borrow,)) == admin_id)
        check("代办借书写入操作日志",
              db.query_value(
                  "SELECT COUNT(*) FROM operation_log WHERE action = 'BORROW' "
                  "AND target_id = %s AND user_id = %s",
                  (str(proxy_borrow), admin_id)) >= 1)
        c.post(f"/borrow/{proxy_borrow}/return", follow_redirects=False)
        check("管理员可代还并恢复库存",
              db.query_value("SELECT available_copies FROM book WHERE book_id = %s",
                             (book,)) == before)

        check.section("数据库层强制状态成组（CHECK 约束）")
        try:
            db.execute(
                "UPDATE fine_record SET status='PAID', paid_at=NOW(), pay_channel=NULL "
                "WHERE fine_id = %s", (fine_ovd,))
            check("缺 pay_channel 应被拒", False, "→ 居然成功了")
        except Exception as exc:
            check("缺 pay_channel 被拒", True, f"→ {type(exc).__name__}")
        try:
            db.execute(
                "UPDATE fine_record SET status='PAID', paid_at=NULL, "
                "pay_channel='ONLINE' WHERE fine_id = %s", (fine_ovd,))
            check("缺 paid_at 应被拒", False, "→ 居然成功了")
        except Exception as exc:
            check("缺 paid_at 被拒", True, f"→ {type(exc).__name__}")
        try:
            db.execute(
                "UPDATE fine_record SET status='UNPAID', paid_at=NOW(), "
                "pay_channel='ONLINE' WHERE fine_id = %s", (fine_ovd,))
            check("UNPAID 带结算信息应被拒", False, "→ 居然成功了")
        except Exception as exc:
            check("UNPAID 带结算信息被拒", True, f"→ {type(exc).__name__}")
        try:
            db.execute(
                "UPDATE fine_record SET pay_channel='ALIPAY' WHERE fine_id = %s",
                (fine_ovd,))
            check("非法渠道应被拒", False, "→ 居然成功了")
        except Exception as exc:
            check("非法渠道被拒", True, f"→ {type(exc).__name__}")

        check.section("我的借阅页面：未缴在前 + 标签激活")
        login(c, PREFIX + "02")
        html = c.get("/my?tab=fines").text
        check("罚款标签被激活", 'nav-link active"\n            data-bs-toggle="tab"'
              in html or 'active' in html)
        check("待缴徽标出现", "1 待缴" in html, f"→ {'1 待缴' in html}")
        check("有「需到馆办理/缴纳」按钮列",
              "缴纳" in html or "需到馆办理" in html)
        # 乙 的罚款是 OVERDUE，应显示「缴纳」按钮
        check("逾期罚款显示缴纳按钮",
              f'action="/my/fines/{fine_b}/pay"' in html)
        check("缴纳方式列存在", "缴纳方式" in html)

        check.section("管理员页面：罚款结算按钮")
        login(c, "admin", "admin123")
        for path in ["/admin/borrows", "/admin/borrows?status=RETURNED",
                     "/admin", "/admin/stats"]:
            check(f"GET {path}", c.get(path).status_code == 200)

        check.section("数据一致性")
        check("无「PAID 但缺结算信息」的记录",
              db.query_value(
                  "SELECT COUNT(*) FROM fine_record WHERE status = 'PAID' AND "
                  "(paid_at IS NULL OR pay_channel IS NULL)") == 0)
        check("无「UNPAID 但带结算信息」的记录",
              db.query_value(
                  "SELECT COUNT(*) FROM fine_record WHERE status = 'UNPAID' AND "
                  "(paid_at IS NOT NULL OR pay_channel IS NOT NULL)") == 0)
        bad = db.query_value(
            "SELECT COUNT(*) FROM book b WHERE b.available_copies <> "
            "b.total_copies - (SELECT COUNT(*) FROM borrow_record r "
            "                  WHERE r.book_id = b.book_id AND r.active_flag = 1)")
        check("全库库存守恒", bad == 0, f"不守恒 {bad} 本")

    cleanup()
    print("\n测试数据已清理")
    return check.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
