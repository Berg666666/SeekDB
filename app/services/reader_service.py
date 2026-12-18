"""读者档案与登录账号的维护。

一个「读者」在数据库里是两条记录：`sys_user`（登录账号）+ `reader`（借阅档案），
两者用 `uk_reader_user` 一对一绑定（外键 ON DELETE CASCADE）。
所以建/删读者必须**成对操作，且在同一事务里**，否则会留下能登录但没档案的
孤儿账号（或反过来，有档案但永远无法登录）。

两个独立的开关，语义不同，不要混为一谈：
  sys_user.status  ACTIVE / DISABLED  → 能不能登录
  reader.status    NORMAL / FROZEN    → 能不能借书（仍可归还、可登录查看）

删除策略：`fk_br_reader` 是 ON DELETE RESTRICT，有借阅历史就删不掉。
这里先查引用数给出可读提示，引导管理员改用「冻结 + 禁用」，
因为借阅历史是审计证据，不能为了删一个账号而丢失。
"""

from datetime import datetime, timedelta

import pymysql

from .. import db
from ..errors import BusinessError
from ..security import hash_password
from . import log_service

DEFAULT_PASSWORD = "reader123"
MAX_BORROW_MIN, MAX_BORROW_MAX = 1, 20
READER_PAGE_SIZE = 20
READER_STATUS_LABEL = {"NORMAL": "正常", "FROZEN": "已冻结"}
USER_STATUS_LABEL = {"ACTIVE": "正常", "DISABLED": "已禁用"}


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------
def get_reader(reader_id):
    """编辑页需要：账号信息 + 档案信息 + 借阅概况。"""
    row = db.query_one(
        """
        SELECT r.reader_id, r.user_id, r.reader_no, r.max_borrow, r.status,
               r.register_date, r.expire_date,
               u.username, u.real_name, u.phone, u.status AS user_status,
               (SELECT COUNT(*) FROM borrow_record b
                 WHERE b.reader_id = r.reader_id AND b.active_flag = 1) AS active_borrow,
               (SELECT COUNT(*) FROM borrow_record b
                 WHERE b.reader_id = r.reader_id) AS total_borrow,
               (SELECT COUNT(*) FROM borrow_record b
                 WHERE b.reader_id = r.reader_id AND b.active_flag = 1
                   AND b.due_date < CURDATE()) AS overdue_borrow,
               (SELECT COALESCE(SUM(f.amount), 0) FROM fine_record f
                 JOIN borrow_record b2 ON b2.borrow_id = f.borrow_id
                WHERE b2.reader_id = r.reader_id AND f.status = 'UNPAID') AS unpaid_fine
        FROM reader r JOIN sys_user u ON u.user_id = r.user_id
        WHERE r.reader_id = %s
        """,
        (reader_id,),
    )
    if not row:
        return None
    row["recent_borrows"] = db.query_all(
        "SELECT borrow_id, book_title, borrow_date, due_date, return_date, "
        "       status, active_flag, overdue_days "
        "FROM v_borrow_summary WHERE reader_id = %s "
        "ORDER BY active_flag DESC, borrow_id DESC LIMIT 10",
        (reader_id,),
    )
    return row


def search_readers(keyword=None, status=None, user_status=None, sort=None, dir=None,
                   page=1, page_size=READER_PAGE_SIZE):
    """维护列表：支持按证号/姓名/用户名搜索，按证件状态与账号状态筛选。

    排序走 `sorting.READER_SORTER` 白名单，默认按证号升序——
    读者证号是柜台找人时唯一能顺着念出来的键。

    分页与其他列表一致：先按同一组筛选条件算总数，再取当前页；
    否则「第 2 页」既没有总数也拿不到按钮状态。
    """
    from ..services.book_service import _escape_like
    from ..sorting import READER_SORTER, page_window

    where, params = [], {}
    if keyword:
        where.append(
            "(reader_no LIKE %(kw)s OR reader_name LIKE %(kw)s"
            " OR username LIKE %(kw)s)"
        )
        params["kw"] = f"%{_escape_like(keyword)}%"
    if status in READER_STATUS_LABEL:
        where.append("reader_status = %(st)s")
        params["st"] = status
    if user_status in USER_STATUS_LABEL:
        where.append("user_status = %(us)s")
        params["us"] = user_status

    key, dirn, order = READER_SORTER.resolve(sort, dir)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    total = db.query_value(
        "SELECT COUNT(*) AS n FROM v_reader_admin" + where_sql, params, default=0
    )
    win = page_window(total, page, page_size)

    sql = (
        "SELECT reader_id, user_id, username, reader_no, reader_name, phone, "
        "       max_borrow, reader_status, user_status, register_date, expire_date, "
        "       active_borrow, total_borrow, overdue_borrow, unpaid_fine, "
        "       (expire_date < CURDATE()) AS is_expired "
        "FROM v_reader_admin" + where_sql +
        " ORDER BY " + order +
        " LIMIT %(limit)s OFFSET %(offset)s"
    )
    rows = db.query_all(
        sql, dict(params, limit=win["page_size"], offset=win["offset"])
    )
    return {"rows": rows, "sort": key, "dir": dirn, **win}


# ---------------------------------------------------------------------------
# 入参校验
# ---------------------------------------------------------------------------
def _text(value, label, max_len, required=True):
    text = (value or "").strip()
    if not text:
        if required:
            raise BusinessError(f"{label}不能为空")
        return None
    if len(text) > max_len:
        raise BusinessError(f"{label}最多 {max_len} 个字符")
    return text


def _to_int(value, label, minimum, maximum, default=None):
    raw = ("" if value is None else str(value)).strip()
    if not raw:
        if default is None:
            raise BusinessError(f"{label}不能为空")
        return default
    try:
        number = int(raw)
    except ValueError:
        raise BusinessError(f"{label}必须是整数") from None
    if number < minimum or number > maximum:
        raise BusinessError(f"{label}必须在 {minimum}~{maximum} 之间")
    return number


def _parse_date(value, label):
    raw = ("" if value is None else str(value)).strip()
    if not raw:
        raise BusinessError(f"{label}不能为空")
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise BusinessError(f"{label}格式应为 YYYY-MM-DD") from None


def _check_username(username, exclude_user_id=None, cur=None):
    if not username:
        raise BusinessError("用户名不能为空")
    if len(username) < 3 or len(username) > 50:
        raise BusinessError("用户名长度应为 3~50 个字符")
    if not all(ch.isalnum() or ch in "_.-" for ch in username):
        raise BusinessError("用户名只能包含字母、数字、下划线、点和短横线")
    sql = "SELECT user_id FROM sys_user WHERE username = %s"
    params = [username]
    if exclude_user_id:
        sql += " AND user_id <> %s"
        params.append(exclude_user_id)
    if cur is not None:
        # 在事务内必须复用调用方的游标：另取一条连接会多占一个池连接，
        # 池很小时（SEEKDB_POOL_SIZE=1）直接把自己卡死到超时。
        cur.execute(sql, tuple(params))
        exists = cur.fetchone()
    else:
        exists = db.query_one(sql, tuple(params))
    if exists:
        raise BusinessError(f"用户名「{username}」已被占用")
    return username


def _check_password(password):
    if not password:
        raise BusinessError("初始密码不能为空")
    if len(password) < 6:
        raise BusinessError("密码至少 6 位")
    if len(password.encode("utf-8")) > 72:
        raise BusinessError("密码过长：bcrypt 最多支持 72 字节（约 24 个汉字）")
    return password


def db_today():
    """以数据库时间为准，避免 Windows 应用与 WSL 数据库时钟跨日不一致。"""
    return db.query_value("SELECT CURDATE() AS today")


def _check_dates(register_date, expire_date, today=None, unchanged_expire=None):
    if expire_date <= register_date:
        raise BusinessError("证件有效期必须晚于注册日期")
    today = today or db_today()
    # 编辑已过期读者时，不改动原有效期应允许保存其他字段；
    # 主动把有效期改到过去仍然拒绝。
    if expire_date <= today and expire_date != unchanged_expire:
        raise BusinessError("证件有效期必须是将来日期，否则读者立刻无法借书")
    return register_date, expire_date


def _generate_reader_no(cur=None, today=None):
    """读证号规则：R + 4 位年份 + 3 位序号，如 R2026027。

    取当年已有的最大序号 +1，不使用 COUNT(*)：删过中间记录后 COUNT 会重复。
    cur 用于事务内复用调用方的连接（见 _check_username 的说明）。
    """
    today = today or db_today()
    prefix = f"R{today.year}"
    sql = "SELECT reader_no FROM reader WHERE reader_no LIKE %s"
    if cur is not None:
        cur.execute(sql, (prefix + "%",))
        rows = cur.fetchall()
    else:
        rows = db.query_all(sql, (prefix + "%",))
    biggest = 0
    for row in rows:
        tail = row["reader_no"][len(prefix):]
        if tail.isdigit():
            biggest = max(biggest, int(tail))
    return f"{prefix}{biggest + 1:03d}"


def _check_max_borrow_against_active(cur, reader_id, max_borrow):
    """上限不能调到比当前在借数还低，否则「在借 ≤ 上限」这条不变量当场被破坏。"""
    cur.execute(
        "SELECT COUNT(*) AS n FROM borrow_record "
        "WHERE reader_id = %s AND active_flag = 1",
        (reader_id,),
    )
    active = cur.fetchone()["n"]
    if max_borrow < active:
        raise BusinessError(
            f"该读者当前有 {active} 册在借，借阅上限不能低于 {active}"
        )
    return active


# ---------------------------------------------------------------------------
# 新增读者（建账号 + 建档案，同一事务）
# ---------------------------------------------------------------------------
def create_reader(form, operator_id, ip=None):
    username = _check_username(_text(form.get("username"), "用户名", 50))
    real_name = _text(form.get("real_name"), "姓名", 50)
    phone = _text(form.get("phone"), "联系电话", 20, required=False)
    password = _check_password((form.get("password") or "").strip() or DEFAULT_PASSWORD)
    max_borrow = _to_int(form.get("max_borrow"), "借阅上限",
                         MAX_BORROW_MIN, MAX_BORROW_MAX, default=5)
    register_date = _parse_date(form.get("register_date"), "注册日期")
    expire_date = _parse_date(form.get("expire_date"), "证件有效期")
    today = db_today()
    _check_dates(register_date, expire_date, today)

    reader_no = _text(form.get("reader_no"), "读者证号", 20, required=False)
    auto_reader_no = not reader_no
    reader_status = (form.get("status") or "NORMAL").strip()
    user_status = (form.get("user_status") or "ACTIVE").strip()
    if reader_status not in READER_STATUS_LABEL:
        raise BusinessError("读者证状态参数无效")
    if user_status not in USER_STATUS_LABEL:
        raise BusinessError("账号状态参数无效")

    hashed_password = hash_password(password)
    last_error = None
    for attempt in range(3):
        try:
            with db.transaction() as cur:
                _check_username(username, cur=cur)
                candidate = (
                    _generate_reader_no(cur, today) if auto_reader_no else reader_no
                )
                cur.execute(
                    "SELECT reader_id FROM reader WHERE reader_no = %s", (candidate,)
                )
                if cur.fetchone():
                    raise BusinessError(f"读者证号「{candidate}」已存在")

                cur.execute(
                    "INSERT INTO sys_user (username, password_hash, role, real_name, phone, status) "
                    "VALUES (%s, %s, 'READER', %s, %s, %s)",
                    (username, hashed_password, real_name, phone, user_status),
                )
                user_id = cur.lastrowid
                cur.execute(
                    "INSERT INTO reader (user_id, reader_no, max_borrow, status, "
                    "                    register_date, expire_date) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (user_id, candidate, max_borrow, reader_status,
                     register_date, expire_date),
                )
                reader_id = cur.lastrowid
                log_service.write(
                    cur, operator_id, "READER_CREATE", "reader", reader_id,
                    f"reader_no={candidate} username={username} max_borrow={max_borrow}", ip,
                )
            return {
                "reader_id": reader_id,
                "reader_no": candidate,
                "username": username,
                "real_name": real_name,
            }
        except pymysql.err.IntegrityError as exc:
            if not (exc.args and exc.args[0] == 1062):
                raise
            last_error = exc
            if not auto_reader_no and attempt >= 1:
                break
    raise BusinessError("用户名或读者证号已被占用，请刷新页面后重试") from last_error


# ---------------------------------------------------------------------------
# 自助注册（公开入口，角色固定为 READER）
# ---------------------------------------------------------------------------
SELF_REGISTER_MAX_BORROW = 5
SELF_REGISTER_YEARS = 3


def register_reader(form, ip=None):
    """读者自助注册：只建普通读者账号，不能指定角色/状态/借阅上限。

    与管理员新增读者一样，`sys_user` 与 `reader` 必须在同一事务成对创建；
    读者证号、注册日期与有效期由服务端生成，前端提交的角色字段一律忽略。
    """
    username = _text(form.get("username"), "用户名", 50)
    real_name = _text(form.get("real_name"), "姓名", 50)
    phone = _text(form.get("phone"), "联系电话", 20, required=False)
    password = _check_password((form.get("password") or "").strip())
    confirm = (form.get("confirm_password") or "").strip()
    if password != confirm:
        raise BusinessError("两次输入的密码不一致")

    today = db_today()
    expire_date = today + timedelta(days=365 * SELF_REGISTER_YEARS)
    hashed_password = hash_password(password)
    last_error = None

    for attempt in range(3):
        try:
            with db.transaction() as cur:
                _check_username(username, cur=cur)
                reader_no = _generate_reader_no(cur, today)
                cur.execute(
                    "INSERT INTO sys_user (username, password_hash, role, real_name, phone, status) "
                    "VALUES (%s, %s, 'READER', %s, %s, 'ACTIVE')",
                    (username, hashed_password, real_name, phone),
                )
                user_id = cur.lastrowid
                cur.execute(
                    "INSERT INTO reader (user_id, reader_no, max_borrow, status, "
                    "                    register_date, expire_date) "
                    "VALUES (%s, %s, %s, 'NORMAL', %s, %s)",
                    (user_id, reader_no, SELF_REGISTER_MAX_BORROW, today, expire_date),
                )
                reader_id = cur.lastrowid
                log_service.write(
                    cur, user_id, "READER_REGISTER", "reader", reader_id,
                    f"reader_no={reader_no} username={username}", ip,
                )
            return {
                "user_id": user_id,
                "reader_id": reader_id,
                "reader_no": reader_no,
                "username": username,
                "real_name": real_name,
                "expire_date": expire_date,
                "password_hash": hashed_password,
            }
        except pymysql.err.IntegrityError as exc:
            if not (exc.args and exc.args[0] == 1062):
                raise
            last_error = exc
    raise BusinessError("用户名或读者证号生成冲突，请稍后重试") from last_error


# ---------------------------------------------------------------------------
# 修改读者（账号 + 档案，同一事务）
# ---------------------------------------------------------------------------
def update_reader(reader_id, form, operator_id, ip=None):
    username = _text(form.get("username"), "用户名", 50)
    real_name = _text(form.get("real_name"), "姓名", 50)
    phone = _text(form.get("phone"), "联系电话", 20, required=False)
    max_borrow = _to_int(form.get("max_borrow"), "借阅上限",
                         MAX_BORROW_MIN, MAX_BORROW_MAX)
    register_date = _parse_date(form.get("register_date"), "注册日期")
    expire_date = _parse_date(form.get("expire_date"), "证件有效期")
    reader_no = _text(form.get("reader_no"), "读者证号", 20)
    reader_status = (form.get("status") or "").strip()
    user_status = (form.get("user_status") or "").strip()
    if reader_status not in READER_STATUS_LABEL:
        raise BusinessError("读者证状态参数无效")
    if user_status not in USER_STATUS_LABEL:
        raise BusinessError("账号状态参数无效")

    changed = []
    with db.transaction() as cur:
        cur.execute(
            "SELECT r.reader_id, r.user_id, r.reader_no, r.max_borrow, r.status, "
            "       r.register_date, r.expire_date, u.username, u.status AS user_status "
            "FROM reader r JOIN sys_user u ON u.user_id = r.user_id "
            "WHERE r.reader_id = %s FOR UPDATE",
            (reader_id,),
        )
        old = cur.fetchone()
        if not old:
            raise BusinessError("读者不存在", status=404)

        cur.execute("SELECT CURDATE() AS today")
        today = cur.fetchone()["today"]
        _check_dates(register_date, expire_date, today,
                     unchanged_expire=old["expire_date"])

        _check_username(username, exclude_user_id=old["user_id"], cur=cur)
        if reader_no != old["reader_no"]:
            cur.execute(
                "SELECT reader_id FROM reader WHERE reader_no = %s AND reader_id <> %s",
                (reader_no, reader_id),
            )
            if cur.fetchone():
                raise BusinessError(f"读者证号「{reader_no}」已被占用")

        active = _check_max_borrow_against_active(cur, reader_id, max_borrow)

        for label, before, after in (
            ("max_borrow", old["max_borrow"], max_borrow),
            ("credential", old["status"], reader_status),
            ("account", old["user_status"], user_status),
            ("expire", old["expire_date"], expire_date),
        ):
            if before != after:
                changed.append(f"{label} {before}→{after}")

        cur.execute(
            "UPDATE sys_user SET username = %s, real_name = %s, phone = %s, "
            "       status = %s WHERE user_id = %s",
            (username, real_name, phone, user_status, old["user_id"]),
        )
        cur.execute(
            "UPDATE reader SET reader_no = %s, max_borrow = %s, status = %s, "
            "       register_date = %s, expire_date = %s WHERE reader_id = %s",
            (reader_no, max_borrow, reader_status, register_date, expire_date, reader_id),
        )
        log_service.write(
            cur, operator_id, "READER_UPDATE", "reader", reader_id,
            f"reader_no={reader_no}"
            + (f" {'; '.join(changed)}" if changed else " 无字段变化"), ip,
        )

    return {
        "reader_id": reader_id,
        "reader_no": reader_no,
        "real_name": real_name,
        "changed": changed,
        "active_borrow": active,
    }


# ---------------------------------------------------------------------------
# 冻结 / 解冻、启用 / 禁用
# ---------------------------------------------------------------------------
def set_reader_status(reader_id, status, operator_id, ip=None):
    """读者证冻结：只影响借书，仍可登录、仍可归还。"""
    if status not in READER_STATUS_LABEL:
        raise BusinessError("读者证状态参数无效")

    with db.transaction() as cur:
        cur.execute(
            "SELECT r.status, r.reader_no, u.real_name FROM reader r "
            "JOIN sys_user u ON u.user_id = r.user_id "
            "WHERE r.reader_id = %s FOR UPDATE",
            (reader_id,),
        )
        row = cur.fetchone()
        if not row:
            raise BusinessError("读者不存在", status=404)
        if row["status"] == status:
            raise BusinessError(
                f"该读者证已经是「{READER_STATUS_LABEL[status]}」状态"
            )

        cur.execute(
            "UPDATE reader SET status = %s WHERE reader_id = %s", (status, reader_id)
        )
        cur.execute(
            "SELECT COUNT(*) AS n FROM borrow_record "
            "WHERE reader_id = %s AND active_flag = 1", (reader_id,)
        )
        active = cur.fetchone()["n"]
        log_service.write(
            cur, operator_id, "READER_STATUS", "reader", reader_id,
            f"reader_no={row['reader_no']} {row['status']}→{status} active={active}", ip,
        )

    return {
        "reader_id": reader_id,
        "reader_no": row["reader_no"],
        "real_name": row["real_name"],
        "status": status,
        "active_borrow": active,
    }


def set_user_status(reader_id, status, operator_id, ip=None):
    """账号禁用：直接不能登录。已登录者的会话在下一次请求时失效。"""
    if status not in USER_STATUS_LABEL:
        raise BusinessError("账号状态参数无效")

    with db.transaction() as cur:
        cur.execute(
            "SELECT u.user_id, u.status, u.username, u.real_name FROM reader r "
            "JOIN sys_user u ON u.user_id = r.user_id WHERE r.reader_id = %s FOR UPDATE",
            (reader_id,),
        )
        row = cur.fetchone()
        if not row:
            raise BusinessError("读者不存在", status=404)
        if row["status"] == status:
            raise BusinessError(f"该账号已经是「{USER_STATUS_LABEL[status]}」状态")

        cur.execute(
            "UPDATE sys_user SET status = %s WHERE user_id = %s",
            (status, row["user_id"]),
        )
        log_service.write(
            cur, operator_id, "USER_STATUS", "sys_user", row["user_id"],
            f"username={row['username']} {row['status']}→{status}", ip,
        )

    return {
        "reader_id": reader_id,
        "username": row["username"],
        "real_name": row["real_name"],
        "status": status,
    }


def reset_password(reader_id, new_password, operator_id, ip=None):
    password = _check_password(new_password)

    with db.transaction() as cur:
        cur.execute(
            "SELECT u.user_id, u.username FROM reader r "
            "JOIN sys_user u ON u.user_id = r.user_id WHERE r.reader_id = %s FOR UPDATE",
            (reader_id,),
        )
        row = cur.fetchone()
        if not row:
            raise BusinessError("读者不存在", status=404)

        cur.execute(
            "UPDATE sys_user SET password_hash = %s WHERE user_id = %s",
            (hash_password(password), row["user_id"]),
        )
        log_service.write(
            cur, operator_id, "RESET_PASSWORD", "sys_user", row["user_id"],
            f"username={row['username']}", ip,
        )

    return {"reader_id": reader_id, "username": row["username"]}


# ---------------------------------------------------------------------------
# 删除读者
# ---------------------------------------------------------------------------
def delete_reader(reader_id, operator_id, ip=None):
    """物理删除。

    有借阅历史时拒绝：`fk_br_reader` 是 ON DELETE RESTRICT，
    且历史记录是审计证据。引导改用「冻结读者证 + 禁用账号」。
    无历史时删 `sys_user`（`fk_reader_user` 是 CASCADE，档案随之删除），
    避免留下能登录但没有档案的孤儿账号。
    """
    with db.transaction() as cur:
        cur.execute(
            "SELECT r.user_id, r.reader_no, u.username, u.real_name FROM reader r "
            "JOIN sys_user u ON u.user_id = r.user_id WHERE r.reader_id = %s FOR UPDATE",
            (reader_id,),
        )
        row = cur.fetchone()
        if not row:
            raise BusinessError("读者不存在", status=404)

        cur.execute(
            "SELECT COUNT(*) AS n FROM borrow_record WHERE reader_id = %s", (reader_id,)
        )
        history = cur.fetchone()["n"]
        if history:
            raise BusinessError(
                f"读者「{row['real_name']}」有 {history} 条借阅历史，不能删除。"
                "请改用「冻结读者证」加「禁用账号」，历史记录会完整保留"
            )

        cur.execute("DELETE FROM sys_user WHERE user_id = %s", (row["user_id"],))
        log_service.write(
            cur, operator_id, "READER_DELETE", "reader", reader_id,
            f"reader_no={row['reader_no']} username={row['username']}", ip,
        )

    return {
        "reader_id": reader_id,
        "reader_no": row["reader_no"],
        "real_name": row["real_name"],
    }
