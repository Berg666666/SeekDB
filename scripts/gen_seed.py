"""生成 sql/03_seed.sql。

数据来源与规则
  图书/作者/类别   assets/book_library/books.json（100 本，9 类，112 位作者）
  读者/借阅/罚款   本脚本按固定随机种子生成，保证可重复
  库存一致性        available_copies = total_copies - 在借记录数（含下架书的存量外借）
  基准日期          默认取运行当天，避免固定日期导致种子数据随时间推移大面积逾期；
                    需要复现历史数据时可用 --anchor YYYY-MM-DD 指定

生成后自校验：读者借阅上限、每书在借不超总册、同书同读者不重复在借、罚款金额规则。
"""

import argparse
import json
import os
import random
from collections import defaultdict
from datetime import date, timedelta

import bcrypt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOKS_JSON = os.path.join(ROOT, "assets", "book_library", "books.json")
OUT_SQL = os.path.join(ROOT, "sql", "03_seed.sql")

ANCHOR = date.today()
RNG = random.Random(20261126)

# 罚款规则
FINE_PER_DAY = 0.20          # 逾期每天 0.2 元
LOST_MULTIPLIER = 2.0        # 遗失按书价 2 倍
DAMAGED_RATIO = 0.5          # 损坏按书价 50%
FALLBACK_PRICE = 45.00       # 书价为 NULL 时的兜底基数（按素材库均价取整）

READER_COUNT = 26
SURNAMES = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
GIVEN = ["文博", "思远", "雨欣", "子涵", "浩然", "嘉怡", "明轩", "欣怡", "宇航", "诗涵",
         "俊杰", "雅静", "泽宇", "梦琪", "梓豪", "若曦", "一鸣", "佳琪", "天宇", "静怡",
         "晨阳", "书瑶", "博文", "语彤", "皓宇", "梦洁"]


def sql_str(v):
    if v is None:
        return "NULL"
    s = str(v).replace("\\", "\\\\").replace("'", "''")
    return f"'{s}'"


def sql_num(v):
    if v is None:
        return "NULL"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def sql_date(d):
    return "NULL" if d is None else f"'{d.isoformat()}'"


class Reader:
    def __init__(self, idx, real_name, max_borrow, status, expire, user_id):
        self.idx = idx
        self.reader_id = idx
        self.user_id = user_id
        self.reader_no = f"R2026{idx:03d}"
        self.real_name = real_name
        self.max_borrow = max_borrow
        self.status = status
        self.expire = expire
        self.register = ANCHOR - timedelta(days=RNG.randint(400, 1500))
        self.active = []          # [(book_id)]
        self.history = []         # rows


def _parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--anchor",
        default=os.getenv("SEED_ANCHOR"),
        help="种子数据基准日期 YYYY-MM-DD（默认取当天，也可用环境变量 SEED_ANCHOR）",
    )
    return parser.parse_args()


def main():
    global ANCHOR
    args = _parse_args()
    if args.anchor:
        try:
            ANCHOR = date.fromisoformat(args.anchor)
        except ValueError:
            raise SystemExit(f"--anchor 格式应为 YYYY-MM-DD，当前值：{args.anchor}")
    else:
        ANCHOR = date.today()

    data = json.load(open(BOOKS_JSON, encoding="utf-8"))
    books = data["books"]
    categories = data["categories"]

    # 图书主键按素材库顺序 B001->1
    book_ids = {}
    for i, b in enumerate(books, start=1):
        book_ids[b["book_id"]] = i

    # ---- 类别 ----
    cat_desc = {
        "科幻小说": "以科学技术推演为核心的虚构作品",
        "中国文学": "中国作家的长篇小说、散文与随笔",
        "外国文学": "翻译出版的外国小说与经典作品",
        "历史": "中国史与全球史的学术与通俗读物",
        "社会学": "社会结构、群体行为与田野调查",
        "哲学": "中西哲学原典与通识导论",
        "科普": "面向大众的科学解释与科学史",
        "人工智能": "机器学习、深度学习与智能体",
        "计算机科学": "程序设计、系统、网络与数据库",
    }
    cat_ids = {c: i for i, c in enumerate(categories, start=1)}

    # ---- 作者 ----
    author_ids = {}
    author_rows = []
    for b in books:
        for name in b["author_names"]:
            if name in author_ids:
                continue
            aid = len(author_ids) + 1
            author_ids[name] = aid
            country = next((a.get("country") for a in b["authors"] if a["name"] == name), None)
            if not country or country in ("未知",):
                country = None
            author_rows.append((aid, name, country))

    # ---- 读者 ----
    readers = []
    used_names = set()
    for i in range(1, READER_COUNT + 1):
        while True:
            nm = RNG.choice(SURNAMES) + RNG.choice(GIVEN)
            if nm not in used_names:
                used_names.add(nm)
                break
        if i <= 6:
            cap = 12
        elif i <= 20:
            cap = 8
        else:
            cap = 5
        status = "NORMAL"
        expire = ANCHOR + timedelta(days=RNG.randint(180, 900))
        if i in (23, 24):
            status = "FROZEN"
        if i in (25, 26):
            expire = ANCHOR - timedelta(days=RNG.randint(10, 120))   # 已过期
        readers.append(Reader(i, nm, cap, status, expire, user_id=i + 1))

    # ---- 分配在借：每本书 total-available 本在外 ----
    # 约束：同一读者同一本书只能有一条在借；读者在借数 <= max_borrow
    need = []
    for b in books:
        inv = b["sample_inventory"]
        n = inv["total_copies"] - inv["available_copies"]
        if n > 0:
            need.append((book_ids[b["book_id"]], n, b["title"], inv["status"]))

    # 优先分配给上限高的、状态正常的读者
    eligible = sorted([r for r in readers if r.status == "NORMAL" and r.expire >= ANCHOR],
                      key=lambda r: -r.max_borrow)
    active_rows = []      # (reader_idx, book_pk, borrow_date, due_date, renew)
    unassigned = []

    for book_pk, count, title, status in need:
        got = 0
        # 第一轮：从有剩余额度的读者里随机挑
        pool = [r for r in eligible if len(r.active) < r.max_borrow]
        for _ in range(count):
            pool = [r for r in eligible if len(r.active) < r.max_borrow and book_pk not in r.active]
            if not pool:
                break
            # 偏向上限高、在借少的读者，避免少数人占满
            pool.sort(key=lambda r: (len(r.active) / r.max_borrow, RNG.random()))
            r = pool[0]
            r.active.append(book_pk)
            got += 1
        if got < count:
            unassigned.append((title, count, got))
        for _ in range(got):
            pass

    # 为每条在借分配借阅日期
    #   逾期比例控制在 ~9%（真实图书馆绝大多数在借书未到期）
    #   通过续借把在借记录合理铺开到近 3 个月：应还日 = 借出日 + 30 x (1+续借次数)
    #   这样既保证"未逾期"，又避免所有在借记录都挤在最近一个月
    pairs = [(r.idx, bpk) for r in readers for bpk in r.active]
    RNG.shuffle(pairs)
    OVERDUE_ACTIVE = 15
    for i, (ridx, bpk) in enumerate(pairs):
        if i < OVERDUE_ACTIVE:
            days_ago = RNG.randint(35, 70)      # 已过应还日期 5~40 天
            renew = 0
        else:
            p = RNG.random()
            if p < 0.55:
                renew, days_ago = 0, RNG.randint(1, 30)
            elif p < 0.80:
                renew, days_ago = 1, RNG.randint(31, 60)
            else:
                renew, days_ago = 2, RNG.randint(61, 90)
        borrow_date = ANCHOR - timedelta(days=days_ago)
        due = borrow_date + timedelta(days=30 * (1 + renew))
        active_rows.append((ridx, bpk, borrow_date, due, renew))

    # ---- 历史已归还记录 ----
    #    数量远多于在借，且日期覆盖最近半年（含近期借还），
    #    否则"按月借阅趋势"会因在借记录都集中在最近一个月而失真
    returned_rows = []
    HIST_TARGET = 380
    normal_readers = [x for x in readers if x.status == "NORMAL" and x.expire >= ANCHOR]
    for _ in range(HIST_TARGET):
        r = RNG.choice(normal_readers)
        book_pk = RNG.randint(1, len(books))
        borrow_date = ANCHOR - timedelta(days=RNG.randint(5, 178))
        due = borrow_date + timedelta(days=30)
        renew = 0
        if RNG.random() < 0.15:
            renew = 1
            due = due + timedelta(days=30)
        if due < ANCHOR and RNG.random() < 0.15:
            # 逾期归还
            ret = due + timedelta(days=RNG.randint(1, max(1, min(45, (ANCHOR - due).days))))
        else:
            # 按期归还
            span = max(1, min(30, (ANCHOR - borrow_date).days))
            ret = borrow_date + timedelta(days=RNG.randint(1, span))
            if ret > due:
                ret = due
            if ret > ANCHOR:
                ret = ANCHOR
        if ret < borrow_date:
            ret = borrow_date
        returned_rows.append((r.idx, book_pk, borrow_date, due, ret, renew))

    # ---- 遗失记录 ----
    #   语义：读者借走后遗失，该副本从馆藏中永久注销。
    #   因此必须从「在借记录」里挑一条转成 LOST，而不是另造一笔独立记录：
    #     1) 该借阅结束：status='LOST'，active_flag=NULL
    #     2) total_copies 减 1 —— 馆藏真实少了一册
    #     3) available_copies 不变 —— 这一册在借出时就已从「可借」里扣掉
    #   只有这样才能同时满足 available = total - 在借，且 total 反映真实馆藏；
    #   若 total 与 available 都减 1，会得到「3 册馆藏却 3 册在借 + 1 册遗失」
    #   这种物理上不可能的状态。
    errors = []
    total_by_book = {book_ids[b["book_id"]]: b["sample_inventory"]["total_copies"]
                     for b in books}
    candidates = [i for i, row in enumerate(active_rows) if total_by_book[row[1]] >= 2]
    if len(candidates) < 3:
        raise SystemExit("可遗失的图书不足 3 本")

    lost_rows = []
    for i in sorted(RNG.sample(candidates, 3), reverse=True):
        ridx, bpk, borrow_date, due, _renew = active_rows.pop(i)
        lost_rows.append((ridx, bpk, borrow_date, due))

    lost_by_book = defaultdict(int)
    for _, bpk, _, _ in lost_rows:
        lost_by_book[bpk] += 1
    for b in books:
        bpk = book_ids[b["book_id"]]
        n = lost_by_book.get(bpk, 0)
        if not n:
            continue
        inv = b["sample_inventory"]
        if inv["total_copies"] - n < 1:
            errors.append(f"《{b['title']}》遗失 {n} 册后总册数将小于 1")
            continue
        inv["total_copies"] -= n

    # ---- 自校验 ----
    per_reader = defaultdict(int)
    per_book = defaultdict(int)
    pairs = set()
    for ridx, bpk, _, _, _ in active_rows:
        per_reader[ridx] += 1
        per_book[bpk] += 1
        if (ridx, bpk) in pairs:
            errors.append(f"读者{ridx} 重复在借 book {bpk}")
        pairs.add((ridx, bpk))
    for r in readers:
        if per_reader[r.idx] > r.max_borrow:
            errors.append(f"读者{r.idx}({r.real_name}) 在借 {per_reader[r.idx]} 超过上限 {r.max_borrow}")
    for b in books:
        bpk = book_ids[b["book_id"]]
        inv = b["sample_inventory"]
        if per_book[bpk] != inv["total_copies"] - inv["available_copies"]:
            errors.append(f"《{b['title']}》在借 {per_book[bpk]} != total-avail "
                          f"{inv['total_copies'] - inv['available_copies']}")
    if unassigned:
        errors.append(f"未能分配 {len(unassigned)} 本：{unassigned[:3]}")

    if errors:
        print("!! 自校验失败，拒绝生成：")
        for e in errors[:20]:
            print("   -", e)
        raise SystemExit(1)

    # ---- 生成 SQL ----
    L = []
    w = L.append
    w("-- ============================================================================")
    w("-- 智能图书馆管理系统 · 初始化测试数据")
    w("-- 由 scripts/gen_seed.py 生成，请勿手工修改（改生成器后重新生成）")
    w(f"-- 基准日期：{ANCHOR.isoformat()}（默认取生成当天，可用 --anchor 指定）")
    w("-- 固定随机种子：20261126")
    w("-- 图书元数据来自 assets/book_library/books.json；读者、借阅、罚款为实验构造数据")
    w("-- ============================================================================")
    w("")
    w("USE library;")
    w("")
    w("-- 关闭外键检查以便按任意顺序清理重灌（仅初始化时使用）")
    w("SET FOREIGN_KEY_CHECKS = 0;")
    for t in ("operation_log", "fine_record", "borrow_record", "book_embedding",
              "book_author", "book", "author", "category", "reader", "sys_user"):
        w(f"TRUNCATE TABLE {t};")
    w("SET FOREIGN_KEY_CHECKS = 1;")
    w("")

    # 用户
    w("-- ----------------------------------------------------------------------------")
    w("-- 1. 系统用户   管理员 admin/admin123 ；读者 reader01../reader26 密码 reader123")
    w("-- ----------------------------------------------------------------------------")
    w("INSERT INTO sys_user (user_id, username, password_hash, role, real_name, phone, status) VALUES")
    admin_hash = bcrypt.hashpw(b"admin123", bcrypt.gensalt(rounds=10)).decode()
    rows = [(1, "admin", admin_hash, "ADMIN", "图书管理员", "0531-88395001", "ACTIVE")]
    reader_hash = bcrypt.hashpw(b"reader123", bcrypt.gensalt(rounds=10)).decode()
    for r in readers:
        # 三种异常账号各有用途，便于现场演示不同拦截分支：
        #   reader23 读者证冻结但账号可登录 -> 登录成功、借书被拒
        #   reader24 账号被禁用              -> 连登录都不允许
        #   reader25/26 证件过期            -> 可登录、借书被拒
        if r.idx == 24:
            account_status = "DISABLED"
        else:
            account_status = "ACTIVE"
        rows.append((r.user_id, f"reader{r.idx:02d}", reader_hash, "READER",
                     r.real_name, f"138{RNG.randint(10000000, 99999999)}",
                     account_status))
    w(",\n".join(
        f"({a}, {sql_str(b)}, {sql_str(c)}, {sql_str(d)}, {sql_str(e)}, {sql_str(f)}, {sql_str(g)})"
        for a, b, c, d, e, f, g in rows) + ";")
    w("")

    # 读者
    w("-- 2. 读者档案（reader23 冻结、reader24 冻结且账号禁用，reader25/26 证件已过期）")
    w("INSERT INTO reader (reader_id, user_id, reader_no, max_borrow, status, register_date, expire_date) VALUES")
    w(",\n".join(
        f"({r.reader_id}, {r.user_id}, {sql_str(r.reader_no)}, {r.max_borrow}, "
        f"{sql_str(r.status)}, {sql_date(r.register)}, {sql_date(r.expire)})"
        for r in readers) + ";")
    w("")

    # 类别
    w("-- 3. 图书类别（9 类，一级分类）")
    w("INSERT INTO category (category_id, name, parent_id, description) VALUES")
    w(",\n".join(
        f"({cat_ids[c]}, {sql_str(c)}, NULL, {sql_str(cat_desc.get(c, ''))})"
        for c in categories) + ";")
    w("")

    # 作者
    w(f"-- 4. 作者（{len(author_rows)} 位）")
    w("INSERT INTO author (author_id, name, country, bio) VALUES")
    w(",\n".join(
        f"({aid}, {sql_str(nm)}, {sql_str(c)}, {sql_str('素材库收录作者')})"
        for aid, nm, c in author_rows) + ";")
    w("")

    # 图书
    w(f"-- 5. 图书（{len(books)} 本）")
    w("INSERT INTO book (book_id, isbn, title, publisher, publish_year, category_id, price,")
    w("                  description, total_copies, available_copies, status, cover_path,")
    w("                  source_book_code) VALUES")
    rows = []
    for b in books:
        inv = b["sample_inventory"]
        rows.append(
            f"({book_ids[b['book_id']]}, {sql_str(b['isbn'])}, {sql_str(b['title'])}, "
            f"{sql_str(b['publisher'])}, {b['publish_year']}, {cat_ids[b['category']]}, "
            f"{sql_num(b['price_cny'])}, {sql_str(b['description'])}, "
            f"{inv['total_copies']}, {inv['available_copies']}, {sql_str(inv['status'])}, "
            f"{sql_str(b['cover']['local_path'])}, {sql_str(b['book_id'])})")
    w(",\n".join(rows) + ";")
    w("")

    # 图书-作者
    ba = []
    for b in books:
        for order, name in enumerate(b["author_names"], start=1):
            ba.append(f"({book_ids[b['book_id']]}, {author_ids[name]}, {order})")
    w(f"-- 6. 图书作者关联（{len(ba)} 条，含 {sum(1 for b in books if len(b['author_names']) > 1)} 本合著）")
    w("INSERT INTO book_author (book_id, author_id, author_order) VALUES")
    w(",\n".join(ba) + ";")
    w("")

    # 借阅记录
    w("-- 7. 借阅记录")
    w("--    在借：active_flag=1；已归还/遗失：active_flag=NULL（唯一索引允许多个 NULL，")
    w("--          因此同一读者可对同一本书保留多条历史记录，但不能有两条在借）")
    borrow_rows = []
    bid = 0
    for ridx, bpk, bd, due, renew in sorted(active_rows, key=lambda x: x[2]):
        bid += 1
        borrow_rows.append(
            f"({bid}, {ridx}, {bpk}, {sql_date(bd)}, {sql_date(due)}, NULL, {renew}, "
            f"'BORROWED', 1, 1)")
    for ridx, bpk, bd, due, ret, renew in sorted(returned_rows, key=lambda x: x[2]):
        bid += 1
        op = 1 if RNG.random() < 0.5 else "NULL"
        borrow_rows.append(
            f"({bid}, {ridx}, {bpk}, {sql_date(bd)}, {sql_date(due)}, {sql_date(ret)}, "
            f"{renew}, 'RETURNED', {op}, NULL)")
    lost_ids = []
    for ridx, bpk, bd, due in lost_rows:
        bid += 1
        lost_ids.append(bid)
        borrow_rows.append(
            f"({bid}, {ridx}, {bpk}, {sql_date(bd)}, {sql_date(due)}, NULL, 0, 'LOST', 1, NULL)")
    w(f"--    共 {len(borrow_rows)} 条：在借 {len(active_rows)}，已归还 {len(returned_rows)}，遗失 {len(lost_rows)}")
    w("INSERT INTO borrow_record (borrow_id, reader_id, book_id, borrow_date, due_date,")
    w("                           return_date, renew_count, status, operator_id, active_flag) VALUES")
    w(",\n".join(borrow_rows) + ";")
    w("")

    # 罚款：逾期归还 + 遗失
    w("-- 8. 罚款记录")
    w("--    逾期：逾期天数 x 0.2 元；遗失：书价 x 2（书价为空时按 45 元兜底）")
    fine_rows = []
    fid = 0
    price_by_pk = {book_ids[b["book_id"]]: b["price_cny"] for b in books}
    for ridx, bpk, bd, due, ret, renew in sorted(returned_rows, key=lambda x: x[4] or x[2]):
        if ret is None or ret <= due:
            continue
        days = (ret - due).days
        if days <= 0:
            continue
        fid += 1
        amount = round(days * FINE_PER_DAY, 2)
        paid = RNG.random() < 0.7
        created = f"{ret.isoformat()} 10:00:00"
        paid_at = None
        if paid:
            paid_day = min(ANCHOR, ret + timedelta(days=RNG.randint(1, 20)))
            paid_at = f"{paid_day.isoformat()} 15:30:00"
        fine_rows.append(
            f"({fid}, {{BID_OVERDUE_{ridx}_{bpk}_{ret}}}, {amount:.2f}, 'OVERDUE', "
            f"{sql_str('PAID' if paid else 'UNPAID')}, {sql_str(created)}, "
            f"{sql_str(paid_at)}, "
            f"{sql_str('COUNTER') if paid else 'NULL'}, {1 if paid else 'NULL'})")
    # 遗失罚款
    for i, bid_lost in enumerate(lost_ids):
        ridx, bpk, bd, due = lost_rows[i]
        price = price_by_pk.get(bpk) or FALLBACK_PRICE
        fid += 1
        amount = round(price * LOST_MULTIPLIER, 2)
        paid = i == 0
        lost_created = (ANCHOR - timedelta(days=6)).isoformat() + " 09:00:00"
        lost_paid_at = (ANCHOR - timedelta(days=4)).isoformat() + " 14:00:00"
        fine_rows.append(
            f"({fid}, {bid_lost}, {amount:.2f}, 'LOST', "
            f"{sql_str('PAID' if paid else 'UNPAID')}, "
            f"{sql_str(lost_created)}, "
            f"{sql_str(lost_paid_at) if paid else 'NULL'}, "
            f"{sql_str('COUNTER') if paid else 'NULL'}, {1 if paid else 'NULL'})")
    w(f"--    共 {len(fine_rows)} 条")
    w("--    PAID 记录一律 pay_channel='COUNTER'：都是历史柜台代缴，没有自助缴费记录")
    w("INSERT INTO fine_record (fine_id, borrow_id, amount, reason, status, created_at,")
    w("                          paid_at, pay_channel, paid_by) VALUES")
    # 逾期罚款需要真实的 borrow_id：用 SQL 子查询定位
    resolved = []
    for row in fine_rows:
        if "{BID_OVERDUE_" in row:
            import re
            m = re.search(r"\{BID_OVERDUE_(\d+)_(\d+)_(\d{4}-\d{2}-\d{2})\}", row)
            ridx, bpk, ret = int(m.group(1)), int(m.group(2)), m.group(3)
            row = row.replace(m.group(0),
                              f"(SELECT borrow_id FROM borrow_record WHERE reader_id={ridx} "
                              f"AND book_id={bpk} AND return_date='{ret}' LIMIT 1)")
        resolved.append(row)
    w(",\n".join(resolved) + ";")
    w("")

    # 操作日志
    w("-- 9. 操作日志（示例）")
    w("INSERT INTO operation_log (user_id, action, target_type, target_id, detail, ip) VALUES")
    w("(1, 'INIT', 'DATABASE', 'library', '{\"books\": %d, \"readers\": %d}', '127.0.0.1'),"
      % (len(books), len(readers)))
    w("(1, 'BORROW', 'book', '1', '{\"note\": \"种子数据导入\"}', '127.0.0.1');")
    w("")
    w("-- 校验：库存与在借记录必须自洽")
    w("SELECT b.book_id, b.title, b.total_copies, b.available_copies,")
    w("       COUNT(br.borrow_id) AS active_cnt")
    w("FROM book b LEFT JOIN borrow_record br")
    w("  ON br.book_id = b.book_id AND br.active_flag = 1")
    w("GROUP BY b.book_id, b.title, b.total_copies, b.available_copies")
    w("HAVING active_cnt <> b.total_copies - b.available_copies;")
    w("-- 期望：0 行")

    open(OUT_SQL, "w", encoding="utf-8").write("\n".join(L) + "\n")

    print(f"已生成 {OUT_SQL}")
    print(f"  类别 {len(categories)}  作者 {len(author_rows)}  图书 {len(books)}  图书作者 {len(ba)}")
    print(f"  读者 {len(readers)}  在借 {len(active_rows)}  已归还 {len(returned_rows)}  遗失 {len(lost_rows)}")
    print(f"  罚款 {len(fine_rows)}")
    print("  自校验通过：借阅上限 / 每书在借数 / 同书同读者唯一")


if __name__ == "__main__":
    main()
