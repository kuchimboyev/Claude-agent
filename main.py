import asyncio
import os
import re
import sys

import telegram
from dotenv import load_dotenv
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, Update
from telegram.error import TelegramError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, TypeHandler, filters)

import db
import rules

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
TOKEN = os.getenv("BOT_TOKEN", "").strip()
_m = re.search(r"\d+", os.getenv("ADMIN_ID", ""))
ADMIN_ID = int(_m.group()) if _m else 0
OWNER_PHONE = os.getenv("OWNER_PHONE", "").strip()
# Sinov uchun: ONLY_CHATS=123,456 bo'lsa, bot faqat shu chatlarga javob beradi (qolganlarni faqat yozib boradi)
ONLY_CHATS = {int(x) for x in re.findall(r"\d+", os.getenv("ONLY_CHATS", ""))}


def kb(rows):
    return M([[B(t, callback_data=d) for t, d in r] for r in rows])


def T(key):
    return db.get_setting(key, rules.DEFAULTS[key])


def kind_of(m):
    for k in ("text", "photo", "video", "video_note", "voice", "audio", "document", "sticker",
              "animation", "contact", "location", "poll"):
        if getattr(m, k, None):
            return k
    return "other"


# ================================================================ BIZNES: kelgan xabarlarga avtojavob
async def say(ctx, m, text, action, details=""):
    """Egasining nomidan javob yuboradi va harakatni bazaga yozadi."""
    try:
        await ctx.bot.send_message(chat_id=m.chat.id, text=text, business_connection_id=m.business_connection_id)
        db.log(m.chat.id, action, details or text[:100])
        return True
    except TelegramError as e:
        db.log(m.chat.id, "error", f"{action}: {e}")
        if "peer_invalid" in str(e).lower():
            print("MASLAHAT: Telegram > Chatlarni avtomatlashtirish > botingiz > Bot ruxsatlari: «Xabarlarga javob berish» yoqilganini "
                  "va bu chat «Istisno qilingan chatlar» ichida yo'qligini tekshiring.")
        return False


async def on_connection(bc):
    can_reply = getattr(bc, "can_reply", None)
    if can_reply is None:
        can_reply = getattr(getattr(bc, "rights", None), "can_reply", None)
    db.run("INSERT OR REPLACE INTO connections(conn_id, user_id, enabled, can_reply) VALUES(?,?,?,?)",
           (bc.id, bc.user.id, int(bool(bc.is_enabled)), int(bool(can_reply))))
    db.log(bc.user.id, "connection",
           f"{'yoqildi' if bc.is_enabled else 'uzildi'}; javob yozish: {can_reply}; huquqlar: {getattr(bc, 'rights', None)}")


async def get_owner(ctx, conn):
    r = db.one("SELECT user_id FROM connections WHERE conn_id=?", (conn,))
    if r:
        return r["user_id"]
    try:
        bc = await ctx.bot.get_business_connection(conn)
        await on_connection(bc)
        return bc.user.id
    except Exception as e:  # noqa: BLE001
        db.log(0, "error", f"get_business_connection: {e}")
        return ADMIN_ID


async def on_business_message(m, ctx):
    u = m.from_user
    if not u or u.is_bot:
        return
    chat = m.chat.id
    conn = m.business_connection_id
    owner = await get_owner(ctx, conn)
    text = m.text or m.caption or ""
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    link = rules.has_link(text, ents)
    kind = kind_of(m)
    is_owner = u.id == owner
    db.save_message(chat, m.message_id, conn, u.id, is_owner, kind, text, link, file_id=file_id_of(m))

    if is_owner:  # egasi shu chatda o'zi yozdi: tanish deb belgilanadi, avtojavob berilmaydi
        db.touch_contact(chat, m.chat.full_name, m.chat.username, known=True)
        db.log(chat, "owner_message", (text or f"<{kind}>")[:100])
        return

    db.touch_contact(chat, u.full_name, u.username)
    db.log(chat, "incoming", (text or f"<{kind}>")[:200])
    if ONLY_CHATS and chat not in ONLY_CHATS:
        return

    c = dict(db.one("SELECT * FROM contacts WHERE chat_id=?", (chat,)))
    kws = [r["norm"] for r in db.all_("SELECT norm FROM keywords")]
    action = rules.decide(text, link, c, kws, T("birthdate"))

    if action == "spam":
        if not db.recent(chat, "spam_warning", 60):
            await say(ctx, m, T("spam"), "spam_warning")
    elif action == "keyword":
        if not db.recent(chat, "keyword_reply", 20):
            await say(ctx, m, T("kw_reply"), "keyword_reply", f"kalit so'z: {rules.match_keyword(text, kws)}")
    elif action == "first_contact":
        if await say(ctx, m, T("greeting"), "greeting"):
            await asyncio.sleep(1.5)
            await say(ctx, m, T("offer"), "offer")
            db.run("UPDATE contacts SET greeted=1, state='awaiting' WHERE chat_id=?", (chat,))
    elif action == "date_ok":
        phone = db.get_setting("phone") or OWNER_PHONE
        out = (T("ok_text").replace("{phone}", phone) if phone
               else "✅ To'g'ri! Raqam hali sozlanmagan, Kuchimboyev o'zi bog'lanadi.")
        db.run("UPDATE contacts SET state='verified' WHERE chat_id=?", (chat,))
        await say(ctx, m, out, "date_ok", f"kiritilgan sana: {rules.find_date(text)} (to'g'ri)")
    elif action == "date_fail":
        db.run("UPDATE contacts SET state='failed' WHERE chat_id=?", (chat,))
        await say(ctx, m, T("fail_text"), "date_fail", f"kiritilgan sana: {rules.find_date(text)} (noto'g'ri)")
    elif action == "remind":
        db.run("UPDATE contacts SET reminded=1 WHERE chat_id=?", (chat,))
        await say(ctx, m, T("remind_text"), "remind")


def flag(key):
    return db.get_setting(key, "1") == "1"


def file_id_of(m):
    if m.photo:
        return m.photo[-1].file_id
    for k in ("video", "video_note", "voice", "audio", "document", "sticker", "animation"):
        f = getattr(m, k, None)
        if f:
            return f.file_id
    return None


def chat_name(chat_id):
    r = db.one("SELECT name, username FROM contacts WHERE chat_id=?", (chat_id,))
    if not r:
        return str(chat_id)
    return (r["name"] or str(chat_id)) + (f" (@{r['username']})" if r["username"] else "")


async def notify_owner(ctx, owner, text):
    try:
        await ctx.bot.send_message(owner, text[:4000])
    except TelegramError as e:
        db.log(owner, "error", f"egasiga xabar yuborilmadi: {e}")


async def resend_saved(ctx, owner, kind, file_id):
    """O'chirilgan mediani file_id orqali egasiga qayta yuboradi."""
    b = ctx.bot
    send = {"photo": b.send_photo, "video": b.send_video, "voice": b.send_voice, "audio": b.send_audio,
            "document": b.send_document, "animation": b.send_animation, "video_note": b.send_video_note,
            "sticker": b.send_sticker}.get(kind)
    if not send:
        return
    try:
        await send(owner, file_id)
    except TelegramError as e:
        db.log(owner, "error", f"media qayta yuborilmadi: {e}")


async def on_edited(m, ctx):
    u = m.from_user
    text = m.text or m.caption or ""
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    owner = await get_owner(ctx, m.business_connection_id)
    is_owner = bool(u and u.id == owner)
    prev = db.one("SELECT text FROM messages WHERE chat_id=? AND msg_id=? ORDER BY id DESC LIMIT 1",
                  (m.chat.id, m.message_id))
    db.save_message(m.chat.id, m.message_id, m.business_connection_id, u.id if u else 0, is_owner,
                    kind_of(m), text, rules.has_link(text, ents), edited=True, file_id=file_id_of(m))
    db.log(m.chat.id, "edited", text[:200])
    if not is_owner and flag("notify_edit") and (not prev or (prev["text"] or "") != text):
        old = prev["text"] if prev else "(bazada yo'q: bot yoqilgunga qadar yuborilgan)"
        await notify_owner(ctx, owner, f"✏️ {chat_name(m.chat.id)} xabarni tahrir qildi:\n\n"
                                       f"Eski: {old or '<matnsiz>'}\nYangi: {text or '<matnsiz>'}")


async def on_deleted(d, ctx):
    ids = list(d.message_ids)
    owner = await get_owner(ctx, d.business_connection_id)
    name = chat_name(d.chat.id)
    missing = 0
    for i in ids:
        row = db.one("SELECT * FROM messages WHERE chat_id=? AND msg_id=? ORDER BY id DESC LIMIT 1", (d.chat.id, i))
        db.run("UPDATE messages SET deleted=1 WHERE chat_id=? AND msg_id=?", (d.chat.id, i))
        if not row:
            missing += 1
            continue
        if row["is_owner"] or not flag("notify_del"):  # egasining o'z xabarlari haqida xabar berilmaydi
            continue
        head = f"🗑 {name} xabarni o'chirdi" + (" (tahrirlangan edi)" if row["edited"] else "")
        body = row["text"] or ""
        if row["kind"] == "text":
            await notify_owner(ctx, owner, f"{head}:\n\n{body}")
        else:
            await notify_owner(ctx, owner, f"{head} [{row['kind']}]" + (f":\n\n{body}" if body else ""))
            if row["file_id"]:
                await resend_saved(ctx, owner, row["kind"], row["file_id"])
    db.log(d.chat.id, "deleted", f"{len(ids)} ta xabar: {ids}" + (f"; bazada yo'q: {missing}" if missing else ""))
    if missing == len(ids) and flag("notify_del"):
        await notify_owner(ctx, owner, f"🗑 {name} {missing} ta xabarni o'chirdi, lekin ular bot yoqilgunga qadar "
                                       "yuborilgan edi (matni bazada yo'q).")


async def business_router(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.business_connection:
        return await on_connection(update.business_connection)
    if update.business_message:
        return await on_business_message(update.business_message, ctx)
    if update.edited_business_message:
        return await on_edited(update.edited_business_message, ctx)
    if update.deleted_business_messages:
        return await on_deleted(update.deleted_business_messages, ctx)


# ================================================================ ADMIN panel (botning o'zida)
def is_admin(uid):
    return bool(ADMIN_ID) and uid == ADMIN_ID


def panel_kb():
    on = lambda k: "✅" if flag(k) else "🔕"
    return kb([[("📝 Javob matni", "kw")], [("✏️ Matnlar", "txt")],
               [(f"🗑 O'chirilgan xabar bildirishi: {on('notify_del')}", "tg:notify_del")],
               [(f"✏️ Tahrirlangan xabar bildirishi: {on('notify_edit')}", "tg:notify_edit")],
               [("🗑 Oxirgi o'chirilganlar", "dels"), ("📜 Harakatlar jurnali", "log")]])


async def edit(q, text, mk=None):
    try:
        await q.edit_message_text(text[:3900], reply_markup=mk)
    except TelegramError:
        pass


async def cmd_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Sizning Telegram ID raqamingiz: {update.effective_user.id}")


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return await update.message.reply_text("Bu — shaxsiy yordamchi bot.")
    ctx.user_data["mode"] = None
    await update.message.reply_text("🛠 Admin panel", reply_markup=panel_kb())


async def kw_view(q):
    kws = db.all_("SELECT word FROM keywords ORDER BY id")
    words = ", ".join(k["word"] for k in kws) or "yo'q"
    await edit(q, f"📝 Javob matni\n\n{T('kw_reply')}\n\n🔑 Kalit so'zlar ({len(kws)}): {words}\n\n"
                  "Kalit so'zlarni kiriting — har birini alohida xabar qilib yuboring (bir xabarda vergul bilan ham bo'ladi). "
                  "Kirill va lotin, katta-kichik harf, shrift va qo'shimchalar (masalan: fazliddinlar) avtomatik hisobga olinadi.\n\n"
                  "Tugagach «✔ Tugatdim» ni bosing.",
               kb([[("✔ Tugatdim", "kwdone")], [("✏️ Javob matnini o'zgartirish", "txe:kw_reply")],
                   [("🗑 Kalit so'zni o'chirish", "kwdel")]]))


async def kw_delete_view(q):
    rows = db.all_("SELECT id, word FROM keywords ORDER BY id")
    btn = [[(f"🗑 {r['word']}", f"kwx:{r['id']}")] for r in rows[:40]] + [[("🔙 Orqaga", "kw")]]
    await edit(q, "O'chirish uchun kalit so'zni tanlang:" if rows else "Kalit so'z yo'q.", kb(btn))


async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        return await q.answer("Ruxsat yo'q", show_alert=True)
    await q.answer()
    d = q.data
    if d == "home":
        ctx.user_data["mode"] = None
        await edit(q, "🛠 Admin panel", panel_kb())
    elif d == "kw":
        ctx.user_data["mode"] = "kw"
        await kw_view(q)
    elif d == "kwdone":
        ctx.user_data["mode"] = None
        n = db.one("SELECT COUNT(*) c FROM keywords")["c"]
        await edit(q, f"✅ Saqlandi. Kalit so'zlar: {n} ta.\n\n🛠 Admin panel", panel_kb())
    elif d == "kwdel":
        ctx.user_data["mode"] = None
        await kw_delete_view(q)
    elif d.startswith("kwx:"):
        db.run("DELETE FROM keywords WHERE id=?", (int(d[4:]),))
        await kw_delete_view(q)
    elif d == "txt":
        ctx.user_data["mode"] = None
        btn = [[(label, f"txe:{key}")] for key, label in rules.TEXT_LABELS.items()] + [[("🔙 Orqaga", "home")]]
        await edit(q, "✏️ Qaysi matnni o'zgartiramiz?", kb(btn))
    elif d.startswith("txe:"):
        key = d[4:]
        if key not in rules.TEXT_LABELS:
            return
        ctx.user_data["mode"] = ("txt", key)
        cur = db.get_setting(key, rules.DEFAULTS[key]) or "(bo'sh)"
        await edit(q, f"{rules.TEXT_LABELS[key]}\n\nHozirgi qiymat:\n{cur}\n\nYangi qiymatni yuboring:",
                   kb([[("❌ Bekor", "txt")]]))
    elif d.startswith("tg:"):
        key = d[3:]
        if key in ("notify_del", "notify_edit"):
            db.set_setting(key, "0" if flag(key) else "1")
        await edit(q, "🛠 Admin panel", panel_kb())
    elif d == "dels":
        rows = db.all_("SELECT datetime(m.ts,'+5 hours') t, m.chat_id, m.kind, m.text FROM messages m "
                       "WHERE m.id IN (SELECT MAX(id) FROM messages GROUP BY chat_id, msg_id) "
                       "AND m.deleted=1 AND m.is_owner=0 ORDER BY m.id DESC LIMIT 10")
        lines = [f"{r['t'][5:16]} · {chat_name(r['chat_id'])}: {(r['text'] or '<' + r['kind'] + '>')[:80]}" for r in rows]
        await edit(q, "🗑 Oxirgi o'chirilgan xabarlar:\n\n" + ("\n".join(lines) or "Hali yo'q."),
                   kb([[("🔄 Yangilash", "dels")], [("🔙 Orqaga", "home")]]))
    elif d == "log":
        rows = db.all_("SELECT datetime(ts,'+5 hours') t, chat_id, action, details FROM log ORDER BY id DESC LIMIT 15")
        lines = [f"{r['t'][5:16]} · {r['action']} · {r['chat_id']} · {(r['details'] or '')[:50]}" for r in rows]
        await edit(q, "📜 Oxirgi harakatlar:\n\n" + ("\n".join(lines) or "Hali harakat yo'q."),
                   kb([[("🔄 Yangilash", "log")], [("🔙 Orqaga", "home")]]))


async def on_admin_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    mode = ctx.user_data.get("mode")
    t = update.message.text.strip()
    if mode == "kw":
        added, dup, short = [], [], []
        for w in re.split(r"[\n,;]+", t):
            w = w.strip()
            if not w:
                continue
            res = db.add_keyword(w, rules.norm(w))
            if res:
                added.append(w)
                if len(rules.norm(w)) < 3:
                    short.append(w)
            elif res is False:
                dup.append(w)
        n = db.one("SELECT COUNT(*) c FROM keywords")["c"]
        msg = (f"✅ Qo'shildi: {', '.join(added)} (jami {n})" if added else "Yangi so'z qo'shilmadi.")
        if dup:
            msg += f"\nAllaqachon bor: {', '.join(dup)}"
        if short:
            msg += f"\n⚠️ Qisqa so'z ({', '.join(short)}) ko'p xabarga mos tushishi mumkin."
        await update.message.reply_text(msg + "\nYana yuboring yoki tugating.",
                                        reply_markup=kb([[("✔ Tugatdim", "kwdone")]]))
    elif isinstance(mode, tuple) and mode[0] == "txt":
        key = mode[1]
        value = t
        if key == "birthdate":
            value = rules.find_date(t)
            if not value:
                return await update.message.reply_text("Sana DD.MM.YYYY shaklida bo'lishi kerak. Qayta yuboring:")
        ctx.user_data["mode"] = None
        db.set_setting(key, value)
        db.log(update.effective_user.id, "setting", f"{key} o'zgartirildi")
        await update.message.reply_text(f"✅ Saqlandi: {rules.TEXT_LABELS[key]}", reply_markup=panel_kb())
    else:
        await update.message.reply_text("Panelni ochish: /start")


async def on_error(update, ctx):
    print("XATO:", ctx.error)
    try:
        db.log(0, "error", str(ctx.error)[:200])
    except Exception:  # noqa: BLE001
        pass


def check_version():
    try:
        v = tuple(int(x) for x in re.findall(r"\d+", telegram.__version__)[:2])
    except Exception:  # noqa: BLE001
        return
    if v < (21, 1):
        sys.exit(f"python-telegram-bot eski ({telegram.__version__}). Yangilang: pip install -U python-telegram-bot")


def main():
    if not TOKEN:
        sys.exit("BOT_TOKEN topilmadi. .env fayliga bot tokenini yozing.")
    check_version()
    db.init()
    if not db.one("SELECT 1 FROM keywords"):
        db.add_keyword("javob", rules.norm("javob"))  # kirill (жавоб) va lotin avtomatik mos keladi
    if not ADMIN_ID:
        print("DIQQAT: ADMIN_ID yo'q. Botga /id yozing, raqamingizni .env ga qo'ying va qayta ishga tushiring.")
    if not (db.get_setting("phone") or OWNER_PHONE):
        print("DIQQAT: telefon raqami sozlanmagan (.env dagi OWNER_PHONE yoki admin paneldagi «Matnlar»).")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND, on_admin_text))
    app.add_handler(TypeHandler(Update, business_router), group=1)
    app.add_error_handler(on_error)
    print("Bot ishga tushdi. To'xtatish: Ctrl+C")
    # Render (tekin Web Service): WEBHOOK_URL berilsa webhook, aks holda polling (kompyuter/Termux)
    base = os.getenv("WEBHOOK_URL", "").strip().rstrip("/")
    if base:
        port = int(os.getenv("PORT", "10000"))
        path = "tg-" + TOKEN.split(":")[-1][:24]  # token to'liq ko'rinmasligi uchun qisqa maxfiy yo'l
        print(f"Webhook rejimi: port {port}")
        app.run_webhook(listen="0.0.0.0", port=port, url_path=path, webhook_url=f"{base}/{path}",
                        allowed_updates=Update.ALL_TYPES)
    else:
        app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
