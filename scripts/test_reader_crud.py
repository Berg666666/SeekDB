"""读者 CRUD 回归验证（新增 / 编辑 / 冻结 / 禁用 / 重置密码 / 删除）。

重点验证两件容易做错的事：
1. 读者 = `sys_user` + `reader` 两条记录，必须成对增删，不能留孤儿；
2. 「账号状态」与「读者证状态」是两个独立开关，语义不能混：
   禁用 → 连登录都不行；冻结 → 能登录、不能借书、仍可归还。

运行：.venv\\Scripts\\python.exe scripts\\test_reader_crud.py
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

PREFIX = "zzreader"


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


def cleanup():
    """删掉本脚本造的数据。

    顺序很重要：测试会直接插入在借记录并手动减 `available_copies`，
    所以删除前必须先把这些在借记录的库存**回补**，
    否则 `available = total - 在借` 这条不变量会留下永久偏移
    （第一版漏了这步，导致全库库存守恒检查在测试后失败）。
    """
    borrowed = db.query_all(
        """
        SELECT br.book_id, COUNT(*) AS n FROM borrow_record br
        JOIN reader r ON r.reader_id = br.reader_id
        JOIN sys_user u ON u.user_id = r.user_id
        WHERE u.username LIKE %s AND br.active_flag = 1
        GROUP BY br.book_id
        """,
        (PREFIX + "%",),
    )
    with db.transaction() as cur:
        for row in borrowed:
            cur.execute(
                "UPDATE book SET available_copies = available_copies + %s "
                "WHERE book_id = %s",
                (row["n"], row["book_id"]),
            )
        cur.execute(
            "DELETE FROM borrow_record WHERE reader_id IN "
            "(SELECT reader_id FROM reader r JOIN sys_user u ON u.user_id = r.user_id "
            " WHERE u.username LIKE %s)",
            (PREFIX + "%",),
        )
        cur.execute("DELETE FROM sys_user WHERE username LIKE %s", (PREFIX + "%",))


def reader_row(username):
    return db.query_one(
        "SELECT r.reader_id, r.reader_no, r.max_borrow, r.status, r.register_date, "
        "       r.expire_date, u.user_id, u.real_name, u.phone, u.status AS user_status, "
        "       u.password_hash "
        "FROM reader r JOIN sys_user u ON u.user_id = r.user_id "
        "WHERE u.username = %s",
        (username,),
    )


def base_form(name, **overrides):
    """构造编辑表单数据。参数名用 name 而不是 username，
    避免与 overrides 里的 username 字段重名冲突。"""
    row = reader_row(name)
    data = {
        "username": name,
        "real_name": row["real_name"],
        "phone": row["phone"] or "",
        "reader_no": row["reader_no"],
        "max_borrow": str(row["max_borrow"]),
        "status": row["status"],
        "user_status": row["user_status"],
        "register_date": row["register_date"].strftime("%Y-%m-%d"),
        "expire_date": row["expire_date"].strftime("%Y-%m-%d"),
    }
    data.update(overrides)
    return data


def new_payload(**overrides):
    data = {
        "username": PREFIX + "01",
        "real_name": "测试读者甲",
        "phone": "13900000001",
        "password": "test1234",
        "reader_no": "",
        "max_borrow": "5",
        "status": "NORMAL",
        "user_status": "ACTIVE",
        "register_date": "2026-11-27",
        "expire_date": "2029-11-27",
    }
    data.update(overrides)
    return data


def can_login(client, username, password):
    """用独立会话试登录。

    不能只看 POST /login 的状态码：登录失败时 BusinessError 也会 303 回跳；
    也不能再看 GET / 是否 200——匿名首页现已公开。判据改为访问需要登录的
    /books：登录成功 200，未登录被 AuthRequired 303 到 /login。
    """
    client.post("/logout", follow_redirects=False)
    client.post("/login", data={"username": username, "password": password},
                follow_redirects=False)
    page = client.get("/books", follow_redirects=False)
    ok = page.status_code == 200
    client.post("/logout", follow_redirects=False)
    return ok


def drain(client, url):
    """清空上一次操作遗留的 flash，避免断言被旧消息误判为通过。"""
    client.get(url)


def act(client, post_url, data, flash_url):
    """先清空提示 → 提交 → 读取本次产生的提示。"""
    drain(client, flash_url)
    client.post(post_url, data=data, follow_redirects=False)
    return " ".join(flashes(client.get(flash_url).text))


def main():
    check = Checker()
    cleanup()

    with CSRFClient(app, raise_server_exceptions=False) as c:
        c.post("/login", data={"username": "admin", "password": "admin123"})
        c.get("/admin")

        check.section("页面可访问")
        for path in ["/admin/readers", "/admin/readers/new", "/admin/readers/1/edit",
                     "/admin/readers?status=FROZEN",
                     "/admin/readers?user_status=DISABLED",
                     "/admin/readers?kw=reader01"]:
            check(f"GET {path}", c.get(path).status_code == 200)

        check.section("入参校验")
        cases = [
            ("用户名为空", new_payload(username=""), "用户名不能为空"),
            ("用户名过短", new_payload(username="ab"), "3~50"),
            ("用户名含空格", new_payload(username="zz reader"), "只能包含"),
            ("用户名为已存在", new_payload(username="admin"), "已被占用"),
            ("姓名空", new_payload(real_name="  "), "姓名不能为空"),
            ("密码过短", new_payload(password="123"), "至少 6 位"),
            ("上限为 0", new_payload(max_borrow="0"), "必须在 1~20 之间"),
            ("上限为 21", new_payload(max_borrow="21"), "必须在 1~20 之间"),
            ("上限非整数", new_payload(max_borrow="abc"), "必须是整数"),
            ("有效期早于注册日期", new_payload(expire_date="2026-01-01"),
             "必须晚于注册日期"),
            ("有效期非将来", new_payload(register_date="2020-01-01",
                                       expire_date="2021-01-01"),
             "必须是将来日期"),
            ("日期格式错", new_payload(expire_date="2029/11/27"), "格式应为"),
            ("读者证状态非法", new_payload(status="XXX"), "读者证状态参数无效"),
            ("账号状态非法", new_payload(user_status="XXX"), "账号状态参数无效"),
        ]
        for label, data, expect in cases:
            msg = act(c, "/admin/readers/new", data, "/admin/readers/new")
            check(label, expect in msg, f"→ {msg[:56]}")

        check.section("新增读者（账号 + 档案成对创建）")
        r = c.post("/admin/readers/new", data=new_payload(), follow_redirects=False)
        row = reader_row(PREFIX + "01")
        check("读者已创建", row is not None)
        check("跳转到编辑页",
              r.headers.get("location", "").endswith(f"/admin/readers/{row['reader_id']}/edit"),
              f"→ {r.headers.get('location')}")
        check("读者证号自动生成", row["reader_no"].startswith("R2026"),
              f"→ {row['reader_no']}")
        check("sys_user 与 reader 一对一",
              db.query_value(
                  "SELECT COUNT(*) FROM reader r JOIN sys_user u ON u.user_id = r.user_id "
                  "WHERE u.username = %s", (PREFIX + "01",)) == 1)
        check("角色为 READER",
              db.query_value("SELECT role FROM sys_user WHERE username = %s",
                             (PREFIX + "01",)) == "READER")
        check("密码以 bcrypt 存储（非明文）",
              row["password_hash"].startswith("$2b$") and "test1234" not in row["password_hash"])

        check.section("新读者可登录，且无借阅限制问题")
        check("用初始密码可登录", can_login(c, PREFIX + "01", "test1234"))
        c.post("/login", data={"username": "admin", "password": "admin123"},
               follow_redirects=False)

        check.section("编辑读者（含调限额边界）")
        up = base_form(PREFIX + "01", real_name="测试读者甲改", phone="13900000099",
                     max_borrow="8")
        c.post(f"/admin/readers/{row['reader_id']}/edit", data=up, follow_redirects=False)
        row2 = reader_row(PREFIX + "01")
        check("姓名已更新", row2["real_name"] == "测试读者甲改")
        check("电话已更新", row2["phone"] == "13900000099")
        check("上限已调到 8", row2["max_borrow"] == 8)
        msg = " ".join(flashes(c.get(f"/admin/readers/{row['reader_id']}/edit").text))
        check("界面列出改动字段", "max_borrow 5→8" in msg, f"→ {msg[:70]}")

        check.section("已过期读者编辑：不改有效期可保存，改成另一个过去日期仍被拒")
        with db.transaction() as cur:
            cur.execute(
                "UPDATE reader SET expire_date = DATE_SUB(CURDATE(), INTERVAL 10 DAY) "
                "WHERE reader_id = %s", (row["reader_id"],))
        msg = act(c, f"/admin/readers/{row['reader_id']}/edit",
                  base_form(PREFIX + "01", real_name="过期读者改"),
                  f"/admin/readers/{row['reader_id']}/edit")
        check("不改有效期可保存其他字段",
              reader_row(PREFIX + "01")["real_name"] == "过期读者改", f"→ {msg[:56]}")
        other_past = db.query_value(
            "SELECT DATE_SUB(CURDATE(), INTERVAL 5 DAY) AS d")
        msg = act(c, f"/admin/readers/{row['reader_id']}/edit",
                  base_form(PREFIX + "01", expire_date=other_past.isoformat()),
                  f"/admin/readers/{row['reader_id']}/edit")
        check("主动改到过去日期被拒", "必须是将来日期" in msg, f"→ {msg[:56]}")
        check("被拒后姓名未变", reader_row(PREFIX + "01")["real_name"] == "过期读者改")
        act(c, f"/admin/readers/{row['reader_id']}/edit",
            base_form(PREFIX + "01", expire_date="2029-11-27"),
            f"/admin/readers/{row['reader_id']}/edit")
        check("可续期到将来日期",
              reader_row(PREFIX + "01")["expire_date"].year == 2029)

        # 造 3 条在借，再把上限调到 2 应该被拒
        active_readers = db.query_all(
            "SELECT reader_id FROM reader WHERE status='NORMAL' AND expire_date>=CURDATE() "
            "ORDER BY reader_id LIMIT 3")
        books = db.query_all(
            "SELECT book_id FROM book WHERE status='ON_SHELF' AND available_copies>0 "
            "ORDER BY book_id LIMIT 3")
        with db.transaction() as cur:
            for i, r_ in enumerate(active_readers):
                cur.execute(
                    "INSERT INTO borrow_record (reader_id, book_id, borrow_date, due_date, "
                    "status, active_flag) VALUES (%s, %s, CURDATE(), "
                    "DATE_ADD(CURDATE(), INTERVAL 30 DAY), 'BORROWED', 1)",
                    (row["reader_id"], books[i]["book_id"]))
                cur.execute(
                    "UPDATE book SET available_copies = available_copies - 1 "
                    "WHERE book_id = %s", (books[i]["book_id"],))
        c.get("/admin/readers")
        msg = act(c, f"/admin/readers/{row['reader_id']}/edit",
                  base_form(PREFIX + "01", max_borrow="2"),
                  f"/admin/readers/{row['reader_id']}/edit")
        check("上限低于在借被拒", "有 3 册在借" in msg, f"→ {msg[:56]}")
        check("被拒后上限未变", reader_row(PREFIX + "01")["max_borrow"] == 8)

        check.section("读者证冻结：能登录、不能借书")
        log_start = db.query_value("SELECT COALESCE(MAX(log_id), 0) FROM operation_log")
        c.get("/admin/readers")
        msg = act(c, f"/admin/readers/{row['reader_id']}/reader-status",
                  {"status": "FROZEN"}, "/admin/readers")
        check("已冻结", reader_row(PREFIX + "01")["status"] == "FROZEN")
        check("提示提到在借册数", "3 册在借" in msg, f"→ {msg[:70]}")
        check("冻结后仍可登录", can_login(c, PREFIX + "01", "test1234"))

        # 冻结后借书应被拒
        spare = db.query_value(
            "SELECT book_id FROM book WHERE status='ON_SHELF' AND available_copies>0 "
            "AND book_id NOT IN (SELECT book_id FROM borrow_record "
            "WHERE reader_id = %s AND active_flag = 1) ORDER BY book_id LIMIT 1",
            (row["reader_id"],))
        c.post("/login", data={"username": PREFIX + "01", "password": "test1234"},
               follow_redirects=False)
        c.post(f"/books/{spare}/borrow", follow_redirects=False)
        msg = " ".join(flashes(c.get("/my").text))
        check("冻结后借书被拒", "已被冻结" in msg, f"→ {msg[:56]}")

        # 冻结仍可归还
        borrow_id = db.query_value(
            "SELECT borrow_id FROM borrow_record WHERE reader_id = %s AND active_flag = 1 "
            "ORDER BY borrow_id LIMIT 1", (row["reader_id"],))
        c.post(f"/borrow/{borrow_id}/return", follow_redirects=False)
        check("冻结后仍可归还",
              db.query_value("SELECT active_flag FROM borrow_record WHERE borrow_id = %s",
                             (borrow_id,)) is None)

        c.post("/logout", follow_redirects=False)
        c.post("/login", data={"username": "admin", "password": "admin123"},
               follow_redirects=False)
        c.get("/admin/readers")
        c.post(f"/admin/readers/{row['reader_id']}/reader-status",
               data={"status": "NORMAL"}, follow_redirects=False)
        check("可解冻", reader_row(PREFIX + "01")["status"] == "NORMAL")

        check.section("账号禁用：连登录都不允许，会话立即失效")
        c.get("/admin/readers")
        c.post(f"/admin/readers/{row['reader_id']}/user-status",
               data={"status": "DISABLED"}, follow_redirects=False)
        check("已禁用", reader_row(PREFIX + "01")["user_status"] == "DISABLED")
        check("禁用后无法登录", not can_login(c, PREFIX + "01", "test1234"))

        c.post("/login", data={"username": "admin", "password": "admin123"},
               follow_redirects=False)
        c.get("/admin/readers")
        c.post(f"/admin/readers/{row['reader_id']}/user-status",
               data={"status": "ACTIVE"}, follow_redirects=False)
        check("可启用", reader_row(PREFIX + "01")["user_status"] == "ACTIVE")
        check("启用后恢复登录", can_login(c, PREFIX + "01", "test1234"))

        check.section("状态变更写入规范动作名")
        since = {r["action"] for r in db.query_all(
            "SELECT DISTINCT action FROM operation_log WHERE log_id > %s",
            (log_start,))}
        check("冻结/解冻写入 READER_STATUS", "READER_STATUS" in since,
              f"→ {sorted(since)}")
        check("启用/禁用写入 USER_STATUS", "USER_STATUS" in since,
              f"→ {sorted(since)}")
        legacy = {"READER_FROZEN", "READER_NORMAL",
                  "ACCOUNT_ACTIVE", "ACCOUNT_DISABLED"}
        check("没有把状态值拼进动作名", not (since & legacy),
              f"→ {sorted(since & legacy)}")

        check.section("登录失败限流")
        ghost = PREFIX + "-nosuch"
        for _ in range(5):
            c.post("/login", data={"username": ghost, "password": "wrong"},
                   follow_redirects=False)
        c.post("/login", data={"username": ghost, "password": "wrong"},
               follow_redirects=False)
        msg = " ".join(flashes(c.get("/admin").text))
        check("连续失败后提示暂时锁定", "登录失败次数过多" in msg,
              f"→ {msg[:60]}")
        check("正常账号不受影响", can_login(c, PREFIX + "01", "test1234"))

        # 限流按 IP + 用户名计数：攻击者连续输错只锁自己的 (IP, 用户名) 组合，
        # 不会把正常用户从其他 IP 登录也一并锁住
        from app.errors import BusinessError
        from app.security import hash_password
        from app.services import auth_service

        victim_user = PREFIX + "-victim"
        auth_service._fails.clear()
        with db.transaction() as cur:
            cur.execute(
                "INSERT INTO sys_user (username, password_hash, role, real_name) "
                "VALUES (%s, %s, 'READER', %s)",
                (victim_user, hash_password("test1234"), "受害者"),
            )
            victim_id = cur.lastrowid
        try:
            statuses = []
            for _ in range(auth_service.FAIL_LIMIT):
                try:
                    auth_service.authenticate(victim_user, "wrong", ip="10.0.0.1")
                except BusinessError as exc:
                    statuses.append(exc.status)
            check("错误密码返回 401 而非锁定", statuses == [401] * auth_service.FAIL_LIMIT,
                  f"→ {statuses}")
            locked = False
            try:
                auth_service.authenticate(victim_user, "wrong", ip="10.0.0.1")
            except BusinessError as exc:
                locked = "登录失败次数过多" in exc.message
            check("同一 IP + 用户名连续失败被锁", locked)
            other_ip_user = auth_service.authenticate(
                victim_user, "test1234", ip="10.0.0.2"
            )
            check("另一 IP 不受影响，仍可正常登录",
                  other_ip_user["username"] == victim_user)
        finally:
            auth_service._fails.clear()
            with db.transaction() as cur:
                cur.execute("DELETE FROM sys_user WHERE user_id = %s", (victim_id,))

        check.section("重置密码")
        c.post("/login", data={"username": "admin", "password": "admin123"},
               follow_redirects=False)
        old_hash = reader_row(PREFIX + "01")["password_hash"]
        with CSRFClient(app, raise_server_exceptions=False) as old_sess:
            old_sess.post("/login",
                          data={"username": PREFIX + "01", "password": "test1234"},
                          follow_redirects=False)
            check("重置前旧密码会话可访问受保护页",
                  old_sess.get("/books").status_code == 200)
            c.get(f"/admin/readers/{row['reader_id']}/edit")
            c.post(f"/admin/readers/{row['reader_id']}/reset-password",
                   data={"new_password": "newpass99"}, follow_redirects=False)
            stale = old_sess.get("/books", follow_redirects=False)
            check("重置密码后旧会话立即失效",
                  stale.status_code == 303
                  and stale.headers.get("location", "").startswith("/login"),
                  f"→ {stale.status_code} {stale.headers.get('location')}")
        new_hash = reader_row(PREFIX + "01")["password_hash"]
        check("哈希已变化", old_hash != new_hash)
        check("旧密码失效", not can_login(c, PREFIX + "01", "test1234"))
        check("新密码可登录", can_login(c, PREFIX + "01", "newpass99"))

        c.post("/login", data={"username": "admin", "password": "admin123"},
               follow_redirects=False)
        msg = act(c, f"/admin/readers/{row['reader_id']}/reset-password",
                  {"new_password": "123"},
                  f"/admin/readers/{row['reader_id']}/edit")
        check("短密码被拒", "至少 6 位" in msg, f"→ {msg[:56]}")

        check.section("删除保护")
        c.get("/admin/readers")
        msg = act(c, "/admin/readers/1/delete", {}, "/admin/readers")
        check("有借阅历史拒绝删除",
              db.query_value("SELECT COUNT(*) FROM reader WHERE reader_id = 1") == 1
              and "借阅历史" in msg, f"→ {msg[:64]}")
        check("拒绝后账号仍在",
              db.query_value("SELECT COUNT(*) FROM sys_user WHERE username = 'reader01'") == 1)

        check.section("删除无历史读者（账号与档案一并清理）")
        c.post("/admin/readers/new",
               data=new_payload(username=PREFIX + "02", real_name="测试读者乙",
                                reader_no="", password="test1234"),
               follow_redirects=False)
        row_b = reader_row(PREFIX + "02")
        check("第二位读者已创建", row_b is not None)
        user_id_b = row_b["user_id"]
        c.post(f"/admin/readers/{row_b['reader_id']}/delete", follow_redirects=False)
        check("reader 档案已删除",
              db.query_value("SELECT COUNT(*) FROM reader WHERE reader_id = %s",
                             (row_b["reader_id"],)) == 0)
        check("sys_user 账号已删除（无孤儿账号）",
              db.query_value("SELECT COUNT(*) FROM sys_user WHERE user_id = %s",
                             (user_id_b,)) == 0)

        check.section("读者证号唯一性")
        msg = act(c, "/admin/readers/new",
                  new_payload(username=PREFIX + "03", real_name="测试读者丙",
                              reader_no="R2026001"),
                  "/admin/readers/new")
        check("重复证号被拒", "已存在" in msg, f"→ {msg[:56]}")

        c.post("/admin/readers/new",
               data=new_payload(username=PREFIX + "03", real_name="测试读者丙",
                                reader_no=""),
               follow_redirects=False)
        row_c = reader_row(PREFIX + "03")
        check("自动生成的证号不与现有冲突", row_c is not None, f"→ {row_c['reader_no']}")
        # 把证号改成已存在的应被拒
        msg = act(c, f"/admin/readers/{row_c['reader_id']}/edit",
                  base_form(PREFIX + "03", reader_no="R2026001"),
                  f"/admin/readers/{row_c['reader_id']}/edit")
        check("编辑时重复证号被拒", "已被占用" in msg, f"→ {msg[:56]}")

        check.section("用户名唯一性（编辑）")
        msg = act(c, f"/admin/readers/{row_c['reader_id']}/edit",
                  base_form(PREFIX + "03", username="reader01"),
                  f"/admin/readers/{row_c['reader_id']}/edit")
        check("改成他人用户名被拒", "已被占用" in msg, f"→ {msg[:56]}")
        c.post(f"/admin/readers/{row_c['reader_id']}/edit",
               data=base_form(PREFIX + "03", username=PREFIX + "03"), follow_redirects=False)
        check("保持自己用户名可通过", reader_row(PREFIX + "03") is not None)

        check.section("权限：读者不能进入读者管理")
        c.post("/logout", follow_redirects=False)
        c.post("/login", data={"username": "reader02", "password": "reader123"},
               follow_redirects=False)
        for path in ["/admin/readers", "/admin/readers/new", "/admin/readers/1/edit"]:
            check(f"读者访问 {path} 被拒", c.get(path).status_code == 403)
        c.post("/admin/readers/1/user-status", data={"status": "DISABLED"},
               follow_redirects=False)
        check("读者无法禁用他人账号",
              db.query_value("SELECT status FROM sys_user WHERE user_id = 1") == "ACTIVE")
        c.post("/logout", follow_redirects=False)

        check.section("读者自助注册")
        reg_username = PREFIX + "reg01"
        reg_data = {
            "username": reg_username,
            "real_name": "自助注册读者",
            "phone": "13900000088",
            "password": "regpass88",
            "confirm_password": "regpass88",
            "role": "ADMIN",          # 伪造成管理员角色，必须被忽略
            "max_borrow": "20",       # 伪造借阅上限，必须被忽略
        }
        with CSRFClient(app, raise_server_exceptions=False) as reg:
            reg.get("/register")
            bad = dict(reg_data, confirm_password="different")
            reg.post("/register", data=bad, follow_redirects=False)
            msg = " ".join(flashes(reg.get("/").text))
            check("两次密码不一致被拒", "两次输入的密码不一致" in msg, f"→ {msg[:56]}")

            reg.post("/register", data=dict(reg_data, password="123",
                                            confirm_password="123"),
                     follow_redirects=False)
            msg = " ".join(flashes(reg.get("/").text))
            check("密码过短被拒", "至少 6 位" in msg, f"→ {msg[:56]}")

            reg.post("/register", data=dict(reg_data, username="admin"),
                     follow_redirects=False)
            msg = " ".join(flashes(reg.get("/").text))
            check("已存在用户名被拒", "已被占用" in msg, f"→ {msg[:56]}")

            ok = reg.post("/register", data=reg_data, follow_redirects=False)
            check("注册成功跳转首页",
                  ok.status_code == 303 and ok.headers.get("location") == "/",
                  f"→ {ok.status_code} {ok.headers.get('location')}")
            home = reg.get("/")
            check("注册后自动登录进入读者首页",
                  "你好，自助注册读者" in home.text, f"→ {home.status_code}")
            check("注册后已登录再访问 /register 回首页",
                  reg.get("/register", follow_redirects=False).status_code == 303)

            row_reg = reader_row(reg_username)
            check("注册生成 sys_user + reader 成对记录", row_reg is not None)
            if row_reg:
                check("注册角色固定为 READER（伪造字段无效）",
                      db.query_value(
                          "SELECT role FROM sys_user WHERE user_id = %s",
                          (row_reg["user_id"],)) == "READER")
                check("注册账号状态 ACTIVE、读者证 NORMAL",
                      row_reg["user_status"] == "ACTIVE"
                      and row_reg["status"] == "NORMAL")
                check("注册默认借阅上限为 5（伪造字段无效）",
                      row_reg["max_borrow"] == 5, f"→ {row_reg['max_borrow']}")
                check("注册自动生成读者证号",
                      row_reg["reader_no"].startswith("R2026"),
                      f"→ {row_reg['reader_no']}")
                check("注册日期为当天、有效期为 3 年",
                      db.query_value(
                          "SELECT DATEDIFF(expire_date, CURDATE()) FROM reader "
                          "WHERE reader_id = %s", (row_reg["reader_id"],)) == 1095)
                check("注册密码以 bcrypt 存储",
                      row_reg["password_hash"].startswith("$2b$")
                      and "regpass88" not in row_reg["password_hash"])
                check("注册写入操作日志",
                      db.query_value(
                          "SELECT COUNT(*) FROM operation_log WHERE action = "
                          "'READER_REGISTER' AND target_id = %s",
                          (str(row_reg["reader_id"]),)) >= 1)
            reg.post("/logout", follow_redirects=False)
            check("注册的账号可用新密码登录",
                  can_login(reg, reg_username, "regpass88"))
            reg.post("/register", data=dict(reg_data, real_name="重复注册"),
                     follow_redirects=False)
            msg = " ".join(flashes(reg.get("/").text))
            check("重复注册同名账号被拒", "已被占用" in msg, f"→ {msg[:56]}")

        check.section("注册限流")
        from app.services import auth_service as auth_mod
        fake_ip = "10.99.99.99"
        auth_mod._register_hits.clear()
        try:
            for _ in range(auth_mod.REGISTER_LIMIT):
                auth_mod.register_rate_limit(fake_ip)
            blocked = False
            try:
                auth_mod.register_rate_limit(fake_ip)
            except BusinessError as exc:
                blocked = exc.status == 429 and "频繁" in exc.message
            check("同一 IP 注册提交超过阈值被限流", blocked)
        finally:
            auth_mod._register_hits.clear()

        check.section("数据一致性")
        check("无孤儿账号（有账号必有档案）",
              db.query_value(
                  "SELECT COUNT(*) FROM sys_user u WHERE u.role = 'READER' "
                  "AND NOT EXISTS (SELECT 1 FROM reader r WHERE r.user_id = u.user_id)") == 0)
        check("无孤儿档案（有档案必有账号）",
              db.query_value(
                  "SELECT COUNT(*) FROM reader r WHERE NOT EXISTS "
                  "(SELECT 1 FROM sys_user u WHERE u.user_id = r.user_id)") == 0)
        bad = db.query_value(
            "SELECT COUNT(*) FROM book b WHERE b.available_copies <> "
            "b.total_copies - (SELECT COUNT(*) FROM borrow_record r "
            "                  WHERE r.book_id = b.book_id AND r.active_flag = 1)")
        check("全库库存守恒", bad == 0, f"不守恒 {bad} 本")
        over = db.query_value(
            "SELECT COUNT(*) FROM reader r WHERE (SELECT COUNT(*) FROM borrow_record b "
            "WHERE b.reader_id = r.reader_id AND b.active_flag = 1) > r.max_borrow")
        check("无读者超出借阅上限", over == 0, f"超限 {over} 位")

    cleanup()
    print("\n测试数据已清理")
    return check.summary()


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
