# -*- coding: utf-8 -*-
"""SQLite 存储层：账号、商品、订单、政策切片、会话、消息、工单、分析查询。"""
import datetime
import json
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR.parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "ecommerce.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS account (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL,
    level TEXT DEFAULT '普通会员',
    tenant_id INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS product (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price REAL NOT NULL,
    rating REAL NOT NULL,
    stock INTEGER NOT NULL,
    sales INTEGER NOT NULL,
    tags TEXT,
    specs TEXT,
    description TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    order_no TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    product_name TEXT NOT NULL,
    category TEXT NOT NULL,
    amount REAL NOT NULL,
    quantity INTEGER NOT NULL,
    status TEXT NOT NULL,
    order_date TEXT NOT NULL,
    city TEXT NOT NULL,
    logistics TEXT
);
CREATE TABLE IF NOT EXISTS policy_chunk (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_title TEXT NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    keywords TEXT,
    token_vec TEXT
);
CREATE TABLE IF NOT EXISTS conversation (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    agent_type TEXT NOT NULL,
    title TEXT NOT NULL,
    intent TEXT,
    sentiment TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    state_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS message (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    intent TEXT,
    entities TEXT,
    sentiment TEXT,
    sources TEXT,
    tool_calls TEXT,
    feedback TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS ticket (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'pending',
    sentiment TEXT,
    assignee TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS analytics_query (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    question TEXT NOT NULL,
    intent TEXT,
    sql_text TEXT,
    summary TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS auth_token (
    token TEXT PRIMARY KEY,
    account_id INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS aftersale (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no TEXT NOT NULL,
    account_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    reason TEXT,
    aftersale_no TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS badcase (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER,
    account_id INTEGER,
    question TEXT,
    reply TEXT,
    intent TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    failure_type TEXT,
    cluster_key TEXT,
    promoted_case_id INTEGER,
    decided_at TEXT,
    decided_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
-- L5-2：策略版本化（prompt / 工具描述 / 路由规则）基线与实验变体
CREATE TABLE IF NOT EXISTS policy_version (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    version TEXT NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'baseline',
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
-- L5-2：实验分流记录（account 哈希到变体，便于按变体聚合指标）
CREATE TABLE IF NOT EXISTS experiment_assignment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    experiment_key TEXT NOT NULL,
    variant TEXT NOT NULL,
    bucket INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
-- L5-3：单账户单日 token 预算与用量
CREATE TABLE IF NOT EXISTS usage_budget (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    UNIQUE(account_id, date)
);
-- L5-5：租户与审计
CREATE TABLE IF NOT EXISTS tenant (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    quota_tokens INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER,
    tenant_id INTEGER,
    action TEXT NOT NULL,
    question TEXT,
    intent TEXT,
    variant TEXT,
    meta TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=5)
    conn.row_factory = sqlite3.Row
    # B1：开启 WAL 并发读写，busy_timeout 避免 database is locked
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def transaction():
    """B4：关键多表写入包成一个事务，中途失败整体回滚，不留脏数据。"""
    return _connect()


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(SCHEMA)
        # 旧库平滑迁移：补齐后加列
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversation)").fetchall()}
        if "state_json" not in cols:
            conn.execute("ALTER TABLE conversation ADD COLUMN state_json TEXT")
        if "state_version" not in cols:
            conn.execute("ALTER TABLE conversation ADD COLUMN state_version INTEGER NOT NULL DEFAULT 0")
        acc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(account)").fetchall()}
        if "tenant_id" not in acc_cols:
            conn.execute("ALTER TABLE account ADD COLUMN tenant_id INTEGER NOT NULL DEFAULT 1")
        tenant_cols = {r["name"] for r in conn.execute("PRAGMA table_info(tenant)").fetchall()}
        if "status" not in tenant_cols:
            conn.execute("ALTER TABLE tenant ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        bc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(badcase)").fetchall()}
        for col, ddl in (("status", "TEXT NOT NULL DEFAULT 'pending'"),
                          ("failure_type", "TEXT"),
                          ("cluster_key", "TEXT"),
                          ("promoted_case_id", "INTEGER"),
                          ("decided_at", "TEXT"),
                          ("decided_by", "TEXT")):
            if col not in bc_cols:
                conn.execute(f"ALTER TABLE badcase ADD COLUMN {col} {ddl}")
        # 默认租户
        conn.execute("INSERT OR IGNORE INTO tenant (id, name, quota_tokens) VALUES (1, 'default', 0)")


# ---------- 账号 ----------
def upsert_account(username: str, display_name: str, level: str = "普通会员",
                   tenant_id: int = 1) -> int:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO account (username, display_name, level, tenant_id) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(username) DO UPDATE SET display_name=excluded.display_name, level=excluded.level",
            (username, display_name, level, tenant_id),
        )
        row = conn.execute("SELECT id FROM account WHERE username=?", (username,)).fetchone()
        return row["id"] if row else 0


def list_accounts() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT id, username, display_name, level, tenant_id FROM account ORDER BY id").fetchall()
    return [dict(r) for r in rows]


def get_account(account_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM account WHERE id=?", (account_id,)).fetchone()
    return dict(row) if row else None


def get_account_by_username(username: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM account WHERE username=?", (username,)).fetchone()
    return dict(row) if row else None


# ---------- 商品 ----------
def add_product(name, category, price, rating, stock, sales, tags, specs, description) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO product (name, category, price, rating, stock, sales, tags, specs, description) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (name, category, price, rating, stock, sales,
             json.dumps(tags, ensure_ascii=False), json.dumps(specs, ensure_ascii=False), description),
        )


def list_products(category: str = None, keyword: str = None,
                  min_price: float = None, max_price: float = None) -> list[dict]:
    sql = "SELECT * FROM product WHERE 1=1"
    params: list = []
    if category:
        sql += " AND category=?"
        params.append(category)
    if min_price is not None:
        sql += " AND price>=?"
        params.append(min_price)
    if max_price is not None:
        sql += " AND price<=?"
        params.append(max_price)
    if keyword:
        sql += " AND (name LIKE ? OR tags LIKE ? OR description LIKE ?)"
        like = f"%{keyword}%"
        params += [like, like, like]
    sql += " ORDER BY sales DESC"
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_product_dict(r) for r in rows]


def get_product(product_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM product WHERE id=?", (product_id,)).fetchone()
    return _product_dict(row) if row else None


def _product_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["tags"] = json.loads(d["tags"] or "[]")
    d["specs"] = json.loads(d["specs"] or "{}")
    return d


def categories() -> list[str]:
    with _connect() as conn:
        rows = conn.execute("SELECT DISTINCT category FROM product ORDER BY category").fetchall()
    return [r["category"] for r in rows]


# ---------- 订单 ----------
def add_order(order_no, user_id, product_name, category, amount, quantity,
              status, order_date, city, logistics) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO orders (order_no, user_id, product_name, category, amount, quantity, status, order_date, city, logistics) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (order_no, user_id, product_name, category, amount, quantity, status,
             order_date, city, json.dumps(logistics, ensure_ascii=False)),
        )


def get_order(order_no: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["logistics"] = json.loads(d["logistics"] or "[]")
    return d


def list_orders(user_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM orders WHERE user_id=? ORDER BY order_date DESC", (user_id,)).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["logistics"] = json.loads(d["logistics"] or "[]")
        result.append(d)
    return result


def query_orders(sql: str, params: list = None) -> list[dict]:
    """只读报表查询，由 nl2sql 模板生成。"""
    with _connect() as conn:
        rows = conn.execute(sql, params or []).fetchall()
    return [dict(r) for r in rows]


# ---------- 政策切片 ----------
def add_policy_chunk(doc_title, category, content, keywords, token_vec) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO policy_chunk (doc_title, category, content, keywords, token_vec) VALUES (?,?,?,?,?)",
            (doc_title, category, content, keywords, json.dumps(token_vec, ensure_ascii=False)),
        )


def all_policy_chunks() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM policy_chunk").fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["token_vec"] = json.loads(d["token_vec"] or "{}")
        result.append(d)
    return result


# ---------- 会话与消息 ----------
def create_conversation(conv_id, user_id, agent_type, title) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO conversation (id, user_id, agent_type, title) VALUES (?,?,?,?)",
            (conv_id, user_id, agent_type, title),
        )


def list_conversations(user_id: int, agent_type: str = None, tenant_id: int = None) -> list[dict]:
    sql = ("SELECT c.*, (SELECT COUNT(*) FROM message m WHERE m.conversation_id=c.id) AS msg_count "
           "FROM conversation c WHERE c.user_id=?")
    params: list = [user_id]
    if agent_type:
        sql += " AND c.agent_type=?"
        params.append(agent_type)
    if tenant_id is not None:
        # 双保险：即便 user_id 被串号，也要求该账号归属同一租户
        sql += " AND EXISTS(SELECT 1 FROM account a WHERE a.id=c.user_id AND a.tenant_id=?)"
        params.append(tenant_id)
    sql += " ORDER BY c.updated_at DESC"
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_conversation(conv_id: str, tenant_id: int = None) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM conversation WHERE id=?", (conv_id,)).fetchone()
    if not row:
        return None
    if tenant_id is not None:
        acc = get_account(row["user_id"])
        if not acc or acc.get("tenant_id") != tenant_id:
            return None
    return dict(row)


DEFAULT_SESSION = {"order_no": None, "negative_turns": 0, "escalated": False}


def get_session_state(conv_id: str) -> dict:
    """读取会话持久化状态；不存在或损坏时返回默认态。"""
    with _connect() as conn:
        row = conn.execute("SELECT state_json FROM conversation WHERE id=?", (conv_id,)).fetchone()
    if not row or not row["state_json"]:
        return dict(DEFAULT_SESSION)
    try:
        state = json.loads(row["state_json"])
        return {**DEFAULT_SESSION, **(state or {})}
    except json.JSONDecodeError:
        return dict(DEFAULT_SESSION)


def save_session_state(conv_id: str, state: dict) -> None:
    # B2：state_version 单调递增，作为乐观锁版本号，后续可做 CAS 冲突检测
    with _connect() as conn:
        conn.execute(
            "UPDATE conversation SET state_json=?, state_version=state_version+1, "
            "updated_at=datetime('now','localtime') WHERE id=?",
            (json.dumps(state, ensure_ascii=False), conv_id),
        )


def touch_conversation(conv_id, title=None, intent=None, sentiment=None, status=None) -> None:
    fields, params = [], []
    if title:
        fields.append("title=?"); params.append(title)
    if intent:
        fields.append("intent=?"); params.append(intent)
    if sentiment:
        fields.append("sentiment=?"); params.append(sentiment)
    if status:
        fields.append("status=?"); params.append(status)
    fields.append("updated_at=datetime('now','localtime')")
    params.append(conv_id)
    with _connect() as conn:
        conn.execute(f"UPDATE conversation SET {', '.join(fields)} WHERE id=?", params)


def add_message(conv_id, role, content, intent=None, entities=None, sentiment=None,
                sources=None, tool_calls=None) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO message (conversation_id, role, content, intent, entities, sentiment, sources, tool_calls) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (conv_id, role, content, intent,
             json.dumps(entities or {}, ensure_ascii=False), sentiment,
             json.dumps(sources or [], ensure_ascii=False),
             json.dumps(tool_calls or [], ensure_ascii=False)),
        )
        return cur.lastrowid


def list_messages(conv_id: str, tenant_id: int = None) -> list[dict]:
    if tenant_id is not None and get_conversation(conv_id, tenant_id) is None:
        return []
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM message WHERE conversation_id=? ORDER BY id", (conv_id,)).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        for k in ("entities", "sources", "tool_calls"):
            d[k] = json.loads(d[k] or "[]" if k != "entities" else "{}")
        result.append(d)
    return result


def get_last_user_message(conv_id: str) -> dict | None:
    """取该会话最近一条用户消息（点踩挂在助手消息上时回填原始问题）。"""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM message WHERE conversation_id=? AND role='user' "
            "ORDER BY id DESC LIMIT 1", (conv_id,)).fetchone()
    return dict(row) if row else None


def recent_turns(conv_id: str, limit: int = 3) -> list[tuple[str, str]]:
    """取最近 N 轮 (用户问题, 助手回答)，按时间正序返回。

    供 ReAct 层拼多轮上下文；未成对的最后一条 user 消息丢弃，避免悬空问句。
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM message WHERE conversation_id=? "
            "AND role IN ('user','assistant') ORDER BY id DESC LIMIT ?",
            (conv_id, limit * 2),
        ).fetchall()
    pairs: list[tuple[str, str]] = []
    cur_q: str | None = None
    for r in reversed(rows):
        if r["role"] == "user":
            cur_q = r["content"]
        elif cur_q is not None:
            pairs.append((cur_q, r["content"]))
            cur_q = None
    return pairs[-limit:]


def get_message(message_id: int, tenant_id: int = None) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM message WHERE id=?", (message_id,)).fetchone()
    if not row:
        return None
    if tenant_id is not None and get_conversation(row["conversation_id"], tenant_id) is None:
        return None
    d = dict(row)
    for k in ("entities", "sources", "tool_calls"):
        d[k] = json.loads(d[k] or "[]" if k != "entities" else "{}")
    return d


def set_feedback(message_id: int, feedback: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE message SET feedback=? WHERE id=?", (feedback, message_id))


# ---------- 工单 ----------
def add_ticket(conv_id, summary, priority, sentiment) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO ticket (conversation_id, summary, priority, sentiment) VALUES (?,?,?,?)",
            (conv_id, summary, priority, sentiment),
        )
        return cur.lastrowid


def list_tickets(status: str = None, tenant_id: int = None) -> list[dict]:
    sql = ("SELECT t.* FROM ticket t "
           "JOIN conversation c ON c.id=t.conversation_id "
           "JOIN account a ON a.id=c.user_id WHERE 1=1")
    params: list = []
    if status:
        sql += " AND t.status=?"
        params.append(status)
    if tenant_id is not None:
        sql += " AND a.tenant_id=?"
        params.append(tenant_id)
    sql += " ORDER BY t.updated_at DESC"
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def update_ticket(ticket_id: int, status: str, assignee: str = None) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE ticket SET status=?, assignee=COALESCE(?, assignee), updated_at=datetime('now','localtime') WHERE id=?",
            (status, assignee, ticket_id),
        )


# ---------- 分析查询 ----------
def add_analytics_query(user_id, question, intent, sql_text, summary) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO analytics_query (user_id, question, intent, sql_text, summary) VALUES (?,?,?,?,?)",
            (user_id, question, intent, sql_text, summary),
        )


def list_analytics_history(user_id: int, limit: int = 10, tenant_id: int = None) -> list[dict]:
    sql = "SELECT * FROM analytics_query WHERE user_id=?"
    params: list = [user_id]
    if tenant_id is not None:
        sql += " AND EXISTS(SELECT 1 FROM account a WHERE a.id=user_id AND a.tenant_id=?)"
        params.append(tenant_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


# ---------- 会话令牌（A1 轻量鉴权）----------
def create_token(token: str, account_id: int, expires_at: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO auth_token (token, account_id, expires_at) VALUES (?,?,?)",
            (token, account_id, expires_at),
        )


def get_token_account(token: str) -> dict | None:
    if not token:
        return None
    with _connect() as conn:
        row = conn.execute(
            "SELECT a.* FROM auth_token t JOIN account a ON a.id=t.account_id "
            "WHERE t.token=? AND t.expires_at > datetime('now','localtime')",
            (token,),
        ).fetchone()
    return dict(row) if row else None


def revoke_token(token: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM auth_token WHERE token=?", (token,))


# ---------- 售后幂等（B3）----------
def add_aftersale(order_no: str, account_id: int, action: str, reason: str,
                  aftersale_no: str | None = None) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO aftersale (order_no, account_id, action, reason, aftersale_no) "
            "VALUES (?,?,?,?,?)",
            (order_no, account_id, action, reason, aftersale_no),
        )
        return cur.lastrowid


def find_aftersale(order_no: str, within_hours: int = 24) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM aftersale WHERE order_no=? "
            "AND created_at >= datetime('now','localtime', ?) ORDER BY id DESC LIMIT 1",
            (order_no, f"-{within_hours} hours"),
        ).fetchone()
    return dict(row) if row else None


# ---------- 负反馈 badcase 池（E5 / L5-1 反馈闭环）----------
def normalize_fingerprint(text: str) -> str:
    """问题归一化指纹：去标点/空白/大小写，用于相似负反馈聚类。"""
    import re
    return re.sub(r"\s+", "", re.sub(r"[^\w\u4e00-\u9fff]", "", (text or "").lower()))


def add_badcase(message_id: int | None, account_id: int, question: str,
                reply: str, intent: str, failure_type: str = "OTHER") -> int:
    cluster_key = normalize_fingerprint(question)
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO badcase (message_id, account_id, question, reply, intent, failure_type, cluster_key) "
            "VALUES (?,?,?,?,?,?,?)",
            (message_id, account_id, question, reply, intent, failure_type, cluster_key),
        )
        return cur.lastrowid


def list_badcase(status: str | None = None, limit: int = 50,
                 account_id: int | None = None, tenant_id: int | None = None) -> list[dict]:
    sql = "SELECT b.* FROM badcase b WHERE 1=1"
    params: list = []
    if status:
        sql += " AND b.status=?"
        params.append(status)
    if account_id is not None:
        sql += " AND b.account_id=?"
        params.append(account_id)
    if tenant_id is not None:
        sql += " AND EXISTS(SELECT 1 FROM account a WHERE a.id=b.account_id AND a.tenant_id=?)"
        params.append(tenant_id)
    sql += " ORDER BY b.id DESC LIMIT ?"
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def decide_badcase(badcase_id: int, status: str, decided_by: str,
                   failure_type: str | None = None, promoted_case_id: int | None = None) -> bool:
    """状态流转：pending → confirmed / rejected；confirmed → promoted。"""
    fields, params = ["status=?", "decided_at=datetime('now','localtime')", "decided_by=?"], \
        [status, decided_by]
    if failure_type is not None:
        fields.append("failure_type=?"); params.append(failure_type)
    if promoted_case_id is not None:
        fields.append("promoted_case_id=?"); params.append(promoted_case_id)
    params.append(badcase_id)
    with _connect() as conn:
        cur = conn.execute(f"UPDATE badcase SET {', '.join(fields)} WHERE id=?", params)
        return cur.rowcount > 0


# ---------- L5-2 策略版本化 ----------
def add_policy_version(kind: str, version: str, content: str,
                       status: str = "experiment", note: str = "") -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO policy_version (kind, version, content, status, note) VALUES (?,?,?,?,?)",
            (kind, version, content, status, note),
        )
        return cur.lastrowid


def list_policy_versions(kind: str | None = None) -> list[dict]:
    sql = "SELECT * FROM policy_version WHERE 1=1"
    params: list = []
    if kind:
        sql += " AND kind=?"; params.append(kind)
    sql += " ORDER BY id DESC"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def set_policy_version_status(version_id: int, status: str) -> bool:
    with _connect() as conn:
        cur = conn.execute("UPDATE policy_version SET status=? WHERE id=?", (status, version_id))
        return cur.rowcount > 0


def get_active_policy(kind: str) -> dict | None:
    """取该 kind 当前生效（baseline 或 accepted）的最新版本。"""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM policy_version WHERE kind=? AND status IN ('baseline','accepted') "
            "ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
        return dict(row) if row else None


# ---------- L5-2 实验分流记录 ----------
def record_assignment(account_id: int, experiment_key: str, variant: str, bucket: int) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO experiment_assignment (account_id, experiment_key, variant, bucket) "
            "VALUES (?,?,?,?)", (account_id, experiment_key, variant, bucket),
        )


def list_assignments(experiment_key: str | None = None) -> list[dict]:
    sql = "SELECT * FROM experiment_assignment WHERE 1=1"
    params: list = []
    if experiment_key:
        sql += " AND experiment_key=?"; params.append(experiment_key)
    sql += " ORDER BY id DESC"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ---------- L5-3 token 预算 ----------
def add_usage(account_id: int, prompt_tokens: int, completion_tokens: int) -> None:
    today = datetime.date.today().isoformat()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO usage_budget (account_id, date, prompt_tokens, completion_tokens, calls) "
            "VALUES (?,?,?,?,1) "
            "ON CONFLICT(account_id, date) DO UPDATE SET prompt_tokens=prompt_tokens+excluded.prompt_tokens, "
            "completion_tokens=completion_tokens+excluded.completion_tokens, calls=calls+1",
            (account_id, today, prompt_tokens, completion_tokens),
        )


def get_budget(account_id: int) -> dict:
    today = datetime.date.today().isoformat()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM usage_budget WHERE account_id=? AND date=?", (account_id, today)).fetchone()
    if not row:
        return {"date": today, "prompt_tokens": 0, "completion_tokens": 0, "calls": 0}
    return dict(row)


# ---------- L5-5 租户与审计 ----------
def list_tenants() -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM tenant ORDER BY id").fetchall()]


def get_tenant(tenant_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM tenant WHERE id=?", (tenant_id,)).fetchone()
        return dict(row) if row else None


def create_tenant(name: str, quota_tokens: int = 0) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO tenant (name, quota_tokens, status) VALUES (?, ?, 'active')",
            (name, quota_tokens),
        )
        return cur.lastrowid


def add_audit(account_id: int | None, tenant_id: int | None, action: str,
              question: str = "", intent: str = "", variant: str = "", meta: dict | None = None) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO audit_log (account_id, tenant_id, action, question, intent, variant, meta) "
            "VALUES (?,?,?,?,?,?,?)",
            (account_id, tenant_id, action, question, intent, variant,
             json.dumps(meta or {}, ensure_ascii=False)),
        )


def list_audit(limit: int = 100, tenant_id: int = None) -> list[dict]:
    sql = "SELECT * FROM audit_log WHERE 1=1"
    params: list = []
    if tenant_id is not None:
        sql += " AND tenant_id=?"
        params.append(tenant_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        d["meta"] = json.loads(d["meta"] or "{}")
        result.append(d)
    return result
