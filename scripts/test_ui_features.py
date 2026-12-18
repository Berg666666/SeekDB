"""列表排序 / 筛选 / 作者作品库 / 出版社信息库 / 返回键的回归验证。

覆盖六项界面增强，重点验证「看不见的正确性」：
  1. 排序真的改变了结果顺序（不是只把表头画成可点）；
  2. 非法排序键/方向不会拼进 SQL，也不会 500（ORDER BY 只能用白名单）；
  3. 日志详情能被拆成分段标签，含空格的取值不被切碎；
  4. 读者在出版社页看不到下架图书（权限边界不因新增页面而松掉）；
  5. 返回键只在有本站来源页时出现，避免死键。

运行：.venv\\Scripts\\python.exe scripts\\test_ui_features.py
"""

import logging
import os
import re
import sys
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

logging.disable(logging.INFO)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from fastapi.testclient import TestClient  # noqa: E402

from regress_common import CSRFClient  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402
from app.services import embedding_service, log_service  # noqa: E402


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


def borrow_ids(html):
    return [int(m) for m in re.findall(
        r'<td class="text-body-secondary small">(\d+)</td>', html)]


def money_values(html):
    return [float(x) for x in re.findall(r"¥([\d.]+)", html)]


def reader_names(html):
    return re.findall(r'<td class="small fw-semibold">([^<]+)</td>', html)


def main():
    check = Checker()

    with CSRFClient(app, raise_server_exceptions=False) as c:
        c.post("/login", data={"username": "admin", "password": "admin123"})

        # ------------------------------------------------------------------
        check.section("借阅管理：排序")
        expected = db.query_all(
            "SELECT borrow_id FROM v_borrow_summary "
            "ORDER BY active_flag DESC, due_date, borrow_id DESC LIMIT 25")
        got = borrow_ids(c.get("/admin/borrows").text)
        check("默认序 = 在借优先 + 应还日期",
              got == [r["borrow_id"] for r in expected], f"前 3 {got[:3]}")

        asc = borrow_ids(c.get("/admin/borrows?sort=id&dir=asc").text)
        check("按编号升序", asc == sorted(asc), f"前 3 {asc[:3]}")
        desc = borrow_ids(c.get("/admin/borrows?sort=id&dir=desc").text)
        check("按编号降序", desc == sorted(desc, reverse=True), f"前 3 {desc[:3]}")
        min_id = db.query_value("SELECT MIN(borrow_id) FROM borrow_record")
        max_id = db.query_value("SELECT MAX(borrow_id) FROM borrow_record")
        check("升序首页是最小号、降序首页是最大号",
              asc[0] == min_id and desc[0] == max_id,
              f"asc[0]={asc[0]} / max={max_id}")

        fines = money_values(c.get("/admin/borrows?sort=fine&dir=desc").text)
        check("按罚款降序单调不增",
              all(a >= b for a, b in zip(fines, fines[1:])), f"前 5 {fines[:5]}")

        p3 = borrow_ids(c.get("/admin/borrows?page=3").text)
        p1 = borrow_ids(c.get("/admin/borrows?page=1").text)
        check("翻页换了一页数据", bool(p3) and p3 != p1, f"第3页前 3 {p3[:3]}")

        # 排序键必须走白名单：乱传既不能报错，也不能拼进 SQL
        bogus = c.get("/admin/borrows?sort=;DROP TABLE book;--&dir=x")
        check("非法排序键不导致错误", bogus.status_code == 200, f"→ {bogus.status_code}")
        check("非法排序键回落为默认序",
              borrow_ids(bogus.text) == got)
        check("数据表仍存在",
              db.query_value("SELECT COUNT(*) FROM book", default=-1) > 0)

        # ------------------------------------------------------------------
        check.section("借阅管理：筛选与排序共存")
        html = c.get("/admin/borrows?status=ACTIVE&sort=fine&dir=desc").text
        check("筛选后仍按罚款排序",
              "sort=fine" in html and "dir=desc" in html)
        # 只看表格单元格，不能看整页——筛选下拉里本来就写着「已归还」这个选项
        check("筛选生效（列表里没有已归还行）",
              '<span class="badge text-bg-secondary">已归还</span>' not in html)

        # ------------------------------------------------------------------
        check.section("读者管理：排序")
        money_desc = money_values(c.get("/admin/readers?sort=fine&dir=desc").text)
        check("按未缴罚款降序单调不增",
              all(a >= b for a, b in zip(money_desc, money_desc[1:])),
              f"前 5 {money_desc[:5]}")
        names = reader_names(c.get("/admin/readers?sort=name&dir=asc").text)
        check("按姓名升序", names == sorted(names), f"前 3 {names[:3]}")
        names_desc = reader_names(c.get("/admin/readers?sort=name&dir=desc").text)
        check("按姓名降序", names_desc == sorted(names_desc, reverse=True),
              f"前 3 {names_desc[:3]}")

        # ------------------------------------------------------------------
        check.section("操作日志：排序与筛选")
        first = log_service.search(page=1, page_size=10)
        check("默认按时间倒序",
              first["rows"][0]["log_id"] >= first["rows"][-1]["log_id"])

        by_action = log_service.search(sort="action", dir="asc")
        acts = [r["action"] for r in by_action["rows"]]
        check("按动作升序", acts == sorted(acts), f"前 3 {acts[:3]}")

        grouped = log_service.search(group="借还")
        check("按分组筛选只出借还类",
              all(r["action"] in log_service.ACTION_GROUP["借还"]
                  for r in grouped["rows"]),
              f"{len(grouped['rows'])} 条")

        targeted = log_service.search(target_type="book")
        check("按对象类型筛选",
              all(r["target_type"] == "book" for r in targeted["rows"]),
              f"{len(targeted['rows'])} 条")

        day = db.query_value(
            "SELECT DATE(created_at) FROM operation_log ORDER BY log_id DESC LIMIT 1")
        dated = log_service.search(date_from=str(day), date_to=str(day))
        check("按日期区间筛选",
              all(str(r["created_at"]).startswith(str(day)) for r in dated["rows"]),
              f"{len(dated['rows'])} 条（{day}）")

        empty = log_service.search(date_from="2000-01-01", date_to="2000-01-02")
        check("无结果时返回空列表而非报错", empty["rows"] == [] and empty["total"] == 0)

        # 非法日期不能静默变成空结果：用户会以为「这几天真没有日志」。
        # 必须给出可读提示（实测原先 ?date_from=abc 返回 200 空列表）。
        from app.errors import BusinessError
        bad_dates = []
        for kw in [dict(date_from="abc"), dict(date_to="2026-13-45"),
                   dict(date_from="2026-12-01", date_to="2026-01-01")]:
            try:
                log_service.search(**kw)
                bad_dates.append(f"{kw} 未报错")
            except BusinessError as exc:
                if "日期" not in exc.message:
                    bad_dates.append(f"{kw} 提示不明确：{exc.message}")
        check("非法日期/倒序区间给出明确提示", not bad_dates, f"→ {bad_dates}")
        for query in ["date_from=abc", "date_to=2026-13-45",
                      "date_from=2026-12-01&date_to=2026-01-01"]:
            r = c.get(f"/admin/logs?{query}")
            check(f"日志页 ?{query} 提示而不是空列表",
                  r.status_code == 400 and "日期" in r.text,
                  f"→ {r.status_code}")

        # ------------------------------------------------------------------
        check.section("操作日志：对象与详情列的展示")
        page = log_service.search(page=1, page_size=30)
        check("动作已翻译为中文",
              all(r["action_label"] for r in page["rows"]),
              f"例 {page['rows'][0]['action']} → {page['rows'][0]['action_label']}")
        with_target = [r for r in page["rows"] if r["target_type"]]
        check("对象类型已翻译为中文",
              all(r["target_label"] != r["target_type"] for r in with_target),
              f"例 {with_target[0]['target_type']} → {with_target[0]['target_label']}"
              if with_target else "")

        pairs = log_service.parse_detail(
            "title=三体 total=4→6 available=3→5 delta=+3 reason=PURCHASE")
        check("详情拆成 5 段", len(pairs) == 5,
              f"{[p['key'] for p in pairs]}")
        check("枚举值已翻译",
              any(p["label"] == "新购入库" for p in pairs),
              f"{[p['label'] for p in pairs]}")
        json_pairs = log_service.parse_detail('{"books": 100, "readers": 26}')
        check("JSON 形式的详情也能拆开",
              [p["key"] for p in json_pairs] == ["books", "readers"],
              f"{[(p['key'], p['label']) for p in json_pairs]}")
        check("种子脚本的 INIT 已翻译",
              log_service.ACTION_LABEL.get("INIT") == "初始化数据")
        check("DATABASE 对象已翻译",
              log_service.TARGET_LABEL.get("DATABASE") == "数据库")
        spaced = log_service.parse_detail("title=The C Programming Language copies=3")
        check("取值含空格不被切碎",
              spaced[0]["value"] == "The C Programming Language",
              f"→ {spaced[0]['value']!r}")
        legacy = log_service.parse_detail("title=三体 total 4→6 delta=+3")
        check("旧格式不丢内容",
              len(legacy) >= 2 and "+3" in legacy[-1]["value"],
              f"{[(p['key'], p['value']) for p in legacy]}")
        check("空详情返回空列表", log_service.parse_detail(None) == [])

        log_html = c.get("/admin/logs").text
        check("页面出现详情键名", "class=\"detail-key\"" in log_html)
        book_links = re.findall(r'href="/books/(\d+)"', c.get("/admin/logs?target=book").text)
        check("图书类日志的对象可跳转", bool(book_links), f"例 #{book_links[:2]}")

        # 统计看板的「最近操作日志」与日志页共用 ui.log_cells 宏。
        # 实测曾出现看板仍显示 LOGIN / sys_user #1 的原始英文，而日志页已翻译——
        # 两处各写一遍必然分叉，所以这里锁死两边都要用同一套标签。
        dash = c.get("/admin").text
        dash_logs = dash.split("最近操作日志", 1)[-1]
        dash_body = "".join(re.findall(r"<tr>(.*?)</tr>", dash_logs, re.S)[1:])
        raw_actions = re.findall(
            r">\s*(LOGIN|LOGOUT|BORROW|RETURN|RENEW|PAY_FINE|STOCK_ADJUST)\s*<",
            dash_body)
        check("看板日志不再显示原始英文动作", not raw_actions,
              f"残留 {raw_actions[:3]}")
        raw_targets = re.findall(
            r">\s*(sys_user|borrow_record|book|reader|fine_record)\s+#", dash_body)
        check("看板日志对象类型已翻译", not raw_targets, f"残留 {raw_targets[:3]}")
        check("看板日志与日志页用同一渲染（detail-key）",
              'class="detail-key"' in dash_body or "—" in dash_body)

        # 动作常量与展示映射必须一一对应：新加一个动作却忘了配标签，
        # 日志页就会直接显示 READER_FROZEN 这种原始英文（实测出现过）。
        used = {r["action"] for r in db.query_all(
            "SELECT DISTINCT action FROM operation_log")}
        check("日志里出现的动作都有中文标签",
              used <= set(log_service.ACTION_LABEL),
              f"缺标签 {sorted(used - set(log_service.ACTION_LABEL))}")
        grouped_actions = {a for members in log_service.ACTION_GROUP.values()
                           for a in members}
        check("日志里出现的动作都能按分组筛到",
              used <= grouped_actions,
              f"未被分组 {sorted(used - grouped_actions)}")

        # ------------------------------------------------------------------
        check.section("框架级错误：给页面而不是裸 JSON")
        # 用户手输地址、点旧书签、或用 GET 打一个只剩 POST 的接口时，
        # 会看到一屏 JSON。这些都必须是 HTML 错误页。
        for method, path, want in [
            ("GET", "/no-such-page", 404),
            ("GET", "/logout-old", 404),
            ("PUT", "/login", 405),
            ("DELETE", "/books", 405),
        ]:
            r = c.request(method, path, follow_redirects=False)
            ctype = r.headers.get("content-type", "")
            check(f"{method} {path} 返回 {want} 且为 HTML",
                  r.status_code == want and "json" not in ctype,
                  f"→ {r.status_code} {ctype[:24]}")

        # 机器可读端点保持 JSON：健康检查与 OpenAPI 的调用方需要结构化结果
        for method, path, want in [("POST", "/healthz", 405), ("GET", "/api/nope", 404)]:
            r = c.request(method, path, follow_redirects=False)
            check(f"{method} {path} 保持 JSON（机器端点）",
                  r.status_code == want
                  and "json" in r.headers.get("content-type", ""),
                  f"→ {r.status_code}")

        # ------------------------------------------------------------------
        check.section("登出：GET 与 POST 都可用")
        # 退出是幂等的无害操作（攻击者让用户登出毫无收益），
        # 而用户常直接在地址栏输入 /logout，只留 POST 会得到裸 405。
        c.post("/login", data={"username": "admin", "password": "admin123"})
        check("登录后 /admin 可访问", c.get("/admin").status_code == 200)
        out = c.get("/logout", follow_redirects=False)
        check("GET /logout 返回 303", out.status_code == 303, f"→ {out.status_code}")
        check("GET /logout 跳登录页", "/login" in out.headers.get("location", ""))
        check("登出后 /admin 需重新登录",
              c.get("/admin", follow_redirects=False).status_code == 303)
        c.post("/login", data={"username": "admin", "password": "admin123"})
        for path, expect in [("/admin", 0), ("/admin/logs", 1), ("/admin/books", 1),
                             ("/books", 1), ("/authors", 1)]:
            n = len(re.findall(r'class="[^"]*back-btn"', c.get(path).text))
            check(f"{path} 返回键 {n} 个（期望 {expect}）", n == expect)

        # ------------------------------------------------------------------
        check.section("作者：筛选、排序、作品库")
        by_books = c.get("/authors?sort=books&dir=desc").text
        counts = [int(x) for x in re.findall(
            r'<td class="text-end small">\s*(?:<a[^>]*>)?(\d+)', by_books)]
        check("按作品数降序单调不增",
              all(a >= b for a, b in zip(counts, counts[1:])), f"前 5 {counts[:5]}")

        cn = c.get("/authors?country=" + quote("中国")).text
        cn_total = db.query_value(
            "SELECT COUNT(*) FROM author WHERE country = %s", ("中国",))
        check("按国别筛选生效",
              len(re.findall(r'href="/authors/\d+"', cn)) >= cn_total,
              f"中国作者 {cn_total} 位")

        author = db.query_one(
            "SELECT a.author_id, a.name, COUNT(ba.book_id) AS n FROM author a "
            "JOIN book_author ba ON ba.author_id = a.author_id "
            "GROUP BY a.author_id, a.name ORDER BY n DESC LIMIT 1")
        detail = c.get(f"/authors/{author['author_id']}")
        check("作者作品库可访问", detail.status_code == 200)
        check("作者名出现在作品库页", author["name"] in detail.text)
        check("作品数量与库一致",
              f"{author['n']} 种" in detail.text
              or detail.text.count('class="work-row"') == author["n"],
              f"{author['name']} 应有 {author['n']} 种")
        missing = c.get("/authors/999999")
        check("不存在的作者返回 404", missing.status_code == 404,
              f"→ {missing.status_code}")

        # 「只看还有在架图书的出版社」曾经整页 503：
        # 计数子查询里 HAVING 引用了 SELECT 别名 title_on_shelf，而那个子查询
        # 只 SELECT 了 b.publisher，seekdb 报 1054 Unknown column。这个筛选
        # 与每一个排序键、关键字、类别都能组合，所以按组合逐一验证。
        pub_combo_fail = []
        for query in ["on_shelf=1", "on_shelf=1&sort=year&dir=desc",
                      "on_shelf=1&sort=titles&dir=desc",
                      "on_shelf=1&sort=on_shelf&dir=asc",
                      "on_shelf=1&sort=copies&dir=asc",
                      "on_shelf=1&kw=%E4%BA%BA%E6%B0%91",
                      "on_shelf=1&cat=1", "on_shelf=1&page=2"]:
            r = c.get(f"/publishers?{query}")
            if r.status_code != 200:
                pub_combo_fail.append(f"{query}→{r.status_code}")
        check("「仅看在架」与各排序/筛选组合都可用", not pub_combo_fail,
              f"→ {pub_combo_fail}")

        on_shelf_total = db.query_value(
            "SELECT COUNT(DISTINCT publisher) FROM book WHERE status = 'ON_SHELF'")
        on_shelf_page = c.get("/publishers?on_shelf=1").text
        check("「仅看在架」的总数与库一致",
              f"共 {on_shelf_total} 家" in on_shelf_page,
              f"库中 {on_shelf_total} 家")

        # ------------------------------------------------------------------
        check.section("出版社：信息库")
        pub_total = db.query_value("SELECT COUNT(DISTINCT publisher) FROM book")
        listing = c.get("/publishers").text
        shown = len(re.findall(r'href="/publishers/', listing))
        check("出版社列表可访问且分页",
              shown == min(20, pub_total) and f"共 {pub_total} 家" in listing,
              f"库中 {pub_total} 家，本页 {shown} 家")

        sorted_pubs = c.get("/publishers?sort=titles&dir=desc").text
        # 只从 tbody 里取，避免把分页条「第 1 / 2 页」误当成品种数
        body = sorted_pubs.split("<tbody>", 1)[-1].split("</tbody>", 1)[0]
        totals = [int(b) for b in re.findall(r"\d+ / (\d+)", body)]
        check("按品种数降序单调不增",
              all(a >= b for a, b in zip(totals, totals[1:])), f"前 5 {totals[:5]}")
        first_page = c.get("/publishers?sort=titles&dir=desc&page=1").text
        second_page = c.get("/publishers?sort=titles&dir=desc&page=2").text
        first_links = set(re.findall(r'href="/publishers/([^"?]+)"', first_page))
        second_links = set(re.findall(r'href="/publishers/([^"?]+)"', second_page))
        check("翻页内容不重叠", bool(second_links) and not (first_links & second_links),
              f"第1页 {len(first_links)} 家 / 第2页 {len(second_links)} 家")

        on_shelf_only = c.get("/publishers?on_shelf=1").text
        body_on = on_shelf_only.split("<tbody>", 1)[-1].split("</tbody>", 1)[0]
        zero_rows = re.findall(r'<td class="text-end small">\s*0 / \d+', body_on)
        check("「仅看在架」过滤掉无在架图书的社", not zero_rows,
              f"残留 {len(zero_rows)} 行")

        top = db.query_one(
            "SELECT publisher, COUNT(*) AS n FROM book GROUP BY publisher "
            "ORDER BY n DESC, publisher LIMIT 1")
        pub_detail = c.get("/publishers/" + quote(top["publisher"]))
        check("出版社详情可访问", pub_detail.status_code == 200)
        check("详情列出该书目",
              pub_detail.text.count('class="work-row"') == top["n"],
              f"{top['publisher']} 应有 {top['n']} 种")
        check("不存在的出版社返回 404",
              c.get("/publishers/" + quote("不存在的出版社")).status_code == 404)

        # ------------------------------------------------------------------
        check.section("权限边界：新增页面不放宽可见性")
        off = db.query_one(
            "SELECT book_id, title, publisher FROM book "
            "WHERE status = 'OFF_SHELF' LIMIT 1")
        c.post("/logout")
        c.post("/login", data={"username": "reader01", "password": "reader123"})
        reader_view = c.get("/publishers/" + quote(off["publisher"])).text
        check(f"读者看不到下架书《{off['title']}》",
              f'href="/books/{off["book_id"]}"' not in reader_view)
        reader_author = c.get("/authors/" + str(author["author_id"])).text
        check("读者在作者页也不会出现下架标记",
              "已下架" not in reader_author or reader_author.count("已下架") == 0)
        reader_detail = c.get(f"/books/{off['book_id']}")
        check("读者直接访问下架书详情返回 404",
              reader_detail.status_code == 404, f"→ {reader_detail.status_code}")

        from app.services import catalog_service
        off_author = db.query_one(
            "SELECT a.author_id FROM author a "
            "JOIN book_author ba ON ba.author_id = a.author_id "
            "JOIN book b ON b.book_id = ba.book_id "
            "GROUP BY a.author_id HAVING SUM(CASE WHEN b.status = 'ON_SHELF' "
            "THEN 1 ELSE 0 END) = 0 LIMIT 1")
        if off_author:
            admin_stat = catalog_service.author_profile(
                off_author["author_id"], include_off_shelf=True)
            reader_stat = catalog_service.author_profile(
                off_author["author_id"], include_off_shelf=False)
            check("读者视角作者统计不含下架书",
                  admin_stat["title_total"] > 0 and reader_stat["title_total"] == 0
                  and reader_stat["copy_total"] == 0,
                  f"admin={admin_stat['title_total']} reader={reader_stat['title_total']}")
        off_pub = db.query_one(
            "SELECT publisher FROM book GROUP BY publisher "
            "HAVING SUM(CASE WHEN status = 'ON_SHELF' THEN 1 ELSE 0 END) = 0 LIMIT 1")
        if off_pub:
            r = c.get("/publishers/" + quote(off_pub["publisher"]))
            check("读者打不开只有下架书的出版社页",
                  r.status_code == 404, f"→ {r.status_code}")
        c.post("/logout")
        c.post("/login", data={"username": "admin", "password": "admin123"})
        if off_pub:
            r = c.get("/publishers/" + quote(off_pub["publisher"]))
            check("管理员仍可打开出版社页", r.status_code == 200,
                  f"→ {r.status_code}")
        admin_view = c.get("/publishers/" + quote(off["publisher"])).text
        check("管理员能看到下架书",
              f'href="/books/{off["book_id"]}"' in admin_view)
        admin_detail = c.get(f"/books/{off['book_id']}")
        check("管理员仍可打开下架书详情",
              admin_detail.status_code == 200, f"→ {admin_detail.status_code}")

        # ------------------------------------------------------------------
        check.section("图书列表：排序（读者端与后台）")
        html = c.get("/books?sort=title&dir=asc").text
        titles = re.findall(r'title="([^"]+)">', html)
        check("按书名升序", titles == sorted(titles), f"前 3 {titles[:3]}")
        check("排序下拉存在", 'name="sort"' in html)

        years = [int(y) for y in re.findall(r"· (\d{4})\s*</div>", 
                                            c.get("/books?sort=year&dir=desc").text)]
        check("按出版年降序", years == sorted(years, reverse=True), f"前 5 {years[:5]}")

        # 定价有 NULL（素材库缺定价）。升序时 MySQL 默认把 NULL 排最前，
        # 看起来像「0 元」，所以服务层专门用 price IS NULL 沉底。
        # 卡片列表不展示价格，因此直接查服务层结果。
        from app.services import book_service
        rows = book_service.list_books(sort="price", dir="asc", page_size=100)["books"]
        null_at = [i for i, r in enumerate(rows) if r["price"] is None]
        priced = [float(r["price"]) for r in rows if r["price"] is not None]
        check("定价升序时未知价格沉底（不排最前）",
              not null_at or min(null_at) >= len(rows) - len(null_at),
              f"NULL 位于 {null_at[:3]}…（共 {len(null_at)} 条 / {len(rows)} 条）")
        check("已定价的部分确实升序", priced == sorted(priced), f"前 5 {priced[:5]}")

        bad = c.get("/books?sort=;DROP TABLE book;--&dir=x")
        check("非法排序键不报错也不注入", bad.status_code == 200,
              f"→ {bad.status_code}")

        avail = [int(a) for a in re.findall(
            r"(\d+)/\d+\s*(?:<span|</td>)",
            c.get("/admin/books?sort=available&dir=asc").text)]
        check("后台按可借册数升序", avail == sorted(avail), f"前 5 {avail[:5]}")
        check("后台图书列表有可排序表头",
              "sort=title" in c.get("/admin/books").text)

        # ------------------------------------------------------------------
        check.section("语义检索：类别校验与查询缓存")
        ok_cat = db.query_value("SELECT MIN(category_id) FROM category")
        bad = c.get("/search?q=%E4%B8%89%E4%BD%93&cat=999999")
        check("不存在的类别给明确提示（不是「相似度低」）",
              bad.status_code == 400 and "不存在" in bad.text,
              f"→ {bad.status_code}")
        good = c.get(f"/search?q=%E4%B8%89%E4%BD%93&cat={ok_cat}")
        check("存在的类别可正常检索", good.status_code == 200, f"→ {good.status_code}")
        search_page = c.get("/search").text
        check("图片搜索表单使用 multipart 并携带 CSRF",
              'action="/search/image"' in search_page
              and 'enctype="multipart/form-data"' in search_page
              and 'name="csrf_token"' in search_page)

        # 同一句查询会有编码开销（约 190ms），重复查必须命中缓存
        embedding_service.clear_query_cache()
        q = "想看点人类文明被外星文明入侵后如何抗争的科幻小说"
        first_hit = c.get("/search", params={"q": q})
        second_hit = c.get("/search", params={"q": q})
        info = embedding_service.cache_info()
        check("同一查询命中缓存", info["hits"] >= 1, f"→ {info}")
        check("缓存不改变结果",
              first_hit.text.count('href="/books/') ==
              second_hit.text.count('href="/books/'),
              f"{first_hit.text.count('href=\"/books/')} vs "
              f"{second_hit.text.count('href=\"/books/')}")
        check("缓存容量有上限", info["maxsize"] == embedding_service.QUERY_CACHE_SIZE)

        # ------------------------------------------------------------------
        check.section("分页：越界回落与首末页按钮")

        def pager_of(html):
            m = re.search(r"共 (\d+) \S+　第 (\d+) / (\d+) 页", html)
            nav = html.split('<ul class="pagination', 1)
            nav = nav[1].split("</ul>", 1)[0] if len(nav) > 1 else ""
            home = re.search(r'href="([^"]*)"[^>]*>首页</a>', nav)
            tail = re.search(r'href="([^"]*)"[^>]*>尾页</a>', nav)
            return {
                "page": int(m.group(2)) if m else None,
                "pages": int(m.group(3)) if m else None,
                "prev_disabled": 'disabled"><span class="page-link">上一页' in nav,
                "next_disabled": 'disabled"><span class="page-link">下一页' in nav,
                "home_disabled": 'disabled"><span class="page-link">首页' in nav,
                "tail_disabled": 'disabled"><span class="page-link">尾页' in nav,
                "home_href": home.group(1) if home else None,
                "tail_href": tail.group(1) if tail else None,
            }

        author_total = db.query_value("SELECT COUNT(*) FROM author")
        author_last = -(-author_total // 24)
        first = pager_of(c.get("/authors").text)
        last = pager_of(c.get(f"/authors?page={author_last}").text)
        check("第 1 页「上一页」为禁用 span",
              first["prev_disabled"] and not first["next_disabled"], str(first))
        check("末页「下一页」为禁用 span",
              last["next_disabled"] and not last["prev_disabled"], str(last))
        check("第 1 页「首页」为禁用 span", first["home_disabled"], str(first))
        check("末页「尾页」为禁用 span", last["tail_disabled"], str(last))
        if author_last > 1:
            mid = pager_of(c.get("/authors?page=2").text)
            check("中间页「首页」指向无 page 的第 1 页",
                  mid["home_href"] == "/authors", str(mid["home_href"]))
            check("中间页「尾页」指向最后一页",
                  mid["tail_href"] == f"/authors?page={author_last}",
                  str(mid["tail_href"]))
            check("中间页首尾页均可点",
                  not mid["home_disabled"] and not mid["tail_disabled"], str(mid))
        check("页码越界回落到末页",
              pager_of(c.get("/authors?page=99").text)["page"] == author_last)
        check("负页码回落到第 1 页",
              pager_of(c.get("/authors?page=-5").text)["page"] == 1)

        pub_last = -(-db.query_value(
            "SELECT COUNT(DISTINCT publisher) FROM book") // 20)
        check("出版社页码越界回落",
              pager_of(c.get("/publishers?page=999").text)["page"] == pub_last)
        book_last = -(-db.query_value(
            "SELECT COUNT(*) FROM book WHERE status = 'ON_SHELF'") // 12)
        check("读者端图书页码越界回落",
              pager_of(c.get("/books?page=999").text)["page"] == book_last)

        reader_total = db.query_value("SELECT COUNT(*) FROM reader")
        reader_last = -(-reader_total // 20)
        readers_page = pager_of(c.get("/admin/readers").text)
        if reader_last > 1:
            check("读者管理分页页数 = ceil(读者数/20)",
                  readers_page["pages"] == reader_last,
                  f"共 {reader_total} 位 → {readers_page['pages']} 页")
            check("读者管理页码越界回落",
                  pager_of(c.get("/admin/readers?page=999").text)["page"]
                  == reader_last)
        else:
            check("读者不足一页时不渲染分页条",
                  readers_page["pages"] is None, f"共 {reader_total} 位")

        # ------------------------------------------------------------------
        check.section("参数校验：给页面而不是裸 JSON")
        for path in ["/authors?page=abc", "/books?cat=x", "/admin/borrows?page=zz"]:
            r = c.get(path)
            check(f"{path} 返回 HTML 400",
                  r.status_code == 400
                  and "text/html" in r.headers.get("content-type", ""),
                  f"→ {r.status_code}")
        err = c.get("/authors?page=abc")
        check("错误页点名有问题的参数", "page" in err.text or "参数" in err.text)
        check("错误页返回键不是 javascript:history.back",
              "back-btn" in err.text and "javascript:history.back" not in err.text)
        # 路径参数错误只该暴露参数名，不能把内部来源前缀（path.book_id）端给用户
        path_err = c.get("/books/abc")
        check("路径参数错误只显示参数名",
              "book_id" in path_err.text and "path.book_id" not in path_err.text,
              f"→ {path_err.status_code}")

        # ------------------------------------------------------------------
        check.section("框架级错误：给页面而不是裸 JSON")
        # FastAPI 默认对 404/405 返回 {"detail": "Not Found"}，用户会看到一屏 JSON
        for method, path, want in [
            ("GET", "/no-such-page", 404),
            ("GET", "/logout-old", 404),
            ("PUT", "/login", 405),
            ("DELETE", "/books", 405),
        ]:
            r = c.request(method, path, follow_redirects=False)
            ctype = r.headers.get("content-type", "")
            check(f"{method} {path} 返回 {want} 且为 HTML",
                  r.status_code == want and "json" not in ctype,
                  f"→ {r.status_code} {ctype[:24]}")

        # 机器端点必须保持 JSON：健康检查、OpenAPI 的调用方要结构化结果
        for method, path, want in [("POST", "/healthz", 405), ("GET", "/api/nope", 404)]:
            r = c.request(method, path, follow_redirects=False)
            check(f"{method} {path} 保持 JSON（机器端点）",
                  r.status_code == want
                  and "json" in r.headers.get("content-type", ""),
                  f"→ {r.status_code}")

        # ------------------------------------------------------------------
        check.section("登出：GET 与 POST 都可用")
        # 退出是幂等的无害操作（让人登出毫无攻击收益），
        # 而用户常直接在地址栏输入 /logout，只留 POST 会得到裸 405
        c.post("/login", data={"username": "admin", "password": "admin123"})
        check("登录后 /admin 可访问", c.get("/admin").status_code == 200)
        out = c.get("/logout", follow_redirects=False)
        check("GET /logout 返回 303", out.status_code == 303, f"→ {out.status_code}")
        check("GET /logout 跳登录页", "/login" in out.headers.get("location", ""))
        check("登出后 /admin 需重新登录",
              c.get("/admin", follow_redirects=False).status_code == 303)
        c.post("/login", data={"username": "admin", "password": "admin123"})

        # ------------------------------------------------------------------
        check.section("作者：国别「未登记」筛选")
        check("未登记选项有独立取值 __none__",
              'value="__none__"' in c.get("/authors").text)
        none_total = db.query_value(
            "SELECT COUNT(*) FROM author WHERE country IS NULL OR country = ''")
        body = c.get("/authors?country=__none__").text.split(
            "<tbody>", 1)[-1].split("</tbody>", 1)[0]
        check("筛选结果数量正确", body.count("<tr>") == min(24, none_total),
              f"页内 {body.count('<tr>')} 行 / 共 {none_total} 位")

        # ------------------------------------------------------------------
        same = c.get("/books", headers={"referer": "http://testserver/admin"})
        check("本站来源渲染返回键", 'data-fallback="/admin"' in same.text)
        query_ref = c.get(
            "/books",
            headers={"referer": "http://testserver/admin/borrows?status=ACTIVE"})
        check("保留来源页的筛选条件",
              'data-fallback="/admin/borrows?status=ACTIVE"' in query_ref.text)
        cross = c.get("/books", headers={"referer": "http://evil.example/x"})
        check("站外来源不引用外站地址",
              "evil.example" not in cross.text)
        check("站外来源回落到父页面（首页）",
              'data-fallback="/"' in cross.text)
        login_ref = c.get("/books", headers={"referer": "http://testserver/login"})
        check("登录页不当来源（避免返回又回登录页）",
              "login" not in (re.search(r'data-fallback="([^"]*)"',
                                        login_ref.text) or [None, ""])[1])

        # POST 后 303 回到本页时，referer 就是本页；此时必须回落到父页面。
        # 否则 history.back() 会触发浏览器「重新提交表单」拦截，按钮等于失效。
        self_ref = c.get("/admin/books/1/edit",
                         headers={"referer": "http://testserver/admin/books/1/edit"})
        check("referrer 等于本页时回落到父页面",
              'data-fallback="/admin/books"' in self_ref.text,
              f"→ {self_ref.text.count('/admin/books')} 处")

        # 首页与后台看板不渲染（它们的上一级是首页，而首页对管理员又重定向回看板）
        home = c.get("/admin")
        check("后台看板不渲染返回键（避免环路）", 'data-fallback=' not in home.text)
        check("列表页有返回键", 'data-fallback=' in c.get("/admin/books").text)
        check("详情页有返回键", 'data-fallback=' in c.get("/books/1").text)
        check("子页面回落到自己的上一级",
              'data-fallback="/authors"' in c.get("/authors/1").text
              and 'data-fallback="/publishers"' in c.get(
                  "/publishers/" + quote("人民邮电出版社")).text)

        # 登录页/登出/改密页的「上一级」是首页，而首页对未登录用户又重定向回
        # 登录页——指过去就是个点不动的环。实测曾在登录页出现「← 返回」，
        # 点了回到登录页同一屏。
        #
        # 断言必须用 data-fallback 而不是字符串 "back-btn"：
        # base.html 的脚本里永远写着 `.back-btn`（事件委托的选择器），
        # 那个字符串在每页都有，用它判断等于永远失败。
        for path in ["/login", "/logout", "/password"]:
            r = c.get(path, follow_redirects=False)
            if r.status_code == 200:
                check(f"{path} 不渲染返回键（避免环）",
                      "data-fallback=" not in r.text,
                      f"→ {r.status_code}")

        # 光测「没有 referer」是不够的：真实用户从图书详情点「登录后借阅」、
        # 或被 AuthRequired 从 /admin 踢回登录页时，浏览器会带上站内 referer。
        # 这时登录页仍不能出现返回键——点回去要么又要登录（绕圈），
        # 要么回到一屏已过期的表单。回归里必须带上 referer 再测一遍。
        for ref_path in ["/books/1", "/admin", "/search", "/my",
                         "/admin/borrows?status=ACTIVE"]:
            r = c.get("/login", headers={"referer": f"http://testserver{ref_path}"})
            check(f"带来源 {ref_path} 的登录页仍无返回键",
                  r.status_code == 200 and "data-fallback=" not in r.text,
                  f"→ {r.status_code}")
        kicked = c.get("/login?next=/admin",
                       headers={"referer": "http://testserver/admin"})
        check("被踢回登录页时不显示返回键（否则点回去又登录）",
              "data-fallback=" not in kicked.text)

    # ------------------------------------------------------------------
    # 隐私：未登录只能看到公开首页、登录页与注册页；会话绑定进程，重启应用即失效
    check.section("隐私：未登录只能看到公开首页/登录/注册页")
    anon = TestClient(app, raise_server_exceptions=False)
    landing = anon.get("/", follow_redirects=False)
    check("未登录访问 / 显示公开首页（不再重定向登录）",
          landing.status_code == 200, f"→ {landing.status_code}")
    check("首页提供登录与注册入口",
          'href="/login"' in landing.text and 'href="/register"' in landing.text)
    check("公开首页不暴露馆藏数据",
          "热门图书" not in landing.text and "读者证号" not in landing.text)
    register_page = anon.get("/register", follow_redirects=False)
    check("注册页可直接打开", register_page.status_code == 200,
          f"→ {register_page.status_code}")
    check("注册页表单带 CSRF 令牌",
          'action="/register"' in register_page.text
          and 'name="csrf_token"' in register_page.text)
    check("注册页提供登录入口", 'href="/login"' in register_page.text)
    login_page_anon = anon.get("/login")
    check("登录页提供注册入口", 'href="/register"' in login_page_anon.text)
    probes = ["/books", "/books/1", "/search?q=%E4%B8%89%E4%BD%93",
              "/authors", "/authors/1", "/publishers", "/about", "/my", "/admin"]
    leaked = []
    for path in probes:
        r = anon.get(path, follow_redirects=False)
        location = r.headers.get("location", "")
        if r.status_code != 303 or not location.startswith("/login"):
            leaked.append(f"{path} → {r.status_code} {location}")
    check("内容页一律 303 到登录页", not leaked, f"→ {leaked}")
    check("登录页本身可直接打开", anon.get("/login").status_code == 200)
    check("机器端点 /healthz 仍公开",
          anon.get("/healthz").status_code == 200)

    check.section("隐私：会话不跨应用重启")
    from app import security as security_mod
    with CSRFClient(app, raise_server_exceptions=False) as solo:
        solo.post("/login", data={"username": "admin", "password": "admin123"})
        check("登录后可访问图书列表", solo.get("/books").status_code == 200)
        epoch = security_mod.SESSION_EPOCH
        try:
            # 模拟进程重启：新进程的启动标识不同，旧的签名 Cookie 应当作废
            security_mod.SESSION_EPOCH = epoch + "-restarted"
            r = solo.get("/books", follow_redirects=False)
            check("重启后旧会话被送去登录页",
                  r.status_code == 303
                  and r.headers.get("location", "").startswith("/login"),
                  f"→ {r.status_code} {r.headers.get('location')}")
            check("重启后不会自动回到登录态",
                  solo.get("/admin", follow_redirects=False).status_code == 303)
        finally:
            security_mod.SESSION_EPOCH = epoch

    # ------------------------------------------------------------------
    # 全站扫一遍：不该再有 href="javascript:..." 这种死链
    # （注释里提到该字符串是允许的，要匹配真正的 href 属性）
    check.section("全站无 javascript: 伪链接")
    import pathlib
    tpl_dir = pathlib.Path(ROOT) / "app" / "templates"
    offenders = []
    for p in tpl_dir.rglob("*.html"):
        text = p.read_text(encoding="utf-8")
        # 先剥掉 Jinja 注释块（可能跨多行），否则注释里提到这个字符串会误报
        text = re.sub(r"\{#.*?#\}", "", text, flags=re.S)
        if re.search(r'href\s*=\s*["\']javascript:', text):
            offenders.append(str(p.relative_to(tpl_dir)))
    check("模板里没有 href=\"javascript:\" 伪链接", not offenders, f"→ {offenders}")

    # 线上页面也不该出现（渲染后的最终 HTML）
    rendered_offenders = [
        path for path in ["/login", "/books", "/authors", "/admin"]
        if 'href="javascript:' in c.get(path).text
    ]
    check("渲染结果里也没有伪链接", not rendered_offenders, f"→ {rendered_offenders}")

    # ------------------------------------------------------------------
    # CSRF：会改变状态的请求必须带令牌，GET 一律放行
    check.section("CSRF：无令牌的 POST 被拒")
    clean = TestClient(app, raise_server_exceptions=False)
    login_page = clean.get("/login")
    token = re.search(r'<meta name="csrf-token" content="([^"]+)"',
                      login_page.text)
    check("页面渲染 CSRF meta 标签", token is not None)
    token = token.group(1) if token else ""

    def flash_text(client):
        # POST 失败统一「回跳 + 顶部提示」，所以断言提示文案而不是状态码
        html = client.get("/login").text
        blocks = re.findall(r'<div class="alert[^"]*"[^>]*>(.*?)</div>', html, re.S)
        return " ".join(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", b)).strip()
                        for b in blocks)

    clean.post("/login", data={"username": "admin", "password": "admin123"},
               follow_redirects=False)
    check("无令牌登录被拒", "来源校验失败" in flash_text(clean),
          f"→ {flash_text(clean)[:48]}")
    check("被拒后未建立登录态",
          clean.get("/admin", follow_redirects=False).status_code == 303)

    clean.post("/login",
               data={"username": "admin", "password": "admin123",
                     "csrf_token": "forged-token"},
               follow_redirects=False)
    check("伪造令牌被拒", "来源校验失败" in flash_text(clean))

    clean.post("/login",
               data={"username": "admin", "password": "admin123",
                     "csrf_token": token}, follow_redirects=False)
    check("合法令牌可以登录",
          clean.get("/admin", follow_redirects=False).status_code == 200)

    rotated = re.search(r'<meta name="csrf-token" content="([^"]+)"',
                        clean.get("/admin").text)
    check("登录后令牌已轮换",
          rotated is not None and rotated.group(1) != token)

    clean.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    check("旧令牌登录后失效（不能用来登出）",
          clean.get("/admin", follow_redirects=False).status_code == 200)

    check("GET 页面不受 CSRF 影响", clean.get("/login").status_code == 200)

    # 静态检查：新增表单时忘了加令牌，这里会直接失败
    missing = []
    for p in tpl_dir.rglob("*.html"):
        text = p.read_text(encoding="utf-8")
        for m in re.finditer(r"<form\b[^>]*>", text, re.S):
            if not re.search(r'method\s*=\s*["\']?post', m.group(0), re.I):
                continue
            body = text[m.end():].split("</form>", 1)[0]
            if "csrf_field" not in body:
                missing.append(f"{p.relative_to(tpl_dir)}:"
                               f"{' '.join(m.group(0).split())[:40]}")
    check("所有 POST 表单都带令牌字段", not missing, f"→ {missing}")

    # ------------------------------------------------------------------
    # 安全：登录回跳只允许站内绝对路径
    check.section("安全：登录回跳不接受开放重定向")
    from app.security import safe_next, safe_referer_path

    for good in ["/books", "/books?page=2", "/my?tab=fines"]:
        check(f"站内路径保留 {good}", safe_next(good) == good, f"→ {safe_next(good)}")
    for bad in ["//evil.com", "/\\evil.com", "/%5Cevil.com", "https://evil.com",
                "javascript:alert(1)", "/%2F%2Fevil.com", "/\t/evil.com",
                "/books\r\nLocation: x"]:
        check(f"恶意回跳被拒绝 {bad!r}", safe_next(bad) == "/",
              f"→ {safe_next(bad)!r}")

    from starlette.requests import Request as _Req
    from types import SimpleNamespace

    def fake_request(referer, path="/login"):
        req = SimpleNamespace(
            headers={"referer": referer},
            url=SimpleNamespace(netloc="testserver", path=path),
        )
        return req

    check("来源页为站外时被拒绝",
          safe_referer_path(fake_request("http://evil.com/books")) == "/")
    check("来源页反斜杠绕过被拒绝", safe_referer_path(
        fake_request("http://testserver/\\evil.com")) == "/")

    redirect_client = CSRFClient(app, raise_server_exceptions=False)
    resp = redirect_client.post(
        "/login?next=/%5Cevil.com",
        data={"username": "admin", "password": "admin123",
              "next": "/%5Cevil.com"},
        follow_redirects=False,
    )
    check("恶意 next 登录后回到站内首页",
          resp.status_code == 303 and resp.headers.get("location") == "/",
          f"→ {resp.status_code} {resp.headers.get('location')}")
    redirect_client.close()

    return check.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
