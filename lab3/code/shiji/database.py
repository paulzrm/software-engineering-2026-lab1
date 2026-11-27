"""SQLite repositories, transactions, uniqueness constraints and auditing."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .domain import Conflict, Forbidden, NotFound, require, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
 password TEXT NOT NULL, admin INTEGER NOT NULL DEFAULT 0,
 restricted INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0,
 score INTEGER NOT NULL DEFAULT 100 CHECK(score BETWEEN 0 AND 100)
);
CREATE TABLE IF NOT EXISTS sessions (
 token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
 expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
 id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users,
 digest TEXT NOT NULL, suffix TEXT NOT NULL, private INTEGER NOT NULL,
 size INTEGER NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS verifications (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
 name TEXT NOT NULL, student TEXT NOT NULL, asset INTEGER REFERENCES media,
 state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', created INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS student_binding
 ON verifications(student) WHERE state='approved';
CREATE UNIQUE INDEX IF NOT EXISTS user_binding
 ON verifications(user_id) WHERE state='approved';
CREATE UNIQUE INDEX IF NOT EXISTS pending_verification
 ON verifications(user_id) WHERE state='pending';
CREATE TABLE IF NOT EXISTS products (
 id INTEGER PRIMARY KEY, seller INTEGER NOT NULL REFERENCES users,
 title TEXT NOT NULL, category TEXT NOT NULL, description TEXT NOT NULL,
 price INTEGER NOT NULL, state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
 images TEXT NOT NULL DEFAULT '[]', version INTEGER NOT NULL DEFAULT 1,
 published INTEGER, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS banned_words (word TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS reservations (
 id INTEGER PRIMARY KEY, buyer INTEGER NOT NULL REFERENCES users,
 product INTEGER NOT NULL REFERENCES products, state TEXT NOT NULL,
 created INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS effective_intent
 ON reservations(buyer,product) WHERE state IN ('active','locked');
CREATE TABLE IF NOT EXISTS invitations (
 id INTEGER PRIMARY KEY, reservation INTEGER NOT NULL REFERENCES reservations,
 product INTEGER NOT NULL REFERENCES products, deadline INTEGER NOT NULL,
 state TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS current_invitation
 ON invitations(product) WHERE state='current';
CREATE TABLE IF NOT EXISTS trades (
 id INTEGER PRIMARY KEY, product INTEGER NOT NULL REFERENCES products,
 buyer INTEGER NOT NULL REFERENCES users, seller INTEGER NOT NULL REFERENCES users,
 invitation INTEGER UNIQUE NOT NULL REFERENCES invitations,
 price INTEGER NOT NULL, deadline INTEGER NOT NULL, state TEXT NOT NULL,
 buyer_ok INTEGER NOT NULL DEFAULT 0, seller_ok INTEGER NOT NULL DEFAULT 0,
 created INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS single_lock ON trades(product)
 WHERE state IN ('locked','buyer_confirmed','seller_confirmed','disputed');
CREATE TABLE IF NOT EXISTS messages (
 id INTEGER PRIMARY KEY, reservation INTEGER NOT NULL REFERENCES reservations,
 author INTEGER NOT NULL REFERENCES users, content TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS credit_events (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
 trade_id INTEGER REFERENCES trades, kind TEXT NOT NULL,
 source TEXT UNIQUE NOT NULL, created INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0,
 amount INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS credit_revisions (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, before_score INTEGER NOT NULL,
 after_score INTEGER NOT NULL, reason TEXT NOT NULL, actor INTEGER NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS quiz_attempts (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
 local_date TEXT NOT NULL, questions TEXT NOT NULL, answers TEXT,
 submitted INTEGER NOT NULL DEFAULT 0, correct INTEGER, UNIQUE(user_id,local_date)
);
CREATE TABLE IF NOT EXISTS cases (
 id INTEGER PRIMARY KEY, reporter INTEGER NOT NULL REFERENCES users,
 accused INTEGER NOT NULL REFERENCES users, target_type TEXT NOT NULL,
 target INTEGER NOT NULL, explanation TEXT NOT NULL, evidence TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending', summary TEXT NOT NULL DEFAULT '',
 deadline INTEGER, decision TEXT, reason TEXT NOT NULL DEFAULT '', decided INTEGER,
 appealed INTEGER NOT NULL DEFAULT 0, appeal_text TEXT,
 UNIQUE(reporter,target_type,target)
);
CREATE TABLE IF NOT EXISTS votes (
 case_id INTEGER NOT NULL REFERENCES cases, voter INTEGER NOT NULL REFERENCES users,
 choice TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(case_id,voter)
);
CREATE TABLE IF NOT EXISTS views (
 product INTEGER NOT NULL REFERENCES products, user_id INTEGER NOT NULL REFERENCES users,
 seen INTEGER NOT NULL, PRIMARY KEY(product,user_id)
);
CREATE TABLE IF NOT EXISTS audit (
 id INTEGER PRIMARY KEY, actor INTEGER, action TEXT NOT NULL, object_type TEXT NOT NULL,
 object_id INTEGER, result TEXT NOT NULL, detail TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
 actor INTEGER NOT NULL REFERENCES users, action TEXT NOT NULL, request_key TEXT NOT NULL,
 fingerprint TEXT NOT NULL, response TEXT NOT NULL,
 PRIMARY KEY(actor,action,request_key)
);
CREATE INDEX IF NOT EXISTS product_search ON products(state,category,price);
CREATE INDEX IF NOT EXISTS event_window ON credit_events(user_id,kind,created);
CREATE INDEX IF NOT EXISTS audit_search ON audit(actor,created,action);
"""


class Database:
    """Open a fresh connection per operation, including each desktop action."""

    def __init__(self, root, clock=utc_now):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "shiji.sqlite3"
        self.clock = clock
        with closing(self.connect()) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)

    def connect(self):
        """Foreign keys are per connection; enable before any transaction."""
        connection = sqlite3.connect(self.path, timeout=20)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def transaction(self):
        """BEGIN IMMEDIATE serializes writers, including expiry and acceptance."""
        connection = self.connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except sqlite3.IntegrityError as exc:
            connection.rollback()
            raise Conflict("重复记录或唯一约束冲突") from exc
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def row(connection, table, identifier):
        """Identifiers are internal constants; never interpolate user table names."""
        allowed = {
            "users",
            "media",
            "products",
            "reservations",
            "invitations",
            "trades",
            "cases",
            "verifications",
            "quiz_attempts",
            "credit_events",
        }
        require(table in allowed, "未知数据表")
        result = connection.execute(f"SELECT * FROM {table} WHERE id=?", (identifier,)).fetchone()
        if result is None:
            raise NotFound("记录不存在")
        return dict(result)

    def audit(self, connection, actor, action, kind, identifier, detail="", result="ok"):
        """Only store safe summaries, never passwords, tokens or evidence paths."""
        connection.execute(
            "INSERT INTO audit(actor,action,object_type,object_id,result,detail,created) "
            "VALUES(?,?,?,?,?,?,?)",
            (actor, action, kind, identifier, result, detail, self.clock()),
        )

    def actor(self, connection, token, verified=False, admin=False, fresh=False):
        """Always reload current permissions, even for an existing session."""
        digest = hashlib.sha256(str(token).encode()).hexdigest()
        row = connection.execute(
            "SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id "
            "WHERE s.token_hash=? AND s.expires>?",
            (digest, self.clock()),
        ).fetchone()
        require(row is not None, "请先登录或会话已过期", Forbidden)
        actor = dict(row)
        require(not verified or actor["verified"], "请先完成校园卡认证", Forbidden)
        require(not admin or actor["admin"], "仅管理员可操作", Forbidden)
        require(not fresh or not actor["restricted"], "账号限制开展新业务", Forbidden)
        return actor

    @staticmethod
    def fingerprint(payload):
        """Canonical payload identifies same-key/different-parameter misuse."""
        data = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        return hashlib.sha256(data).hexdigest()

    def replay(self, connection, actor, action, key, payload):
        """Replay must happen before current-state guards, after authentication."""
        require(isinstance(key, str) and 1 <= len(key) <= 100, "幂等键长度1～100")
        row = connection.execute(
            "SELECT * FROM requests WHERE actor=? AND action=? AND request_key=?",
            (actor, action, key),
        ).fetchone()
        if row is None:
            return None
        require(row["fingerprint"] == self.fingerprint(payload), "幂等键参数冲突", Conflict)
        return json.loads(row["response"])

    def remember(self, connection, actor, action, key, payload, response):
        """Write the replay result in the same transaction as business changes."""
        connection.execute(
            "INSERT INTO requests VALUES(?,?,?,?,?)",
            (actor, action, key, self.fingerprint(payload), json.dumps(response)),
        )
