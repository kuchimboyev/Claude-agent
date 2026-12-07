import os
import sqlite3

# Render'da DATA_DIR=/data (Disk mount path) qilib qo'yilsa, baza qayta ishga tushganda ham saqlanadi.
# Tekin tarifda disk yo'q: baza vaqtincha bo'ladi (qayta ishga tushganda tozalanadi).
_DIR = os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
os.makedirs(_DIR, exist_ok=True)
PATH = os.path.join(_DIR, "yordamchi.db")
_c = sqlite3.connect(PATH)
_c.row_factory = sqlite3.Row

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS owners(user_id INTEGER PRIMARY KEY, name TEXT, username TEXT,
    joined TEXT DEFAULT CURRENT_TIMESTAMP, connected INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS owner_settings(owner_id INTEGER, key TEXT, value TEXT, PRIMARY KEY(owner_id, key));
CREATE TABLE IF NOT EXISTS keywords(id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER, word TEXT, norm TEXT,
    added TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(owner_id, norm));
CREATE TABLE IF NOT EXISTS connections(conn_id TEXT PRIMARY KEY, user_id INTEGER, enabled INTEGER, can_reply INTEGER,
    updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS contacts(owner_id INTEGER, chat_id INTEGER, name TEXT, username TEXT,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP, greeted INTEGER DEFAULT 0, state TEXT DEFAULT 'none',
    reminded INTEGER DEFAULT 0, known INTEGER DEFAULT 0, PRIMARY KEY(owner_id, chat_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER, chat_id INTEGER,
    msg_id INTEGER, conn_id TEXT, from_id INTEGER, is_owner INTEGER, kind TEXT, text TEXT, link INTEGER,
    edited INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, ts TEXT DEFAULT CURRENT_TIMESTAMP, file_id TEXT);
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
    owner_id INTEGER, chat_id INTEGER, action TEXT, details TEXT);
CREATE TABLE IF NOT EXISTS groups(chat_id INTEGER PRIMARY KEY, title TEXT, owner_id INTEGER, active INTEGER DEFAULT 1,
    is_admin INTEGER DEFAULT 0, clean_ads INTEGER DEFAULT 1, clean_service INTEGER DEFAULT 1,
    save_deleted INTEGER DEFAULT 1, added TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS group_deleted(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, owner_id INTEGER,
    from_id INTEGER, from_name TEXT, kind TEXT, text TEXT, reason TEXT, file_id TEXT, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS ix_msg ON messages(owner_id, chat_id, msg_id);
CREATE INDEX IF NOT EXISTS ix_log ON log(owner_id, chat_id, action);
"""


def init():
    _c.executescript(SCHEMA)
    _c.commit()


def run(sql, a=()):
    cur = _c.execute(sql, a)
    _c.commit()
    return cur.lastrowid


def one(sql, a=()):
    return _c.execute(sql, a).fetchone()


def all_(sql, a=()):
    return _c.execute(sql, a).fetchall()


def log(owner_id, chat_id, action, details=""):
    run("INSERT INTO log(owner_id, chat_id, action, details) VALUES(?,?,?,?)", (owner_id, chat_id, action, details))
    print(f"[{action}] owner={owner_id} chat={chat_id} {str(details)[:90]}")


# ---- umumiy (hamma uchun) sozlamalar: majburiy obuna kanallari va h.k.
def get_global(key, default=""):
    r = one("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default


def set_global(key, value):
    run("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, value))


# ---- har bir foydalanuvchining (biznes egasining) o'z sozlamalari
def get_owner_setting(owner_id, key, default=""):
    r = one("SELECT value FROM owner_settings WHERE owner_id=? AND key=?", (owner_id, key))
    return r["value"] if r else default


def set_owner_setting(owner_id, key, value):
    run("INSERT OR REPLACE INTO owner_settings(owner_id, key, value) VALUES(?,?,?)", (owner_id, key, value))


def recent(owner_id, chat_id, action, seconds):
    """Shu egasi/chat uchun shu harakat oxirgi `seconds` soniya ichida bo'lganmi (takrorlanmasligi uchun)."""
    r = one("SELECT 1 FROM log WHERE owner_id=? AND chat_id=? AND action=? "
            "AND (strftime('%s','now') - strftime('%s', ts)) < ?", (owner_id, chat_id, action, seconds))
    return r is not None


def add_keyword(owner_id, word, norm):
    """True — qo'shildi, False — allaqachon bor, None — bo'sh."""
    if not norm:
        return None
    if one("SELECT 1 FROM keywords WHERE owner_id=? AND norm=?", (owner_id, norm)):
        return False
    run("INSERT INTO keywords(owner_id, word, norm) VALUES(?,?,?)", (owner_id, word, norm))
    return True


def touch_contact(owner_id, chat_id, name=None, username=None, known=False):
    run("INSERT INTO contacts(owner_id, chat_id, name, username, known) VALUES(?,?,?,?,?) "
        "ON CONFLICT(owner_id, chat_id) DO UPDATE SET name=COALESCE(excluded.name, name), "
        "username=COALESCE(excluded.username, username), known=MAX(known, excluded.known)",
        (owner_id, chat_id, name, username, int(known)))


def save_message(owner_id, chat_id, msg_id, conn_id, from_id, is_owner, kind, text, link, edited=False, file_id=None):
    run("INSERT INTO messages(owner_id, chat_id, msg_id, conn_id, from_id, is_owner, kind, text, link, edited, file_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (owner_id, chat_id, msg_id, conn_id, from_id, int(is_owner), kind, text, int(link), int(edited), file_id))


def cleanup(days=7):
    """Maxfiylik va hajm uchun: eski xabarlar va jurnal yozuvlarini o'chiradi."""
    run("DELETE FROM messages WHERE ts < datetime('now', ?)", (f"-{int(days)} days",))
    run("DELETE FROM log WHERE ts < datetime('now', ?)", (f"-{int(days)} days",))
    run("DELETE FROM group_deleted WHERE ts < datetime('now', ?)", (f"-{int(days)} days",))
