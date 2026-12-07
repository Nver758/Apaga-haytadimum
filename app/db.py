"""SQLite տվյալների բազա (WAL)՝ migration-ներով և transaction օգնականներով։"""
import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .timeutil import now_iso

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_local = threading.local()


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


class DB:
    """Բարակ շերտ sqlite3-ի վրա։ Յուրաքանչյուր thread-ի համար առանձին կապ։"""

    def __init__(self, path):
        self.path = path

    @property
    def conn(self):
        key = f"conn_{self.path}"
        c = getattr(_local, key, None)
        if c is None:
            c = connect(self.path)
            setattr(_local, key, c)
        return c

    def close(self):
        key = f"conn_{self.path}"
        c = getattr(_local, key, None)
        if c is not None:
            c.close()
            setattr(_local, key, None)

    def q(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql, params=()):
        return self.conn.execute(sql, params).fetchone()

    def val(self, sql, params=()):
        r = self.conn.execute(sql, params).fetchone()
        return r[0] if r else None

    def x(self, sql, params=()):
        return self.conn.execute(sql, params)

    @contextmanager
    def tx(self, immediate=True):
        """Transaction․ ներդրված կանչերը օգտագործում են SAVEPOINT։"""
        c = self.conn
        if c.in_transaction:
            name = f"sp_{id(object())}"
            c.execute(f"SAVEPOINT {name}")
            try:
                yield c
                c.execute(f"RELEASE {name}")
            except BaseException:
                c.execute(f"ROLLBACK TO {name}")
                c.execute(f"RELEASE {name}")
                raise
            return
        c.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise

    # --- settings ---
    def get_setting(self, key, default=None):
        r = self.one("SELECT value_json FROM settings WHERE key=?", (key,))
        return json.loads(r[0]) if r else default

    def set_setting(self, key, value, actor=None):
        self.x(
            "INSERT INTO settings(key,value_json,updated_at,updated_by) VALUES(?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
            (key, json.dumps(value, ensure_ascii=False), now_iso(), actor),
        )

    def next_counter(self, name):
        with self.tx():
            self.x("INSERT INTO counters(name,value) VALUES(?,0) ON CONFLICT(name) DO NOTHING", (name,))
            self.x("UPDATE counters SET value=value+1 WHERE name=?", (name,))
            return self.val("SELECT value FROM counters WHERE name=?", (name,))


def migrate(db: DB):
    c = db.conn
    c.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
    applied = {r[0] for r in c.execute("SELECT version FROM schema_migrations")}
    done = []
    for f in sorted(MIGRATIONS_DIR.glob("*.sql")):
        v = f.stem
        if v in applied:
            continue
        sql = f.read_text(encoding="utf-8")
        c.execute("BEGIN IMMEDIATE")
        try:
            for stmt in _split_sql(sql):
                c.execute(stmt)
            c.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(?,?)", (v, now_iso()))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        done.append(v)
    return done


def _split_sql(sql):
    lines = [l for l in sql.splitlines() if not l.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def audit(db, actor_type, actor_id, action, target="", details=None, ip=None):
    db.x(
        "INSERT INTO audit_log(actor_type,actor_id,action,target,details_json,ip,created_at) VALUES(?,?,?,?,?,?,?)",
        (actor_type, actor_id, action, target, json.dumps(details or {}, ensure_ascii=False), ip, now_iso()),
    )


def loads(s, default=None):
    if s is None:
        return default
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return default


def dumps(o):
    return json.dumps(o, ensure_ascii=False)
