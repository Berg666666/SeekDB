"""并发与借还事务回归验证。

这个脚本专门验证「在多线程同时抢同一份资源时，数据库约束与事务锁是否守得住」。
这类问题用顺序执行永远测不出来，必须真并发。

六个场景：
  1. 8 人同抢最后 1 册        → 只能 1 人成功，库存不为负
  2. 同一人同书并发重复借      → 只能 1 条在借（uk_active 第二道防线）
  3. 同一借阅并发归还          → 只能 1 次成功，库存只 +1
  4. 同一借阅并发续借          → 成功次数不超过 max_renew
  5. 借阅上限边界              → 只剩 1 个名额时 8 个并发请求只成 1 个
  6. HTTP 层并发（完整链路）   → 表现与直接调服务层一致

判据不是"没报错"，而是**成功次数精确等于理论值**，外加库存守恒、无重复在借。

为什么场景 5 才是真正检验行锁的那个（实测得出）：
**库存类越界有 CHECK 兜底，借阅上限没有。**
用不加 `FOR UPDATE` 的朴素实现做对照实验，结果是
  - 「抢最后 1 册」：朴素实现也只成功 1 次——因为多卖会让
    `ck_book_copies CHECK (available_copies BETWEEN 0 AND total_copies)` 失败，
    数据库把竞态吸收了（只是用户看到的是 SQL 异常而非友好提示）；
  - 「只剩 1 个借阅名额」：朴素实现成功 2 次、在借数变 6（上限 5），
    因为 `reader.max_borrow` 只是普通列，**没有任何约束能阻止在借数超过上限**。
所以场景 5 的断言才真正证明 `FOR UPDATE` 在起作用，场景 1/3 则同时验证
"锁 + 约束"组合下的用户可见行为（拒绝原因是业务提示，`error == 0`）。

运行：.venv\\Scripts\\python.exe scripts\\test_concurrency.py
"""

import concurrent.futures
import logging
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 并发测试需要比默认更多的连接；必须在导入 app.config 之前设置
os.environ.setdefault("SEEKDB_POOL_SIZE", "16")

logging.disable(logging.INFO)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app import db  # noqa: E402
from app.config import settings  # noqa: E402
from app.errors import BusinessError  # noqa: E402
from app.services import borrow_service  # noqa: E402

PREFIX = "zzcc"
ISBN_LIKE = "9787000002%"
THREADS = 8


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


# ---------------------------------------------------------------------------
# 并发执行器
# ---------------------------------------------------------------------------
def run_concurrent(n, fn):
    """让 n 个线程在同一个瞬间起跑，返回每个线程的结果。

    用 Barrier 而不是简单的 Thread 启动：线程逐个启动会有几十毫秒错峰，
    那样测出来的是"串行执行"，根本没进入竞争窗口。
    """
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        barrier.wait()
        started = time.perf_counter()
        try:
            out = fn(i)
            results[i] = ("ok", out, started, time.perf_counter())
        except BusinessError as exc:
            results[i] = ("rejected", exc.message, started, time.perf_counter())
        except Exception as exc:  # noqa: BLE001 - 意外异常要显式暴露
            results[i] = ("error", f"{type(exc).__name__}: {exc}",
                          started, time.perf_counter())

    threads = [threading.Thread(target=worker, args=(i,), daemon=True)
               for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)

    hung = sum(1 for t in threads if t.is_alive())
    if hung:
        raise RuntimeError(f"{hung} 个线程超时未结束，可能存在锁等待或死锁")
    return results


def peak_overlap(results):
    """计算时间轴上同时运行的最大线程数，用来证明真的并发了。"""
    events = []
    for item in results:
        if item is None:
            continue
        started, ended = item[2], item[3]
        events.append((started, 1))
        events.append((ended, -1))
    events.sort()
    current = peak = 0
    for _, delta in events:
        current += delta
        peak = max(peak, current)
    return peak


def tally(results):
    counts = {"ok": 0, "rejected": 0, "error": 0}
    messages = []
    for item in results:
        counts[item[0]] += 1
        if item[0] != "ok":
            messages.append(str(item[1]))
    return counts, messages


# ---------------------------------------------------------------------------
# 测试数据
# ---------------------------------------------------------------------------
def cleanup():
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
        cur.execute("DELETE FROM book WHERE isbn LIKE %s", (ISBN_LIKE,))
        cur.execute("DELETE FROM sys_user WHERE username LIKE %s", (PREFIX + "%",))


def make_reader(idx, max_borrow=5):
    username = f"{PREFIX}{idx:02d}"
    db.execute(
        "INSERT INTO sys_user (username, password_hash, role, real_name, status) "
        "SELECT %s, password_hash, 'READER', %s, 'ACTIVE' FROM sys_user "
        "WHERE username = 'reader01'", (username, f"并发测试{idx:02d}"))
    user_id = db.query_value("SELECT user_id FROM sys_user WHERE username = %s",
                             (username,))
    db.execute(
        "INSERT INTO reader (user_id, reader_no, max_borrow, status, register_date, "
        "                    expire_date) VALUES (%s, %s, %s, 'NORMAL', "
        "'2026-01-01', '2030-01-01')",
        (user_id, f"RC{idx:04d}", max_borrow))
    return {
        "user_id": user_id,
        "reader_id": db.query_value("SELECT reader_id FROM reader WHERE user_id = %s",
                                    (user_id,)),
    }


def make_book(idx, total=1):
    isbn = f"9787000002{idx:03d}"
    db.execute(
        "INSERT INTO book (isbn, title, publisher, publish_year, category_id, "
        "                  price, description, total_copies, available_copies) "
        "VALUES (%s, %s, '并发测试社', 2024, 1, 40.00, '并发测试用图书', %s, %s)",
        (isbn, f"{PREFIX}并发书{idx:03d}", total, total))
    return db.query_value("SELECT book_id FROM book WHERE isbn = %s", (isbn,))


def book_state(book_id):
    return db.query_one(
        "SELECT total_copies, available_copies FROM book WHERE book_id = %s",
        (book_id,))


def active_count(book_id, reader_id=None):
    sql = ("SELECT COUNT(*) AS n FROM borrow_record "
           "WHERE book_id = %s AND active_flag = 1")
    params = [book_id]
    if reader_id is not None:
        sql += " AND reader_id = %s"
        params.append(reader_id)
    return db.query_value(sql, tuple(params))


def create_active_borrow(reader_id, book_id, renew=0):
    """直接造一条在借记录，并同步扣库存（保持不变量）。"""
    with db.transaction() as cur:
        cur.execute(
            "INSERT INTO borrow_record (reader_id, book_id, borrow_date, due_date, "
            "renew_count, status, active_flag) "
            "VALUES (%s, %s, CURDATE(), DATE_ADD(CURDATE(), INTERVAL 30 DAY), "
            "%s, 'BORROWED', 1)", (reader_id, book_id, renew))
        borrow_id = cur.lastrowid
        cur.execute(
            "UPDATE book SET available_copies = available_copies - 1 "
            "WHERE book_id = %s", (book_id,))
    return borrow_id


# ---------------------------------------------------------------------------
# 场景
# ---------------------------------------------------------------------------
def test_last_copy(check):
    check.section("场景 1：8 人同抢最后 1 册")
    book = make_book(1, total=1)
    readers = [make_reader(i) for i in range(1, THREADS + 1)]

    results = run_concurrent(
        THREADS,
        lambda i: borrow_service.borrow_book(
            readers[i]["reader_id"], book, readers[i]["user_id"]))
    counts, messages = tally(results)

    check("恰好 1 人成功", counts["ok"] == 1, f"→ 成功 {counts['ok']} / 拒绝 {counts['rejected']}")
    check("其余全部是业务拒绝而非异常", counts["rejected"] == THREADS - 1
          and counts["error"] == 0, f"→ error {counts['error']}")
    overlap = peak_overlap(results)
    check("确实发生了并发", overlap >= 2, f"→ 峰值同时运行 {overlap} 个线程")

    state = book_state(book)
    check("可借数归零", state["available_copies"] == 0, f"→ {state['available_copies']}")
    check("可借数没有变负", state["available_copies"] >= 0)
    check("只产生 1 条在借", active_count(book) == 1, f"→ {active_count(book)}")
    check("被拒原因统一为「已借完」",
          all("全部借出" in m for m in messages), f"→ {messages[:2]}")


def test_same_reader_same_book(check):
    check.section("场景 2：同一读者并发重复借同一本书")
    book = make_book(2, total=5)
    reader = make_reader(20)

    results = run_concurrent(
        THREADS,
        lambda i: borrow_service.borrow_book(
            reader["reader_id"], book, reader["user_id"]))
    counts, messages = tally(results)

    check("恰好 1 次成功", counts["ok"] == 1, f"→ 成功 {counts['ok']}")
    check("其余被拒且无异常", counts["rejected"] == THREADS - 1 and counts["error"] == 0,
          f"→ error {counts['error']}")
    check("只留下 1 条在借", active_count(book, reader["reader_id"]) == 1,
          f"→ {active_count(book, reader['reader_id'])}")
    state = book_state(book)
    check("库存只扣 1 册", state["available_copies"] == 4, f"→ {state['available_copies']}")
    check("拒绝原因说明重复借阅",
          any("重复借阅" in m or "已达借阅上限" in m for m in messages),
          f"→ {messages[:2]}")


def test_concurrent_return(check):
    check.section("场景 3：同一借阅并发归还")
    book = make_book(3, total=3)
    reader = make_reader(21)
    borrow_id = create_active_borrow(reader["reader_id"], book)
    before = book_state(book)

    results = run_concurrent(
        THREADS,
        lambda i: borrow_service.return_book(borrow_id, reader["user_id"]))
    counts, messages = tally(results)

    check("恰好 1 次归还成功", counts["ok"] == 1, f"→ 成功 {counts['ok']}")
    check("其余被拒（不存在重复归还）",
          counts["rejected"] == THREADS - 1 and counts["error"] == 0)
    after = book_state(book)
    check("库存只 +1（没有被重复加）",
          after["available_copies"] == before["available_copies"] + 1,
          f"→ {before['available_copies']} → {after['available_copies']}")
    check("借阅已结束",
          db.query_value("SELECT active_flag FROM borrow_record WHERE borrow_id = %s",
                         (borrow_id,)) is None)
    check("拒绝原因说明不能重复归还",
          sum(1 for m in messages if "不能重复归还" in m) == THREADS - 1,
          f"→ {messages[:2]}")


def test_concurrent_renew(check):
    check.section("场景 4：同一借阅并发续借（上限 2 次）")
    book = make_book(4, total=3)
    reader = make_reader(22)
    borrow_id = create_active_borrow(reader["reader_id"], book)

    results = run_concurrent(
        THREADS,
        lambda i: borrow_service.renew_book(borrow_id, reader["user_id"]))
    counts, messages = tally(results)

    renew_count = db.query_value(
        "SELECT renew_count FROM borrow_record WHERE borrow_id = %s", (borrow_id,))
    check(f"成功次数等于上限 {settings.max_renew}",
          counts["ok"] == settings.max_renew, f"→ 成功 {counts['ok']}")
    check("续借次数没有超过上限",
          renew_count == settings.max_renew, f"→ renew_count={renew_count}")
    check("其余被拒且无异常", counts["error"] == 0, f"→ error {counts['error']}")
    check("应还日期顺延了对应次数",
          db.query_value(
              "SELECT DATEDIFF(due_date, borrow_date) FROM borrow_record "
              "WHERE borrow_id = %s", (borrow_id,))
          == settings.borrow_days * (settings.max_renew + 1),
          f"→ {db.query_value('SELECT DATEDIFF(due_date, borrow_date) FROM borrow_record WHERE borrow_id = %s', (borrow_id,))} 天")


def test_max_borrow_boundary(check):
    check.section("场景 5：只剩 1 个借阅名额时 8 个并发请求")
    # 这个场景最能体现 FOR UPDATE 的必要性：
    # 去掉行锁后，8 个线程都会读到「在借 4 < 上限 5」并全部放行，
    # 实测在借数会被推到 6 —— 因为借阅上限没有 CHECK 约束兜底，
    # 不像库存越界会被 ck_book_copies 拦住。
    reader = make_reader(23, max_borrow=5)
    # 先占满 4 个名额
    for i in range(4):
        held = make_book(30 + i, total=1)
        create_active_borrow(reader["reader_id"], held)
    targets = [make_book(40 + i, total=2) for i in range(THREADS)]

    results = run_concurrent(
        THREADS,
        lambda i: borrow_service.borrow_book(
            reader["reader_id"], targets[i], reader["user_id"]))
    counts, messages = tally(results)

    check("恰好 1 次成功（名额只剩 1）", counts["ok"] == 1, f"→ 成功 {counts['ok']}")
    check("其余被拒且无异常", counts["rejected"] == THREADS - 1 and counts["error"] == 0)
    active = db.query_value(
        "SELECT COUNT(*) FROM borrow_record WHERE reader_id = %s AND active_flag = 1",
        (reader["reader_id"],))
    check("在借数等于上限 5", active == 5, f"→ {active}")
    check("没有超出借阅上限", active <= 5)
    check("拒绝原因提到借阅上限",
          sum(1 for m in messages if "借阅上限" in m) == THREADS - 1,
          f"→ {messages[:2]}")


def test_http_concurrent(check):
    check.section("场景 6：HTTP 层并发（完整链路）")
    # 不用 with：避免每次进入上下文都跑 lifespan 把共享连接池关掉
    from fastapi.testclient import TestClient

    from app.main import app

    book = make_book(60, total=1)
    readers = [make_reader(60 + i) for i in range(THREADS)]
    clients = []
    try:
        for i, reader in enumerate(readers):
            client = TestClient(app, raise_server_exceptions=False)
            client.post("/login",
                        data={"username": f"{PREFIX}{60 + i:02d}",
                              "password": "reader123"},
                        follow_redirects=False)
            clients.append(client)

        barrier = threading.Barrier(THREADS)
        outcomes = [None] * THREADS

        def hit(i):
            barrier.wait()
            resp = clients[i].post(f"/books/{book}/borrow", follow_redirects=False)
            page = clients[i].get("/my", follow_redirects=False).text
            if "借阅成功" in page:
                outcomes[i] = ("ok", resp.status_code)
            elif "全部借出" in page:
                outcomes[i] = ("rejected", resp.status_code)
            else:
                outcomes[i] = ("unknown", resp.status_code)

        threads = [threading.Thread(target=hit, args=(i,), daemon=True)
                   for i in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=120)
        hung = sum(1 for t in threads if t.is_alive())

        ok = sum(1 for o in outcomes if o and o[0] == "ok")
        unknown = sum(1 for o in outcomes if o and o[0] == "unknown")
        check("没有线程卡死", hung == 0, f"→ {hung} 个未结束")
        check("HTTP 层也只有 1 人借到", ok == 1, f"→ 成功 {ok}")
        check("所有请求都是 303 回跳（表单语义）",
              all(o and o[1] == 303 for o in outcomes), f"→ {[o[1] for o in outcomes if o]}")
        check("没有判定不出的响应", unknown == 0, f"→ {unknown}")
        check("库存归零且不为负", book_state(book)["available_copies"] == 0,
              f"→ {book_state(book)['available_copies']}")
        check("只产生 1 条在借", active_count(book) == 1, f"→ {active_count(book)}")
    finally:
        for client in clients:
            try:
                client.close()
            except Exception:
                pass


def test_invariants(check):
    check.section("并发测试后的数据一致性")
    bad = db.query_value(
        "SELECT COUNT(*) FROM book b WHERE b.available_copies <> "
        "b.total_copies - (SELECT COUNT(*) FROM borrow_record r "
        "                  WHERE r.book_id = b.book_id AND r.active_flag = 1)")
    check("全库库存守恒", bad == 0, f"→ 不守恒 {bad} 本")
    negative = db.query_value(
        "SELECT COUNT(*) FROM book WHERE available_copies < 0")
    check("没有负库存", negative == 0, f"→ {negative} 本")
    over = db.query_value(
        "SELECT COUNT(*) FROM reader r WHERE (SELECT COUNT(*) FROM borrow_record b "
        "WHERE b.reader_id = r.reader_id AND b.active_flag = 1) > r.max_borrow")
    check("没有读者超出上限", over == 0, f"→ {over} 位")
    dup = db.query_value(
        "SELECT COUNT(*) FROM (SELECT reader_id, book_id, COUNT(*) AS n "
        "FROM borrow_record WHERE active_flag = 1 "
        "GROUP BY reader_id, book_id HAVING n > 1) t")
    check("没有同书同读者的重复在借", dup == 0, f"→ {dup} 组")


def main():
    check = Checker()
    cleanup()
    try:
        print(f"连接池大小 {settings.db_pool_size}，并发线程数 {THREADS}")
        print(f"借阅规则：{settings.borrow_days} 天 / 最多续借 {settings.max_renew} 次")
        test_last_copy(check)
        test_same_reader_same_book(check)
        test_concurrent_return(check)
        test_concurrent_renew(check)
        test_max_borrow_boundary(check)
        test_http_concurrent(check)
        test_invariants(check)
    finally:
        cleanup()
        print("\n测试数据已清理")
    return check.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
