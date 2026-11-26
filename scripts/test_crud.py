"""图书 / 作者 / 类别 CRUD 与向量自动同步的回归验证。

用 TestClient 直接打 HTTP 接口，不绕过路由层，验证的是真实行为：
权限、校验、事务、向量联动、删除保护、库存不变量。

运行：.venv\\Scripts\\python.exe scripts\\test_crud.py
"""

import logging
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

logging.disable(logging.INFO)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from fastapi.testclient import TestClient  # noqa: E402

from app import db  # noqa: E402
from app.config import settings  # noqa: E402
from app.main import app  # noqa: E402
from app.services import book_service, embedding_service, search_service  # noqa: E402

PREFIX = "ZZ测试"
ISBN_A = "9787000000123"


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
    """抓取所有 Bootstrap alert 的纯文本正文。"""
    out = []
    for block in re.findall(r'<div class="alert[^"]*"[^>]*>(.*?)</div>', html, re.S):
        text = re.sub(r"<[^>]+>", " ", block)
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            out.append(text)
    return out


def score_of(query, book_id):
    vec = embedding_service.query_vector_literal(query)
    row = db.query_all(
        "SELECT ROUND(1 - Cosine_distance(e.embedding, %(v)s), 4) AS s "
        "FROM book_embedding e WHERE e.book_id = %(b)s",
        {"v": vec, "b": book_id},
    )
    return float(row[0]["s"]) if row else None


def search_titles(query, limit=200):
    return [b["title"] for b in search_service.semantic_search(query, limit=limit)["books"]]


def cleanup():
    with db.transaction() as cur:
        cur.execute(
            "DELETE FROM borrow_record WHERE book_id IN "
            "(SELECT book_id FROM book WHERE title LIKE %s)",
            (PREFIX + "%",),
        )
        cur.execute("DELETE FROM book WHERE title LIKE %s", (PREFIX + "%",))
        cur.execute("DELETE FROM author WHERE name LIKE %s", (PREFIX + "%",))
        cur.execute("DELETE FROM category WHERE name LIKE %s", (PREFIX + "%",))


def db_snapshot_book(book_id):
    return db.query_one(
        "SELECT total_copies, available_copies, status FROM book WHERE book_id = %s",
        (book_id,),
    )


def author_names(book_id):
    return [r["name"] for r in db.query_all(
        "SELECT a.name FROM book_author ba JOIN author a ON a.author_id = ba.author_id "
        "WHERE ba.book_id = %s ORDER BY ba.author_order", (book_id,))]


def stored_author_ids(book_id):
    return [r["author_id"] for r in db.query_all(
        "SELECT author_id FROM book_author WHERE book_id = %s ORDER BY author_order",
        (book_id,))]


def main():
    check = Checker()
    cleanup()

    with TestClient(app, raise_server_exceptions=False) as c:
        c.post("/login", data={"username": "admin", "password": "admin123"})
        c.get("/admin")                                       # 清掉登录提示

        check.section("页面可访问（管理员）")
        for path in [
            "/admin/books", "/admin/books/new", "/admin/books/1/edit",
            "/admin/authors", "/admin/authors/new", "/admin/authors/1/edit",
            "/admin/categories", "/admin/categories/new", "/admin/categories/1/edit",
        ]:
            check(f"GET {path}", c.get(path).status_code == 200)

        check.section("类别与作者的创建 / 重名保护")
        c.post("/admin/categories/new",
               data={"name": PREFIX + "分类", "description": "CRUD 测试"}, follow_redirects=False)
        cat = db.query_one("SELECT category_id FROM category WHERE name = %s",
                           (PREFIX + "分类",))
        check("类别创建", cat is not None)
        cat_id = cat["category_id"]

        c.post("/admin/authors/new",
               data={"name": PREFIX + "作者", "country": "中国"}, follow_redirects=False)
        au = db.query_one("SELECT author_id FROM author WHERE name = %s", (PREFIX + "作者",))
        check("作者创建", au is not None)
        au_id = au["author_id"]
        c.get("/admin/authors")

        c.post("/admin/authors/new", data={"name": PREFIX + "作者"}, follow_redirects=False)
        check("作者重名被拒", "已存在" in " ".join(flashes(c.get("/admin/authors").text)))
        c.post("/admin/categories/new", data={"name": PREFIX + "分类"}, follow_redirects=False)
        check("类别重名被拒", "已存在" in " ".join(flashes(c.get("/admin/categories").text)))

        check.section("入参校验")
        base = dict(title=PREFIX + "图书甲", publisher=PREFIX + "社", publish_year="2024",
                    category_id=str(cat_id), price="45.00", total_copies="2",
                    status="ON_SHELF", author_ids=str(au_id),
                    description="占位简介内容足够长以通过校验")
        cases = [
            ("ISBN 为空", dict(base, isbn=""), "ISBN 不能为空"),
            ("ISBN 含字母", dict(base, isbn="978abc000123"), "只能由数字组成"),
            ("ISBN 位数错", dict(base, isbn="12345"), "10 位或 13 位"),
            ("书名为空", dict(base, isbn="9787000000901", title="  "), "书名不能为空"),
            ("出版年过小", dict(base, isbn="9787000000902", publish_year="999"), "出版年不能小于 1000"),
            ("出版年非数字", dict(base, isbn="9787000000903", publish_year="abc"), "必须是整数"),
            ("定价为负", dict(base, isbn="9787000000904", price="-1"), "定价不能为负数"),
            ("总册数为 0", dict(base, isbn="9787000000905", total_copies="0"), "总册数不能小于 1"),
            ("状态非法", dict(base, isbn="9787000000906", status="XXX"), "状态只能是"),
            ("类别不存在", dict(base, isbn="9787000000907", category_id="999999"), "类别不存在"),
            ("无作者", dict(base, isbn="9787000000908", author_ids=""), "至少需要一位作者"),
            ("ISBN 已被占用", dict(base, isbn="9787536692930"), "已被图书"),
        ]
        for label, data, expect in cases:
            c.post("/admin/books/new", data=data, follow_redirects=False)
            msg = " ".join(flashes(c.get("/admin/books/new").text))
            check(label, expect in msg, f"→ {msg[:56]}")

        check.section("新增图书（含新作者 + 向量自动同步）")
        payload = dict(base, isbn="978-7-0000-0012-3", new_authors=PREFIX + "作者乙，" + PREFIX + "作者丙",
                       description="系统讲解量子计算、量子比特、量子纠缠与量子门电路及其在密码学中的应用。")
        started = time.time()
        c.post("/admin/books/new", data=payload, follow_redirects=False)
        cost = time.time() - started
        book = db.query_one("SELECT * FROM book WHERE isbn = %s", (ISBN_A,))
        check("图书已创建", book is not None, f"耗时 {cost:.1f}s（含向量编码）")
        book_id = book["book_id"]
        check("连字符 ISBN 已归一化", book["isbn"] == ISBN_A)
        check("向量已自动生成",
              db.query_value("SELECT COUNT(*) FROM book_embedding WHERE book_id = %s",
                             (book_id,)) == 1)
        check("available = total = 2",
              (book["total_copies"], book["available_copies"]) == (2, 2))
        names = [r["name"] for r in db.query_all(
            "SELECT a.name FROM book_author x JOIN author a ON a.author_id = x.author_id "
            "WHERE x.book_id = %s ORDER BY x.author_order", (book_id,))]
        check("三位作者按序关联", names == [PREFIX + "作者", PREFIX + "作者乙", PREFIX + "作者丙"],
              f"→ {names}")
        check("新增后提示向量已算",
              "语义向量已重新计算" in " ".join(flashes(c.get(f"/admin/books/{book_id}/edit").text)))

        check.section("简介驱动语义变化（核心演示）")
        lit_desc = "以明清世情小说为对象，考据红楼梦人物关系与叙事结构，讨论章回体小说叙述视角。"
        q_quant = "量子计算与量子比特"
        q_lit = "红楼梦章回体小说叙述视角"
        before_q = score_of(q_quant, book_id)
        before_l = score_of(q_lit, book_id)
        print(f"    改前：量子 {before_q} / 文学 {before_l}")
        check("改前：量子查询过阈值", before_q >= settings.semantic_threshold)
        check("改前：文学查询未过阈值", before_l < settings.semantic_threshold)

        c.post(f"/admin/books/{book_id}/edit",
               data=dict(payload, description=lit_desc), follow_redirects=False)
        after_q = score_of(q_quant, book_id)
        after_l = score_of(q_lit, book_id)
        print(f"    改后：量子 {after_q} / 文学 {after_l}")
        check("改后：量子查询跌破阈值", after_q < settings.semantic_threshold,
              f"{before_q}→{after_q}")
        check("改后：文学查询升过阈值", after_l >= settings.semantic_threshold,
              f"{before_l}→{after_l}")
        check("检索结果随之变化", PREFIX + "图书甲" in search_titles(q_lit))
        msg = " ".join(flashes(c.get(f"/admin/books/{book_id}/edit").text))
        check("界面提示简介变更已重建向量", "简介已变更并重建向量" in msg)

        check.section("内容未变不重算")
        c.post(f"/admin/books/{book_id}/edit", data=dict(payload, description=lit_desc),
               follow_redirects=False)
        check("提示无需重算",
              "无需重算" in " ".join(flashes(c.get(f"/admin/books/{book_id}/edit").text)))

        check.section("多选作者与署名顺序（回归）")
        # 回归 1：Starlette FormData.get() 对多选字段只返回第一个值，
        #         必须用 getlist，否则多选作者会被静默丢成一位。
        # 回归 2：<select multiple> 按 DOM 顺序提交，选项必须让已选作者
        #         按署名顺序排在前面，否则任何一次无关保存都会打乱 author_order。
        order_payload = dict(
            base, isbn="9787000000777", title=PREFIX + "顺序书",
            author_ids=[str(au_id)], new_authors=PREFIX + "乙、" + PREFIX + "甲",
            description="用于验证多选作者与署名顺序在多次保存后保持一致。",
        )
        c.post("/admin/books/new", data=order_payload, follow_redirects=False)
        order_book = db.query_one("SELECT book_id FROM book WHERE isbn = '9787000000777'")
        order_id = order_book["book_id"]
        check("新增时作者顺序为输入顺序",
              author_names(order_id) == [PREFIX + "作者", PREFIX + "乙", PREFIX + "甲"],
              f"→ {author_names(order_id)}")

        page_html = c.get(f"/admin/books/{order_id}/edit").text
        select_html = re.search(
            r'<select[^>]*name="author_ids"[^>]*>(.*?)</select>', page_html, re.S).group(1)
        dom_order = re.findall(r'<option value="(\d+)"\s*selected', select_html)
        check("已选作者在 DOM 中按署名顺序排列",
              dom_order == [str(i) for i in stored_author_ids(order_id)],
              f"→ DOM {dom_order} vs DB {stored_author_ids(order_id)}")

        # 模拟只改定价、原样提交多选作者
        c.post(f"/admin/books/{order_id}/edit",
               data=dict(order_payload, price="12.00", author_ids=dom_order,
                         new_authors=""),
               follow_redirects=False)
        check("无关修改后顺序不变（多选未丢作者）",
              author_names(order_id) == [PREFIX + "作者", PREFIX + "乙", PREFIX + "甲"],
              f"→ {author_names(order_id)}")
        with db.transaction() as cur:
            cur.execute("DELETE FROM book WHERE book_id = %s", (order_id,))

        check.section("上下架过滤")
        c.post(f"/admin/books/{book_id}/status", data={"status": "OFF_SHELF"},
               follow_redirects=False)
        check("已下架", db_snapshot_book(book_id)["status"] == "OFF_SHELF")
        check("文案无重复「已」",
              "已下架" in " ".join(flashes(c.get("/admin/books").text)))
        check("下架后语义检索不到", PREFIX + "图书甲" not in search_titles(q_lit))
        check("下架后读者列表看不到",
              book_service.list_books(keyword=PREFIX + "图书甲")["total"] == 0)
        check("后台按状态仍可查",
              book_service.admin_list_books(keyword=PREFIX + "图书甲",
                                           status="OFF_SHELF")["total"] == 1)
        c.post(f"/admin/books/{book_id}/status", data={"status": "ON_SHELF"},
               follow_redirects=False)
        check("上架后重新可检索", PREFIX + "图书甲" in search_titles(q_lit))
        c.get("/admin/books")

        check.section("总册数调整")
        c.post(f"/admin/books/{book_id}/edit",
               data=dict(payload, total_copies="4", description=lit_desc), follow_redirects=False)
        snap = db_snapshot_book(book_id)
        check("增册同步可借数", (snap["total_copies"], snap["available_copies"]) == (4, 4),
              f"→ {dict(snap)}")

        # 造 2 条在借（借给两个不同读者，避免触发 uk_active 冲突）
        readers = db.query_all(
            "SELECT reader_id FROM reader WHERE status = 'NORMAL' "
            "AND expire_date >= CURDATE() ORDER BY reader_id LIMIT 2")
        with db.transaction() as cur:
            for r in readers:
                cur.execute(
                    "INSERT INTO borrow_record (reader_id, book_id, borrow_date, due_date, "
                    "status, active_flag) VALUES (%s, %s, CURDATE(), "
                    "DATE_ADD(CURDATE(), INTERVAL 30 DAY), 'BORROWED', 1)",
                    (r["reader_id"], book_id))
            cur.execute("UPDATE book SET available_copies = 2 WHERE book_id = %s", (book_id,))
        c.get("/admin/books")
        c.post(f"/admin/books/{book_id}/edit",
               data=dict(payload, total_copies="1", description=lit_desc), follow_redirects=False)
        msg = " ".join(flashes(c.get(f"/admin/books/{book_id}/edit").text))
        check("总册数低于在借被拒", "有 2 册在借" in msg, f"→ {msg[:60]}")
        snap = db_snapshot_book(book_id)
        check("被拒后库存未变", snap["total_copies"] == 4,
              f"→ total={snap['total_copies']} available={snap['available_copies']}")
        with db.transaction() as cur:
            cur.execute("DELETE FROM borrow_record WHERE book_id = %s", (book_id,))
            cur.execute("UPDATE book SET available_copies = total_copies WHERE book_id = %s",
                        (book_id,))

        check.section("删除保护")
        c.get("/admin/authors")
        c.post("/admin/authors/1/delete", follow_redirects=False)
        msg = " ".join(flashes(c.get("/admin/authors").text))
        check("被引用作者拒绝删除",
              db.query_value("SELECT COUNT(*) FROM author WHERE author_id = 1") == 1
              and "不能删除" in msg, f"→ {msg[:56]}")
        c.get("/admin/categories")
        c.post("/admin/categories/1/delete", follow_redirects=False)
        msg = " ".join(flashes(c.get("/admin/categories").text))
        check("被引用类别拒绝删除",
              db.query_value("SELECT COUNT(*) FROM category WHERE category_id = 1") == 1
              and "不能删除" in msg, f"→ {msg[:56]}")

        with db.transaction() as cur:
            cur.execute(
                "INSERT INTO book (isbn, title, publisher, publish_year, category_id, "
                "description, total_copies, available_copies) "
                "VALUES ('9787000000456', %s, %s, 2024, %s, '历史保护测试', 1, 1)",
                (PREFIX + "图书乙", PREFIX + "社", cat_id))
            book_b = cur.lastrowid
            cur.execute(
                "INSERT INTO borrow_record (reader_id, book_id, borrow_date, due_date, "
                "return_date, status) VALUES (1, %s, '2026-01-01', '2026-01-31', "
                "'2026-01-20', 'RETURNED')", (book_b,))
        c.get("/admin/books")
        c.post(f"/admin/books/{book_b}/delete", follow_redirects=False)
        msg = " ".join(flashes(c.get("/admin/books").text))
        check("有借阅历史拒绝删除",
              db.query_value("SELECT COUNT(*) FROM book WHERE book_id = %s", (book_b,)) == 1
              and "借阅历史" in msg, f"→ {msg[:56]}")

        c.post(f"/admin/books/{book_id}/delete", follow_redirects=False)
        check("无历史图书可删除",
              db.query_value("SELECT COUNT(*) FROM book WHERE book_id = %s", (book_id,)) == 0)
        check("向量随删除级联清理",
              db.query_value("SELECT COUNT(*) FROM book_embedding WHERE book_id = %s",
                             (book_id,)) == 0)
        check("作者关联随删除级联清理",
              db.query_value("SELECT COUNT(*) FROM book_author WHERE book_id = %s",
                             (book_id,)) == 0)

        c.post(f"/admin/authors/{au_id}/delete", follow_redirects=False)
        check("无引用作者可删除",
              db.query_value("SELECT COUNT(*) FROM author WHERE author_id = %s",
                             (au_id,)) == 0)
        c.post(f"/admin/categories/{cat_id}/delete", follow_redirects=False)
        check("有图书的类别仍拒绝删除",
              db.query_value("SELECT COUNT(*) FROM category WHERE category_id = %s",
                             (cat_id,)) == 1)

        check.section("权限：读者不能进入维护页")
        c.post("/logout", follow_redirects=False)
        c.post("/login", data={"username": "reader01", "password": "reader123"},
               follow_redirects=False)
        for path in ["/admin/books", "/admin/books/new", "/admin/authors",
                     "/admin/categories"]:
            check(f"读者访问 {path} 被拒", c.get(path).status_code == 403)
        c.post("/admin/books/1/status", data={"status": "OFF_SHELF"}, follow_redirects=False)
        check("读者无法改动图书状态",
              db.query_value("SELECT status FROM book WHERE book_id = 1") == "ON_SHELF")

        check.section("数据一致性")
        bad = db.query_value(
            "SELECT COUNT(*) FROM book b WHERE b.available_copies <> "
            "b.total_copies - (SELECT COUNT(*) FROM borrow_record r "
            "                  WHERE r.book_id = b.book_id AND r.active_flag = 1)")
        check("全库库存守恒", bad == 0, f"不守恒 {bad} 本")
        orphan = db.query_value(
            "SELECT COUNT(*) FROM book_embedding e "
            "LEFT JOIN book b ON b.book_id = e.book_id WHERE b.book_id IS NULL")
        check("无孤儿向量", orphan == 0, f"孤儿 {orphan} 条")

    cleanup()
    print("\n测试数据已清理")
    return check.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
