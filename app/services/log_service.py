"""审计日志。

关键写操作必须与业务处于同一事务：业务回滚则日志一并回滚，
保证「有操作必有记录、无操作必无记录」。

界面侧要做两件事，都在这里做完再交给模板：
  1. **翻译**：`action` / `target_type` 是机器可读的英文常量，
     直接展示会得到 `BORROW`、`borrow_record` 这种让人看不懂的东西；
  2. **拆解 detail**：库里存的是 `k=v k=v` 的紧凑串，拆成
     `[(键, 值), …]` 后模板才能渲染成小标签，而不是一大坨看不清的文字。
"""

import json
import re
from datetime import datetime

from .. import db
from ..errors import BusinessError
from ..sorting import LOG_SORTER, page_window

DETAIL_MAX = 1000

# 动作 → 中文。未登记的动作原样显示（新增动作时不会因为漏配而丢行）。
ACTION_LABEL = {
    "INIT": "初始化数据",
    "LOGIN": "登录",
    "LOGIN_FAIL": "登录失败",
    "LOGOUT": "退出",
    "CHANGE_PASSWORD": "修改密码",
    "BORROW": "借书",
    "RETURN": "还书",
    "RENEW": "续借",
    "MARK_LOST": "登记遗失",
    "MARK_DAMAGED": "登记损坏",
    "PAY_FINE": "缴纳罚款",
    "BOOK_CREATE": "新增图书",
    "BOOK_UPDATE": "修改图书",
    "BOOK_DELETE": "删除图书",
    "BOOK_ON_SHELF": "上架",
    "BOOK_OFF_SHELF": "下架",
    "STOCK_ADJUST": "库存调整",
    "AUTHOR_CREATE": "新增作者",
    "AUTHOR_UPDATE": "修改作者",
    "AUTHOR_DELETE": "删除作者",
    "CATEGORY_CREATE": "新增类别",
    "CATEGORY_UPDATE": "修改类别",
    "CATEGORY_DELETE": "删除类别",
    "READER_CREATE": "新增读者",
    "READER_REGISTER": "读者自助注册",
    "READER_UPDATE": "修改读者",
    "READER_DELETE": "删除读者",
    "READER_STATUS": "读者证状态",
    "USER_STATUS": "账号状态",
    "RESET_PASSWORD": "重置密码",
    # 历史数据兼容：早期版本把状态值拼进了动作名（READER_FROZEN 等），
    # 新写入统一用 READER_STATUS / USER_STATUS + detail 里的状态值。
    # 这几个键只为让旧日志仍然显示中文、仍能被「读者」分组筛到。
    "READER_NORMAL": "解冻读者证",
    "READER_FROZEN": "冻结读者证",
    "ACCOUNT_ACTIVE": "启用账号",
    "ACCOUNT_DISABLED": "禁用账号",
}

# 动作语义分组，用于「按类型筛选」，比让人记住 20 个常量友好
ACTION_GROUP = {
    "借还": ("BORROW", "RETURN", "RENEW", "MARK_LOST", "MARK_DAMAGED"),
    "罚款": ("PAY_FINE",),
    "图书": ("BOOK_CREATE", "BOOK_UPDATE", "BOOK_DELETE",
             "BOOK_ON_SHELF", "BOOK_OFF_SHELF", "STOCK_ADJUST"),
    "作者/类别": ("AUTHOR_CREATE", "AUTHOR_UPDATE", "AUTHOR_DELETE",
                  "CATEGORY_CREATE", "CATEGORY_UPDATE", "CATEGORY_DELETE"),
    "读者": ("READER_CREATE", "READER_REGISTER", "READER_UPDATE", "READER_DELETE",
             "READER_STATUS", "USER_STATUS", "RESET_PASSWORD",
             # 历史动作名，见 ACTION_LABEL 的说明
             "READER_NORMAL", "READER_FROZEN",
             "ACCOUNT_ACTIVE", "ACCOUNT_DISABLED"),
    "登录": ("LOGIN", "LOGIN_FAIL", "LOGOUT", "CHANGE_PASSWORD"),
    "系统": ("INIT",),
}

TARGET_LABEL = {
    "book": "图书",
    "book_embedding": "图书向量",
    "borrow_record": "借阅记录",
    "fine_record": "罚款记录",
    "reader": "读者",
    "sys_user": "账号",
    "author": "作者",
    "category": "类别",
    "operation_log": "日志",
    "DATABASE": "数据库",
}

# 能直接跳到详情页的对象类型：键是 target_type，值是 URL 模板
TARGET_LINK = {
    "book": "/books/{id}",
    "borrow_record": "/admin/borrows?kw={id}",
}

# detail 里的枚举值也翻一下，否则读起来还是 `reason=PURCHASE`
DETAIL_VALUE_LABEL = {
    "PURCHASE": "新购入库",
    "RETURNED": "归还入库",
    "DAMAGED": "破损注销",
    "LOST": "盘点丢失",
    "OTHER": "其他",
    "OVERDUE": "逾期",
    "COUNTER": "柜台代缴",
    "ONLINE": "读者自助",
    "ON_SHELF": "在架",
    "OFF_SHELF": "已下架",
    "ACTIVE": "正常",
    "DISABLED": "已禁用",
    "NORMAL": "正常",
    "FROZEN": "已冻结",
    "BORROWED": "在借",
}

_PAIR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*?)(?=\s+[A-Za-z_][A-Za-z0-9_]*=|$)", re.S)


def parse_detail(detail):
    """把 `k=v k=v` 拆成 [(键, 值)]。

    用正则按「下一个 `key=`」切分，而不是简单 split(' ')：
    `title=三体 total=4→6` 里书名可能带空格（"The C Programming Language"），
    空格切分会把值切碎。旧格式（`total 4→6` 没写等号）也靠这条规则兼容——
    裸词会被归到前一个键的值里，不会丢内容。

    种子脚本写的是一条 JSON（`{"books": 100, "readers": 26}`），
    与 `k=v` 是两种格式，这里一并识别：否则整串 JSON 会原样塞进一个标签，
    在表格里挤成一行看不清。
    """
    if not detail:
        return []
    text = detail.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return [
                {"key": str(k), "value": str(v), "label": DETAIL_VALUE_LABEL.get(str(v), str(v))}
                for k, v in data.items()
            ]
    pairs = []
    for key, value in _PAIR_RE.findall(text):
        value = value.strip()
        if not value:
            continue
        pairs.append({
            "key": key,
            "value": value,
            "label": DETAIL_VALUE_LABEL.get(value, value),
        })
    if not pairs:
        # 没有任何 k=v 的旧记录，原样展示，不吞掉信息
        return [{"key": "", "value": text, "label": text}]
    return pairs



def write(cur, user_id, action, target_type=None, target_id=None, detail=None, ip=None):
    """在调用方的事务里写一条日志（cur 必须来自 db.transaction()）。"""
    if detail is not None:
        detail = detail[:DETAIL_MAX]
    cur.execute(
        "INSERT INTO operation_log (user_id, action, target_type, target_id, detail, ip) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (
            user_id,
            action,
            target_type,
            None if target_id is None else str(target_id)[:40],
            detail,
            ip,
        ),
    )


def record(user_id, action, target_type=None, target_id=None, detail=None, ip=None):
    """独立记录（登录失败等没有业务事务的场景），失败不能影响主流程。"""
    try:
        with db.transaction() as cur:
            write(cur, user_id, action, target_type, target_id, detail, ip)
    except Exception:
        pass


def _decorate(row):
    """补上模板要用的展示字段（中文标签、可跳转链接、拆解后的详情）。"""
    row["action_label"] = ACTION_LABEL.get(row["action"], row["action"])
    row["target_label"] = TARGET_LABEL.get(
        row["target_type"] or "", row["target_type"] or ""
    )
    template = TARGET_LINK.get(row["target_type"] or "")
    row["target_url"] = (
        template.format(id=row["target_id"])
        if template and row["target_id"] else None
    )
    row["detail_pairs"] = parse_detail(row.get("detail"))
    return row


def recent(limit=20):
    """首页/看板用的小列表：只要最新若干条，不做筛选。"""
    return [
        _decorate(r)
        for r in db.query_all(
            "SELECT l.log_id, l.action, l.target_type, l.target_id, l.detail, "
            "       l.created_at, u.username, u.real_name "
            "FROM operation_log l "
            "LEFT JOIN sys_user u ON u.user_id = l.user_id "
            "ORDER BY l.log_id DESC LIMIT %s",
            (limit,),
        )
    ]


def _clean_date(value, label):
    """把 YYYY-MM-DD 校验为真正存在的日期；非法值直接给可读提示。

    不校验的后果是「静默空结果」：`created_at >= 'abc'` 在严格模式下
    变成一次恒假的比较，页面显示"没有符合条件"，用户分不清是输错了
    还是确实没数据（实测 `/admin/logs?date_from=abc` 返回 200 空列表）。
    """
    if not value:
        return None
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise BusinessError(
            f"{label}格式应为 YYYY-MM-DD", hint=f"当前值：{value}"
        ) from None


def _filter_clause(keyword, group, target_type, date_from, date_to):
    where, params = [], {}
    date_from = _clean_date(date_from, "开始日期")
    date_to = _clean_date(date_to, "结束日期")
    if date_from and date_to and date_from > date_to:
        raise BusinessError(
            "开始日期不能晚于结束日期",
            hint=f"{date_from} → {date_to}",
        )
    if keyword:
        from .book_service import _escape_like

        where.append(
            "(l.detail LIKE %(kw)s OR l.target_id LIKE %(kw)s"
            " OR u.username LIKE %(kw)s OR u.real_name LIKE %(kw)s)"
        )
        params["kw"] = f"%{_escape_like(keyword)}%"
    if group and group in ACTION_GROUP:
        actions = ACTION_GROUP[group]
        marks = ",".join([f"%(a{i})s" for i in range(len(actions))])
        where.append(f"l.action IN ({marks})")
        for i, act in enumerate(actions):
            params[f"a{i}"] = act
    if target_type:
        where.append("l.target_type = %(tt)s")
        params["tt"] = target_type
    if date_from:
        where.append("l.created_at >= %(dfrom)s")
        params["dfrom"] = date_from.isoformat()
    if date_to:
        # 用「小于次日零点」而不是 DATE(created_at) <= %s：
        # 后者对列做了函数运算，idx_log_action_time 会失效
        where.append("l.created_at < DATE_ADD(%(dto)s, INTERVAL 1 DAY)")
        params["dto"] = date_to.isoformat()
    return where, params


def search(keyword=None, group=None, target_type=None, date_from=None,
           date_to=None, sort=None, dir=None, page=1, page_size=50):
    """日志查询：筛选 + 排序 + 分页。"""
    where, params = _filter_clause(keyword, group, target_type, date_from, date_to)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    total = db.query_value(
        "SELECT COUNT(*) AS n FROM operation_log l "
        "LEFT JOIN sys_user u ON u.user_id = l.user_id" + where_sql,
        params, default=0,
    )
    win = page_window(total, page, page_size)
    key, dirn, order = LOG_SORTER.resolve(sort, dir)

    rows = db.query_all(
        "SELECT l.log_id, l.action, l.target_type, l.target_id, l.detail, "
        "       l.created_at, u.username, u.real_name "
        "FROM operation_log l "
        "LEFT JOIN sys_user u ON u.user_id = l.user_id" + where_sql +
        " ORDER BY " + order +
        " LIMIT %(limit)s OFFSET %(offset)s",
        dict(params, limit=win["page_size"], offset=win["offset"]),
    )
    return {
        "rows": [_decorate(r) for r in rows],
        "sort": key,
        "dir": dirn,
        **win,
    }


def filter_options():
    """筛选下拉的可选值：只列库里真实出现过的动作分组与对象类型。"""
    actions = [r["action"] for r in db.query_all(
        "SELECT DISTINCT action FROM operation_log ORDER BY action LIMIT 200"
    )]
    groups = [
        {"value": name, "label": name, "count": sum(1 for a in actions if a in members)}
        for name, members in ACTION_GROUP.items()
        if any(a in members for a in actions)
    ]
    targets = db.query_all(
        "SELECT target_type AS value, COUNT(*) AS count FROM operation_log "
        "WHERE target_type IS NOT NULL GROUP BY target_type ORDER BY count DESC"
    )
    for t in targets:
        t["label"] = TARGET_LABEL.get(t["value"], t["value"])
    return {"groups": groups, "targets": targets}
