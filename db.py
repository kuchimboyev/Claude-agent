import os
import sqlite3

import rules

# Render'da DATA_DIR=/data (Disk mount path) qilib qo'yiladi, shunda baza qayta ishga tushganda ham saqlanadi.
# DATA_DIR bo'lmasa, baza kod yonida turadi.
_DIR = os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))
os.makedirs(_DIR, exist_ok=True)
PATH = os.path.join(_DIR, "biznes.db")
_c = sqlite3.connect(PATH)
_c.row_factory = sqlite3.Row

SCHEMA = """
-- eski (bitta foydalanuvchili) jadvallar: faqat ko'chirish uchun
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS keywords(id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT, norm TEXT UNIQUE,
    added TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS contacts(chat_id INTEGER PRIMARY KEY, name TEXT, username TEXT,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP, greeted INTEGER DEFAULT 0, state TEXT DEFAULT 'none',
    reminded INTEGER DEFAULT 0, known INTEGER DEFAULT 0);
-- umumiy
CREATE TABLE IF NOT EXISTS connections(conn_id TEXT PRIMARY KEY, user_id INTEGER, enabled INTEGER, can_reply INTEGER,
    updated TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, msg_id INTEGER,
    conn_id TEXT, from_id INTEGER, is_owner INTEGER, kind TEXT, text TEXT, link INTEGER,
    edited INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT DEFAULT CURRENT_TIMESTAMP,
    chat_id INTEGER, action TEXT, details TEXT);
-- ko'p foydalanuvchili tuzilma
CREATE TABLE IF NOT EXISTS users(user_id INTEGER PRIMARY KEY, name TEXT, username TEXT,
    created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS uset(owner INTEGER, key TEXT, value TEXT, PRIMARY KEY(owner, key));
CREATE TABLE IF NOT EXISTS rules(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, name TEXT, reply TEXT,
    enabled INTEGER DEFAULT 1, greet INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS rkw(id INTEGER PRIMARY KEY AUTOINCREMENT, rule_id INTEGER, word TEXT, norm TEXT,
    UNIQUE(rule_id, norm));
CREATE TABLE IF NOT EXISTS spamkw(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, word TEXT, norm TEXT,
    UNIQUE(owner, norm));
CREATE TABLE IF NOT EXISTS contacts2(owner INTEGER, chat_id INTEGER, name TEXT, username TEXT,
    first_seen TEXT DEFAULT CURRENT_TIMESTAMP, greeted INTEGER DEFAULT 0, state TEXT DEFAULT 'none',
    reminded INTEGER DEFAULT 0, known INTEGER DEFAULT 0, PRIMARY KEY(owner, chat_id));
CREATE TABLE IF NOT EXISTS news(id INTEGER PRIMARY KEY AUTOINCREMENT, author INTEGER, text TEXT,
    status TEXT DEFAULT 'pending', ts TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS keys(code TEXT PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, used_by INTEGER,
    used_at TEXT, active INTEGER DEFAULT 1);
"""

DEFAULT_SALOM = ("salom", "hi", "hello", "privet", "привет", "nima gap")
DEFAULT_PHONE = ("raqam", "telefon", "nomer", "tel")


def _addcol(table, col, ddl):
    cols = [r["name"] for r in _c.execute(f"PRAGMA table_info({table})")]
    if col not in cols:
        _c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def init():
    """Eski ma'lumotlar o'chmaydi: faqat yangi jadval/ustun qo'shiladi."""
    _c.executescript(SCHEMA)
    _addcol("messages", "owner", "INTEGER DEFAULT 0")
    _addcol("messages", "file_id", "TEXT")
    _addcol("messages", "prot", "INTEGER DEFAULT 0")
    _addcol("messages", "sender", "TEXT")
    _addcol("log", "owner", "INTEGER DEFAULT 0")
    _addcol("rules", "kind", "TEXT DEFAULT 'reply'")      # 'reply' yoki 'phone' (raqam so'ralganda sana tekshiruvi)
    _addcol("users", "allowed", "INTEGER DEFAULT 0")      # kalit bilan kirgan foydalanuvchi
    _addcol("contacts2", "ad", "INTEGER DEFAULT 0")       # bot reklamasi shu kontaktga ko'rsatilganmi
    _c.execute("CREATE INDEX IF NOT EXISTS ix_msg ON messages(owner, chat_id, msg_id)")
    _c.execute("CREATE INDEX IF NOT EXISTS ix_log ON log(owner, chat_id, action)")
    _c.commit()


def run(sql, a=()):
    cur = _c.execute(sql, a)
    _c.commit()
    return cur.lastrowid


def one(sql, a=()):
    return _c.execute(sql, a).fetchone()


def all_(sql, a=()):
    return _c.execute(sql, a).fetchall()


# ---------------------------------------------------------------- sozlamalar va jurnal
def uget(owner, key, default=""):
    r = one("SELECT value FROM uset WHERE owner=? AND key=?", (owner, key))
    return r["value"] if r else default


def uput(owner, key, value):
    run("INSERT OR REPLACE INTO uset(owner, key, value) VALUES(?,?,?)", (owner, key, value))


def log(owner, chat_id, action, details=""):
    run("INSERT INTO log(owner, chat_id, action, details) VALUES(?,?,?,?)", (owner, chat_id, action, details))
    print(f"[{action}] owner={owner} chat={chat_id} {str(details)[:90]}")


def recent(owner, chat_id, action, seconds):
    """Shu chatda shu harakat oxirgi `seconds` soniya ichida bo'lganmi (takrorlanmasligi uchun)."""
    r = one("SELECT 1 FROM log WHERE owner=? AND chat_id=? AND action=? "
            "AND (strftime('%s','now') - strftime('%s', ts)) < ?", (owner, chat_id, action, seconds))
    return r is not None


def count_recent(owner, action, seconds):
    return one("SELECT COUNT(*) c FROM log WHERE owner=? AND action=? AND (strftime('%s','now') - strftime('%s', ts)) < ?",
               (owner, action, seconds))["c"]


# ---------------------------------------------------------------- foydalanuvchilar va qoidalar
def add_rule_kw(rule_id, word, norm):
    """True — qo'shildi, False — allaqachon bor, None — bo'sh."""
    if not norm:
        return None
    if one("SELECT 1 FROM rkw WHERE rule_id=? AND norm=?", (rule_id, norm)):
        return False
    run("INSERT INTO rkw(rule_id, word, norm) VALUES(?,?,?)", (rule_id, word, norm))
    return True


def add_spam_kw(owner, word, norm):
    if not norm:
        return None
    if one("SELECT 1 FROM spamkw WHERE owner=? AND norm=?", (owner, norm)):
        return False
    run("INSERT INTO spamkw(owner, word, norm) VALUES(?,?,?)", (owner, word, norm))
    return True


def new_rule(owner, name, reply, greet=0, kind="reply"):
    return run("INSERT INTO rules(owner, name, reply, enabled, greet, kind) VALUES(?,?,?,1,?,?)",
               (owner, name, reply, greet, kind))


def ensure_user(uid, name=None, username=None):
    """Foydalanuvchini yaratadi/yangilaydi. Yangi bo'lsa True. Yangi foydalanuvchiga «Salomlashish» qoidasi beriladi."""
    new = one("SELECT 1 FROM users WHERE user_id=?", (uid,)) is None
    run("INSERT INTO users(user_id, name, username) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
        "name=COALESCE(excluded.name, name), username=COALESCE(excluded.username, username)", (uid, name, username))
    if not one("SELECT 1 FROM uset WHERE owner=? AND key='seeded'", (uid,)):
        if not one("SELECT 1 FROM rules WHERE owner=?", (uid,)):
            rid = new_rule(uid, "Salomlashish", "Va alaykum assalom", greet=1)
            for w in DEFAULT_SALOM:
                add_rule_kw(rid, w, rules.norm(w))
        uput(uid, "seeded", "1")
    if not uget(uid, "seeded_phone"):  # «raqam/telefon» deb so'ralganda sana tekshiruvi qoidasi
        if not one("SELECT 1 FROM rules WHERE owner=? AND kind='phone'", (uid,)):
            rid = new_rule(uid, "Telefon raqami", "", kind="phone")
            for w in DEFAULT_PHONE:
                add_rule_kw(rid, w, rules.norm(w))
        uput(uid, "seeded_phone", "1")
    return new


def touch_contact(owner, chat_id, name=None, username=None, known=False):
    run("INSERT INTO contacts2(owner, chat_id, name, username, known) VALUES(?,?,?,?,?) "
        "ON CONFLICT(owner, chat_id) DO UPDATE SET name=COALESCE(excluded.name, name), "
        "username=COALESCE(excluded.username, username), known=MAX(known, excluded.known)",
        (owner, chat_id, name, username, int(known)))


def get_contact(owner, chat_id):
    return one("SELECT * FROM contacts2 WHERE owner=? AND chat_id=?", (owner, chat_id))


def save_message(owner, chat_id, msg_id, conn_id, from_id, is_owner, kind, text, link, edited=False,
                 file_id=None, prot=False, sender=None, deleted=False):
    run("INSERT INTO messages(owner, chat_id, msg_id, conn_id, from_id, is_owner, kind, text, link, edited, "
        "file_id, prot, sender, deleted) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (owner, chat_id, msg_id, conn_id, from_id, int(is_owner), kind, text, int(link), int(edited),
         file_id, int(prot), sender, int(deleted)))


# ---------------------------------------------------------------- tozalash va statistika
def purge_old(days):
    """Eski xabarlar va jurnalni o'chiradi (maxfiylik va joy tejash uchun)."""
    run("DELETE FROM messages WHERE ts < datetime('now', ?)", (f"-{int(days)} days",))
    run("DELETE FROM log WHERE ts < datetime('now', ?)", (f"-{int(days)} days",))


def wipe(owner, full=False):
    """full=False: faqat tarix (xabarlar, jurnal, kontaktlar). full=True: hisob butunlay (sozlama, qoida, guruh ham)."""
    run("DELETE FROM messages WHERE owner=?", (owner,))
    run("DELETE FROM log WHERE owner=?", (owner,))
    run("DELETE FROM contacts2 WHERE owner=?", (owner,))
    if full:
        run("DELETE FROM rkw WHERE rule_id IN (SELECT id FROM rules WHERE owner=?)", (owner,))
        run("DELETE FROM rules WHERE owner=?", (owner,))
        run("DELETE FROM spamkw WHERE owner=?", (owner,))
        run("DELETE FROM uset WHERE owner=?", (owner,))
        run("DELETE FROM connections WHERE user_id=?", (owner,))
        run("DELETE FROM users WHERE user_id=?", (owner,))


def stats():
    c = lambda sql: one(sql)["c"]
    return {"users": c("SELECT COUNT(*) c FROM users"),
            "conn": c("SELECT COUNT(DISTINCT user_id) c FROM connections WHERE enabled=1"),
            "allowed": c("SELECT COUNT(*) c FROM users WHERE allowed=1"),
            "msgs": c("SELECT COUNT(*) c FROM messages")}


# ---------------------------------------------------------------- kirish kalitlari
def new_key():
    import secrets
    code = secrets.token_hex(4).upper()
    run("INSERT INTO keys(code) VALUES(?)", (code,))
    return code


def use_key(code, uid):
    """Kalit to'g'ri va ishlatilmagan bo'lsa, foydalanuvchiga kirish ochiladi (True)."""
    cur = _c.execute("UPDATE keys SET used_by=?, used_at=CURRENT_TIMESTAMP WHERE code=? AND used_by IS NULL AND active=1",
                     (uid, code))
    ok = cur.rowcount > 0
    if ok:
        _c.execute("UPDATE users SET allowed=1 WHERE user_id=?", (uid,))
    _c.commit()
    return ok


# ---------------------------------------------------------------- eski bazadan ko'chirish (admin uchun)
def migrate(admin_id, admin_phone="", admin_birth="28.07.2008"):
    """Bir marta ishlaydi: eski bitta-foydalanuvchili ma'lumotlar admin hisobiga ko'chiriladi.
    Baza bo'sh bo'lsa (masalan, diskli bo'lmagan Render), admin sozlamalari standart qiymatlar bilan tiklanadi."""
    if not admin_id or one("SELECT 1 FROM settings WHERE key='migrated_v2'"):
        return
    ensure_user(admin_id)
    allowed = set(rules.DEFAULTS) | {"notify_del", "notify_edit"}
    for r in all_("SELECT key, value FROM settings"):
        if r["key"] in allowed:
            uput(admin_id, r["key"], r["value"])
    if not uget(admin_id, "phone") and admin_phone:
        uput(admin_id, "phone", admin_phone)
    if not uget(admin_id, "birthdate") and admin_birth:
        uput(admin_id, "birthdate", admin_birth)
    old = one("SELECT value FROM settings WHERE key='kw_reply'")
    reply = old["value"] if old else "@Shedevr_javobbot ushbu bot orqali kitoblarning javoblarini olishingiz mumkin."
    rid = new_rule(admin_id, "Javob matni", reply, greet=0)
    words = all_("SELECT word, norm FROM keywords")
    if words:
        for w in words:
            add_rule_kw(rid, w["word"], w["norm"])
    else:
        add_rule_kw(rid, "javob", rules.norm("javob"))
    run("INSERT OR IGNORE INTO contacts2(owner, chat_id, name, username, first_seen, greeted, state, reminded, known) "
        "SELECT ?, chat_id, name, username, first_seen, greeted, state, reminded, known FROM contacts", (admin_id,))
    run("UPDATE messages SET owner=COALESCE((SELECT user_id FROM connections c WHERE c.conn_id=messages.conn_id), ?) "
        "WHERE owner IS NULL OR owner=0", (admin_id,))
    run("UPDATE log SET owner=? WHERE owner IS NULL OR owner=0", (admin_id,))
    run("INSERT OR REPLACE INTO settings(key, value) VALUES('migrated_v2','1')")


# ---------------------------------------------------------------- zaxira va tiklash
def has_users():
    return one("SELECT 1 FROM users LIMIT 1") is not None


def snapshot(dest):
    """Zaxira nusxa (xabarlar va jurnalsiz, kontakt ismlarisiz: kichik va xavfsizroq). O'zgarish belgisi (hash) qaytaradi."""
    import hashlib
    d = sqlite3.connect(dest)
    try:
        _c.backup(d)
        d.execute("DELETE FROM messages")
        d.execute("DELETE FROM log")
        d.execute("UPDATE contacts2 SET name=NULL, username=NULL")
        d.execute("DELETE FROM settings WHERE key='last_backup'")
        d.commit()
        h = hashlib.sha256("\n".join(d.iterdump()).encode("utf-8")).hexdigest()
        d.execute("VACUUM")
    finally:
        d.close()
    return h


def replace_with(src):
    """Zaxira faylini asosiy baza o'rniga qo'yadi."""
    import shutil
    global _c
    _c.close()
    shutil.copyfile(src, PATH)
    _c = sqlite3.connect(PATH)
    _c.row_factory = sqlite3.Row
    init()


def migrate_v3(admin_id, display=""):
    """Bir marta: egasiga xabarlarda ko'rinadigan ism beriladi, salomlashuv va reklama matnlari yangi standartga o'tadi."""
    if not admin_id or one("SELECT 1 FROM settings WHERE key='migrated_v3'"):
        return
    ensure_user(admin_id)
    if display and not uget(admin_id, "dname"):
        uput(admin_id, "dname", display)
    run("DELETE FROM uset WHERE owner=? AND key IN ('greeting','ad')", (admin_id,))
    run("INSERT OR REPLACE INTO settings(key, value) VALUES('migrated_v3','1')")
