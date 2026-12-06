import os
import sqlite3

# Barcha harakatlar shu bazada saqlanadi.
# Render'da DATA_DIR=/data (Disk mount path) qilib qo'yiladi, shunda baza qayta ishga tushganda ham saqlanadi.
# Kompyuterda DATA_DIR bo'lmasa, baza kod yonida turadi.
_DIR = os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
os.makedirs(_DIR, exist_ok=True)
PATH = os.path.join(_DIR, "biznes.db")
_c = sqlite3.connect(PATH)
_c.row_factory = sqlite3.Row

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS keywords(id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT, norm TEXT UNIQUE,
    added TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS connections(conn_id TEXT PRIMARY KEY, user_id INTEGER, enabled INTEGER, can_reply INTEGER,
    updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS contacts(chat_id INTEGER PRIMARY KEY, name TEXT, username TEXT,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP, greeted INTEGER DEFAULT 0, state TEXT DEFAULT 'none',
    reminded INTEGER DEFAULT 0, known INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, msg_id INTEGER,
    conn_id TEXT, from_id INTEGER, is_owner INTEGER, kind TEXT, text TEXT, link INTEGER,
    edited INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
    chat_id INTEGER, action TEXT, details TEXT);
"""


def init():
    _c.executescript(SCHEMA)
    cols = [r["name"] for r in _c.execute("PRAGMA table_info(messages)")]
    if "file_id" not in cols:  # eski baza uchun: media file_id si saqlanadi
        _c.execute("ALTER TABLE messages ADD COLUMN file_id TEXT")
    _c.commit()


def run(sql, a=()):
    cur = _c.execute(sql, a)
    _c.commit()
    return cur.lastrowid


def one(sql, a=()):
    return _c.execute(sql, a).fetchone()


def all_(sql, a=()):
    return _c.execute(sql, a).fetchall()


def log(chat_id, action, details=""):
    run("INSERT INTO log(chat_id, action, details) VALUES(?,?,?)", (chat_id, action, details))
    print(f"[{action}] chat={chat_id} {str(details)[:90]}")


def get_setting(key, default=""):
    r = one("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default


def set_setting(key, value):
    run("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))


def recent(chat_id, action, seconds):
    """Shu chatda shu harakat oxirgi `seconds` soniya ichida bo'lganmi (ketma-ket takrorlanmasligi uchun)."""
    r = one("SELECT 1 FROM log WHERE chat_id=? AND action=? AND (strftime('%s','now') - strftime('%s', ts)) < ?",
            (chat_id, action, seconds))
    return r is not None


def add_keyword(word, norm):
    """True — qo'shildi, False — allaqachon bor, None — bo'sh."""
    if not norm:
        return None
    if one("SELECT 1 FROM keywords WHERE norm=?", (norm,)):
        return False
    run("INSERT INTO keywords(word, norm) VALUES(?,?)", (word, norm))
    return True


def touch_contact(chat_id, name=None, username=None, known=False):
    run("INSERT INTO contacts(chat_id, name, username, known) VALUES(?,?,?,?) "
        "ON CONFLICT(chat_id) DO UPDATE SET name=COALESCE(excluded.name, name), "
        "username=COALESCE(excluded.username, username), known=MAX(known, excluded.known)",
        (chat_id, name, username, int(known)))


def save_message(chat_id, msg_id, conn_id, from_id, is_owner, kind, text, link, edited=False, file_id=None):
    run("INSERT INTO messages(chat_id, msg_id, conn_id, from_id, is_owner, kind, text, link, edited, file_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (chat_id, msg_id, conn_id, from_id, int(is_owner), kind, text, int(link), int(edited), file_id))
