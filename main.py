import asyncio
import os
import re
import sys
import time

import telegram
from dotenv import load_dotenv
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, Update
from telegram.error import TelegramError
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, TypeHandler, filters)

import backup
import db
import ai
import rules

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
TOKEN = os.getenv("BOT_TOKEN", "").strip()
_m = re.search(r"\d+", os.getenv("ADMIN_ID", ""))
ADMIN_ID = int(_m.group()) if _m else 0                      # bot egasi (zaxira va kalitlar shunga boradi)
OWNER_PHONE = os.getenv("OWNER_PHONE", "").strip()            # faqat egasining dastlabki sozlamasi uchun
ADMIN_BIRTH = os.getenv("ADMIN_BIRTHDATE", "28.07.2008").strip()
ADMIN_DISPLAY = os.getenv("ADMIN_DISPLAY", "𝗞𝘂𝗰𝗵𝗶𝗺𝗯𝗼𝘆𝗲𝘃").strip()  # egasining xabarlardagi ismi
CHANNEL = (os.getenv("CHANNEL", "") or "@kuchimboyev7").strip()  # majburiy obuna: faqat egasining kanali
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "30") or 30)  # xabarlar necha kun saqlanadi
TOGGLES = {"notify_del", "notify_edit", "media", "greet_on", "spam_link", "spam_at", "spam_start", "ad_on"}
STATE = {"bot": ""}


def kb(rows):
    return M([[B(t, callback_data=d) for t, d in r] for r in rows])


def flag(owner, key, default="1"):
    return db.uget(owner, key, default) == "1"


def T(owner, key):
    v = db.uget(owner, key, None)
    return rules.DEFAULTS[key] if v is None else v


def owner_name(owner):
    """Xabarlarda ko'rinadigan ism: egasi o'zi kiritgan, bo'lmasa Telegramdagi ismi."""
    n = db.uget(owner, "dname")
    if n:
        return n
    r = db.one("SELECT name FROM users WHERE user_id=?", (owner,))
    return r["name"] if r and r["name"] else "egam"


def render(owner, text):
    bot = f"@{STATE['bot']}" if STATE["bot"] else "bot"
    return (text.replace("{name}", owner_name(owner)).replace("{phone}", db.uget(owner, "phone"))
            .replace("{bot}", bot))


def is_admin(uid):
    return bool(ADMIN_ID) and uid == ADMIN_ID


def kind_of(m):
    for k in ("text", "photo", "video", "video_note", "voice", "audio", "document", "sticker",
              "animation", "contact", "location", "poll"):
        if getattr(m, k, None):
            return k
    return "other"


def file_id_of(m):
    if m.photo:
        return m.photo[-1].file_id
    for k in ("video", "video_note", "voice", "audio", "document", "sticker", "animation"):
        f = getattr(m, k, None)
        if f:
            return f.file_id
    return None


def chat_name(owner, chat_id):
    r = db.one("SELECT name, username FROM contacts2 WHERE owner=? AND chat_id=?", (owner, chat_id))
    if not r:
        return str(chat_id)
    return (r["name"] or str(chat_id)) + (f" (@{r['username']})" if r["username"] else "")


async def notify_owner(ctx, chat, text):
    try:
        await ctx.bot.send_message(chat, text[:4000])
        return True
    except TelegramError as e:
        db.log(chat, chat, "error", f"xabar yuborilmadi: {e}")
        return False


# ================================================================ KIRISH
def is_open():
    """Standart: OCHIQ (kalit kerak emas). Faqat admin yopib qo'ysa yopiladi. Baza o'chib ketsa ham hech kim uzilib qolmaydi."""
    r = db.one("SELECT value FROM settings WHERE key='open_access'")
    return not r or r["value"] != "0"


def allowed(uid):
    if is_admin(uid) or is_open():
        return True
    r = db.one("SELECT allowed FROM users WHERE user_id=?", (uid,))
    return bool(r and r["allowed"])


async def subscribed(ctx, uid, force=False):
    """Egasining kanaliga obuna bo'lganmi. Tekshirib bo'lmasa (bot kanalda admin emas) — to'sib qo'ymaydi."""
    if is_admin(uid) or not CHANNEL:
        return True
    cache = ctx.bot_data.setdefault("sub", {})
    ts, ok = cache.get(uid, (0, False))
    if not force and ok and time.time() - ts < 600:
        return True
    try:
        st = (await ctx.bot.get_chat_member(CHANNEL, uid)).status
    except TelegramError as e:
        db.log(0, 0, "error", f"obunani tekshirib bo'lmadi ({CHANNEL}): {e}")
        if ADMIN_ID and not ctx.bot_data.get("sub_warned"):
            ctx.bot_data["sub_warned"] = True
            await notify_owner(ctx, ADMIN_ID, f"⚠️ Obunani tekshirib bo'lmadi. Botni {CHANNEL} kanaliga admin qiling.")
        return True
    ok = st in ("member", "administrator", "creator")
    cache[uid] = (time.time(), ok)
    return ok


async def access_ok(ctx, uid):
    return allowed(uid) and await subscribed(ctx, uid)


async def gate_msg(ctx, uid):
    """None — kirish bor. Aks holda (matn, tugmalar)."""
    if is_admin(uid):
        return None
    if not allowed(uid):
        return ("🔒 Bu bot hozir yopiq. Kirish uchun bot egasidan kalit oling va shu yerga yuboring.", None)
    if not await subscribed(ctx, uid):
        return (f"📢 Botdan foydalanish uchun avval kanalga obuna bo'ling: {CHANNEL}\n\nObuna bo'lgach «✅ Tekshirish» ni bosing.",
                M([[B("📢 Kanalga o'tish", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
                   [B("✅ Tekshirish", callback_data="chk")]]))
    return None


# ================================================================ BIZNES: har bir egasi uchun alohida
async def say(ctx, owner, m, text, action, details="", last=True):
    """Egasining nomidan javob yuboradi."""
    try:
        await ctx.bot.send_message(chat_id=m.chat.id, text=text[:4000], business_connection_id=m.business_connection_id)
        db.log(owner, m.chat.id, action, details or text[:100])
        return True
    except TelegramError as e:
        db.log(owner, m.chat.id, "error", f"{action}: {e}")
        if "peer_invalid" in str(e).lower() and not db.recent(owner, 0, "warn_peer", 3600):
            db.log(owner, 0, "warn_peer", "")
            await notify_owner(ctx, owner, "⚠️ Javob yuborib bo'lmadi. Telegram → Sozlamalar → Business (Chatlarni avtomatlashtirish) → "
                                           "Chatbotlar → botni tanlab, «Xabarlarga javob berish» ruxsatini yoqing "
                                           "va bu chat «istisno» ro'yxatida emasligini tekshiring.")
        return False


async def on_connection(bc, ctx, quiet=False):
    can_reply = getattr(bc, "can_reply", None)
    if can_reply is None:
        can_reply = getattr(getattr(bc, "rights", None), "can_reply", None)
    uid = bc.user.id
    db.run("INSERT OR REPLACE INTO connections(conn_id, user_id, enabled, can_reply) VALUES(?,?,?,?)",
           (bc.id, uid, int(bool(bc.is_enabled)), int(bool(can_reply))))
    db.ensure_user(uid, bc.user.first_name, bc.user.username)
    db.log(uid, uid, "connection", f"{'yoqildi' if bc.is_enabled else 'uzildi'}; javob yozish: {can_reply}")
    if quiet:
        return
    chat = getattr(bc, "user_chat_id", None) or uid
    g = await gate_msg(ctx, uid) if bc.is_enabled else None
    if g:  # yopiq bot yoki obuna yo'q: ulanish bor, lekin ishlamaydi
        try:
            await ctx.bot.send_message(chat, g[0], reply_markup=g[1])
        except TelegramError:
            pass
        return
    if bc.is_enabled:
        msg = "✅ Bot akkauntingizga ulandi!\n\nSozlash: /start\nYo'riqnoma: /help"
        if not can_reply:
            msg += ("\n\n⚠️ Telegram «Xabarlarga javob berish» ruxsatini ko'rsatmadi. Javoblar yuborilmasa: Sozlamalar → "
                    "Business → Chatbotlar → botni tanlab shu ruxsatni yoqing.")
    else:
        msg = "ℹ️ Bot akkauntingizdan uzildi. Qayta ulash: Sozlamalar → Business → Chatbotlar."
    await notify_owner(ctx, chat, msg)


async def get_owner(ctx, conn):
    """Business ulanish egasining Telegram ID si (topilmasa None)."""
    r = db.one("SELECT user_id FROM connections WHERE conn_id=?", (conn,))
    if r:
        return r["user_id"]
    try:
        bc = await ctx.bot.get_business_connection(conn)
        await on_connection(bc, ctx, quiet=True)
        return bc.user.id
    except Exception as e:  # noqa: BLE001
        db.log(0, 0, "error", f"get_business_connection: {e}")
        return None


def load_cfg(owner):
    rl = []
    for r in db.all_("SELECT * FROM rules WHERE owner=? AND enabled=1 ORDER BY id", (owner,)):
        kws = [k["norm"] for k in db.all_("SELECT norm FROM rkw WHERE rule_id=?", (r["id"],))]
        rl.append({"id": r["id"], "reply": r["reply"], "greet": r["greet"], "kind": r["kind"] or "reply", "kws": kws})
    phone, birth = db.uget(owner, "phone"), db.uget(owner, "birthdate")
    return {"rules": rl, "birth": birth, "greet_on": flag(owner, "greet_on"),
            "verify": bool(phone and rules.find_date(birth)),
            "spam": {"link": flag(owner, "spam_link"), "at": flag(owner, "spam_at"), "start": flag(owner, "spam_start"),
                     "words": [r["norm"] for r in db.all_("SELECT norm FROM spamkw WHERE owner=?", (owner,))]}}


async def first_contact(ctx, owner, m):
    """Birinchi marta yozgan odamga FAQAT salomlashuv xabari."""
    if await say(ctx, owner, m, render(owner, T(owner, "greeting")), "greeting"):
        db.run("UPDATE contacts2 SET greeted=1 WHERE owner=? AND chat_id=?", (owner, m.chat.id))


async def on_business_message(m, ctx):
    u = m.from_user
    if not u or u.is_bot:
        return
    owner = await get_owner(ctx, m.business_connection_id)
    if not owner or not await access_ok(ctx, owner):
        return
    chat = m.chat.id
    text = m.text or m.caption or ""
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    link = rules.has_link(text, ents)
    kind = kind_of(m)
    is_owner = u.id == owner
    db.save_message(owner, chat, m.message_id, m.business_connection_id, u.id, is_owner, kind, text, link,
                    file_id=file_id_of(m), prot=bool(getattr(m, "has_protected_content", False)))

    if getattr(m, "sender_business_bot", None):  # botning o'zi yuborgan javob
        return

    if is_owner:  # egasi shu chatda o'zi yozdi: tanish deb belgilanadi, avtojavob berilmaydi
        db.touch_contact(owner, chat, m.chat.full_name, m.chat.username, known=True)
        ctx.bot_data.setdefault("owner_last", {})[chat] = time.time()
        return

    db.touch_contact(owner, chat, u.full_name, u.username)
    db.log(owner, chat, "incoming", (text or f"<{kind}>")[:200])
    c = dict(db.get_contact(owner, chat))
    cfg = load_cfg(owner)
    action, rule = rules.decide(text, link, c, cfg)
    ev = f"sana: {rules.find_date(text)}"

    if action == "spam":
        if not db.recent(owner, chat, "spam_warning", 60):
            await say(ctx, owner, m, render(owner, T(owner, "spam")), "spam_warning",
                      f"sabab: {rules.spam_hit(text, link, cfg['spam'])}")
    elif action == "rule":
        follow = bool(rule["greet"] and cfg["greet_on"] and not c["greeted"] and not c["known"])
        act = f"rule{rule['id']}"
        if not db.recent(owner, chat, act, 20):
            await say(ctx, owner, m, render(owner, rule["reply"]), act, f"kalit so'z: {rule['hit']}", last=not follow)
        if follow:  # «salom» deb birinchi marta yozdi: javobdan keyin salomlashuv xabari (reklama shunga qo'shiladi)
            await first_contact(ctx, owner, m)
    elif action == "first_contact":
        await first_contact(ctx, owner, m)
    elif action == "ask_date":  # «raqam/telefon» so'raldi: avval tug'ilgan sana
        if await say(ctx, owner, m, render(owner, T(owner, "offer")), "ask_date"):
            db.run("UPDATE contacts2 SET state='awaiting' WHERE owner=? AND chat_id=?", (owner, chat))
    elif action == "give_phone":  # avval tekshiruvdan o'tgan odam yana so'radi
        if not db.recent(owner, chat, "give_phone", 60):
            await say(ctx, owner, m, render(owner, T(owner, "ok_text")), "give_phone")
    elif action == "deny":
        if not db.recent(owner, chat, "deny", 60):
            await say(ctx, owner, m, render(owner, T(owner, "fail_text")), "deny")
    elif action == "date_ok":
        db.run("UPDATE contacts2 SET state='verified' WHERE owner=? AND chat_id=?", (owner, chat))
        await say(ctx, owner, m, render(owner, T(owner, "ok_text")), "date_ok", f"{ev} (to'g'ri)")
    elif action == "date_fail":
        db.run("UPDATE contacts2 SET state='failed' WHERE owner=? AND chat_id=?", (owner, chat))
        await say(ctx, owner, m, render(owner, T(owner, "fail_text")), "date_fail", f"{ev} (noto'g'ri)")
    elif action == "remind":
        db.run("UPDATE contacts2 SET reminded=1 WHERE owner=? AND chat_id=?", (owner, chat))
        await say(ctx, owner, m, render(owner, T(owner, "remind_text")), "remind")
    elif action == "ignore" and is_admin(owner) and m.text and c.get("state") != "awaiting":
        ctx.application.create_task(ai_answer(ctx, owner, m))


async def ai_answer(ctx, owner, m):
    """Qoida topilmasa Gemini javob yozadi. Egasi oxirgi 30 daqiqada yozgan chatda jim turadi."""
    last = ctx.bot_data.setdefault("owner_last", {})
    if time.time() - last.get(m.chat.id, 0) < 1800:
        return
    rows = db.all_("SELECT is_owner, text FROM messages WHERE owner=? AND chat_id=? AND text<>'' AND deleted=0 "
                   "ORDER BY id DESC LIMIT 10", (owner, m.chat.id))
    text = await ai.reply(owner_name(owner), [(bool(r["is_owner"]), r["text"][:1000]) for r in reversed(rows)])
    if text and time.time() - last.get(m.chat.id, 0) >= 1800:
        await say(ctx, owner, m, text, "ai")


async def on_group_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Guruhdagi reklamani o'chiradi (adminlar xabariga tegmaydi)."""
    m = update.effective_message
    if m.is_automatic_forward or (m.sender_chat and m.sender_chat.id == m.chat.id):
        return
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    if not rules.group_ad(m.text or m.caption or "", ents, STATE["bot"]):
        return
    try:
        if m.from_user and not m.sender_chat:
            st = (await ctx.bot.get_chat_member(m.chat.id, m.from_user.id)).status
            if st in ("administrator", "creator"):
                return
        await m.delete()
    except TelegramError as e:
        db.log(0, m.chat.id, "error", f"guruh reklamasi: {e}")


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
        db.log(owner, owner, "error", f"media qayta yuborilmadi: {e}")


async def on_edited(m, ctx):
    u = m.from_user
    owner = await get_owner(ctx, m.business_connection_id)
    if not owner or not await access_ok(ctx, owner):
        return
    text = m.text or m.caption or ""
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    is_owner = bool(u and u.id == owner)
    prev = db.one("SELECT text FROM messages WHERE owner=? AND chat_id=? AND msg_id=? ORDER BY id DESC LIMIT 1",
                  (owner, m.chat.id, m.message_id))
    db.save_message(owner, m.chat.id, m.message_id, m.business_connection_id, u.id if u else 0, is_owner,
                    kind_of(m), text, rules.has_link(text, ents), edited=True, file_id=file_id_of(m),
                    prot=bool(getattr(m, "has_protected_content", False)))
    db.log(owner, m.chat.id, "edited", text[:200])
    if not is_owner and flag(owner, "notify_edit") and (not prev or (prev["text"] or "") != text):
        old = prev["text"] if prev else "(bazada yo'q: bot yoqilgunga qadar yuborilgan)"
        await notify_owner(ctx, owner, f"✏️ {chat_name(owner, m.chat.id)} xabarni tahrir qildi:\n\n"
                                       f"Eski: {old or '<matnsiz>'}\nYangi: {text or '<matnsiz>'}")


async def on_deleted(d, ctx):
    owner = await get_owner(ctx, d.business_connection_id)
    if not owner or not await access_ok(ctx, owner):
        return
    ids = list(d.message_ids)
    name = chat_name(owner, d.chat.id)
    missing = 0
    for i in ids:
        row = db.one("SELECT * FROM messages WHERE owner=? AND chat_id=? AND msg_id=? ORDER BY id DESC LIMIT 1",
                     (owner, d.chat.id, i))
        db.run("UPDATE messages SET deleted=1 WHERE owner=? AND chat_id=? AND msg_id=?", (owner, d.chat.id, i))
        if not row:
            missing += 1
            continue
        if row["is_owner"] or not flag(owner, "notify_del"):  # egasining o'z xabarlari haqida xabar berilmaydi
            continue
        head = f"🗑 {name} xabarni o'chirdi" + (" (tahrirlangan edi)" if row["edited"] else "")
        body = row["text"] or ""
        if row["kind"] == "text":
            await notify_owner(ctx, owner, f"{head}:\n\n{body}")
            continue
        await notify_owner(ctx, owner, f"{head} [{row['kind']}]" + (f":\n\n{body}" if body else ""))
        if row["file_id"] and flag(owner, "media"):
            if row["prot"]:
                await notify_owner(ctx, owner, "🔒 Bu xabar himoyalangan (saqlash taqiqlangan), shuning uchun qayta yuborilmadi.")
            else:
                await resend_saved(ctx, owner, row["kind"], row["file_id"])
    db.log(owner, d.chat.id, "deleted", f"{len(ids)} ta xabar: {ids}" + (f"; bazada yo'q: {missing}" if missing else ""))
    if missing == len(ids) and flag(owner, "notify_del"):
        await notify_owner(ctx, owner, f"🗑 {name} {missing} ta xabarni o'chirdi, lekin ular bot yoqilgunga qadar "
                                       "yuborilgan edi (matni bazada yo'q).")


async def business_router(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.business_connection:
        return await on_connection(update.business_connection, ctx)
    if update.business_message:
        return await on_business_message(update.business_message, ctx)
    if update.edited_business_message:
        return await on_edited(update.edited_business_message, ctx)
    if update.deleted_business_messages:
        return await on_deleted(update.deleted_business_messages, ctx)


# ================================================================ PANEL (shaxsiy chatda)
async def edit(q, text, mk=None):
    try:
        await q.edit_message_text(text[:3900], reply_markup=mk)
    except TelegramError:
        pass


def verify_ready(owner):
    return bool(db.uget(owner, "phone") and rules.find_date(db.uget(owner, "birthdate")))


def screen_home(uid):
    conn = db.one("SELECT 1 FROM connections WHERE user_id=? AND enabled=1", (uid,))
    st = "✅ ulangan" if conn else "❌ ulanmagan (qanday ulash: /help)"
    text = (f"🛠 Boshqaruv paneli\n\n👤 Xabarlarda ismingiz: {owner_name(uid)}\n🔗 Akkaunt: {st}"
            + ("" if verify_ready(uid) else "\n\n⚠️ Raqamingiz berilishi uchun «📞 Raqam va sana» ni to'ldiring."))
    rows = [[(f"👤 Ism: {owner_name(uid)[:25]}", "nm")], [("📞 Raqam va sana", "vf")],
            [("📋 Avto-javoblar", "rl"), ("👋 Matnlar", "txt")], [("🛡 Spam", "sp"), ("🔔 Bildirishnomalar", "nt")],
            [("🗑 Oxirgi o'chirilganlar", "dels"), ("📜 Jurnal", "log")],
            [("ℹ️ Yordam", "help"), ("🔒 Ma'lumotlar", "dt")]]
    if is_admin(uid):
        rows.append([("🔑 Kalitlar", "keys"), ("👑 Admin", "adm")])
    return text, kb(rows)


def screen_verify(owner):
    phone, birth = db.uget(owner, "phone"), db.uget(owner, "birthdate")
    text = ("📞 Raqam va tug'ilgan sana\n\nSuhbatdosh «raqam» yoki «telefon» deb so'rasa, bot avval tug'ilgan sanani so'raydi; "
            "to'g'ri yozsa raqamingizni beradi (1 urinish).\n\n"
            f"📞 Telefon: {phone or '—'}\n🎂 To'g'ri tug'ilgan sana: {birth or '—'}\n\n"
            + ("✅ Tayyor: bot raqamingizni bera oladi." if verify_ready(owner)
               else "⚠️ Ikkalasini ham kiriting, aks holda bot raqam bermaydi."))
    rows = [[("✏️ Telefon raqami", "txe:phone")], [("✏️ Tug'ilgan sana", "txe:birthdate")], [("🔙 Orqaga", "home")]]
    return text, kb(rows)


def screen_rules(owner):
    rs = db.all_("SELECT r.*, (SELECT COUNT(*) FROM rkw WHERE rule_id=r.id) n FROM rules r WHERE r.owner=? ORDER BY r.id", (owner,))
    btn = [[(f"{'🟢' if r['enabled'] else '⚪'} {r['name']} · {r['n']} so'z", f"ru:{r['id']}")] for r in rs]
    btn += [[("➕ Yangi qoida", "rn")], [("🔙 Orqaga", "home")]]
    text = ("📋 Avto-javoblar\n\nHar bir qoida: kalit so'zlar + javob matni. Qoidani tanlab, so'z qo'shing yoki javobni o'zgartiring."
            + ("" if rs else "\n\nHali qoida yo'q."))
    return text, kb(btn)


def screen_rule(owner, rid):
    r = db.one("SELECT * FROM rules WHERE id=? AND owner=?", (rid, owner))
    if not r:
        return None, None
    ks = ", ".join(k["word"] for k in db.all_("SELECT word FROM rkw WHERE rule_id=? ORDER BY id", (rid,))) or "yo'q"
    st = "🟢 yoqilgan" if r["enabled"] else "⚪ o'chiq"
    tg = ("⚪ O'chirish" if r["enabled"] else "🟢 Yoqish", f"rt:{rid}")
    if r["kind"] == "phone":
        text = (f"📞 {r['name']} — {st}\n\nXabarda shu so'zlar bo'lsa, bot avval tug'ilgan sanani so'raydi; to'g'ri yozilsa "
                "raqamingizni beradi (1 urinish). Telefon va sana «📞 Raqam va sana» bo'limida kiritiladi.\n\n"
                f"🔑 Kalit so'zlar: {ks}")
        rows = [[("➕ Kalit so'z qo'shish", f"rk:{rid}"), ("🗑 So'zni o'chirish", f"rkd:{rid}")],
                [("✏️ Sana so'rovi matni", "txe:offer")], [tg],
                [("🗑 Qoidani o'chirish", f"rx:{rid}"), ("🔙 Orqaga", "rl")]]
        return text[:3900], kb(rows)
    text = f"📋 {r['name']} — {st}\n\n💬 Javob:\n{r['reply']}\n\n🔑 Kalit so'zlar: {ks}"
    rows = [[("➕ Kalit so'z qo'shish", f"rk:{rid}"), ("🗑 So'zni o'chirish", f"rkd:{rid}")],
            [("✏️ Javob matnini o'zgartirish", f"rr:{rid}")], [tg],
            [(f"👋 Yangi odamga salomlashuv ham: {'✅' if r['greet'] else '🔕'}", f"rg:{rid}")],
            [("🗑 Qoidani o'chirish", f"rx:{rid}"), ("🔙 Orqaga", "rl")]]
    return text[:3900], kb(rows)


def screen_txt(owner):
    on = "✅" if flag(owner, "greet_on") else "🔕"
    btn = [[(f"👋 Salomlashuv xabari yuborish: {on}", "tg:greet_on:txt")]]
    btn += [[(label, f"txe:{key}")] for key, label in rules.TEXT_LABELS.items() if key not in ("phone", "birthdate")]
    btn.append([("🔙 Orqaga", "home")])
    return ("👋 Matnlar\n\nBirinchi marta yozgan odamga faqat salomlashuv xabari yuboriladi. Telefon va sanani "
            "«📞 Raqam va sana» bo'limida kiritasiz. Qaysi matnni o'zgartiramiz?"), kb(btn)


def screen_spam(owner):
    on = lambda k: "✅" if flag(owner, k) else "🔕"
    words = ", ".join(r["word"] for r in db.all_("SELECT word FROM spamkw WHERE owner=? ORDER BY id", (owner,))) or "yo'q"
    text = ("🛡 Spam sozlamalari\n\nQuyidagilar bor xabarga spam ogohlantirishi yuboriladi "
            f"(siz bilan yozishgan «tanish» chatlarga yuborilmaydi).\n\n🔑 O'zingizning spam so'zlaringiz: {words}")
    rows = [[(f"🔗 Havola: {on('spam_link')}", "tg:spam_link:sp")], [(f"@ belgisi: {on('spam_at')}", "tg:spam_at:sp")],
            [(f"«start» so'zi: {on('spam_start')}", "tg:spam_start:sp")],
            [("➕ Spam so'z qo'shish", "sk"), ("🗑 O'chirish", "skd")],
            [("✏️ Spam xabari matni", "txe:spam")], [("🔙 Orqaga", "home")]]
    return text, kb(rows)


def screen_notify(owner):
    on = lambda k: "✅" if flag(owner, k) else "🔕"
    rows = [[(f"🗑 O'chirilgan xabar haqida xabar: {on('notify_del')}", "tg:notify_del:nt")],
            [(f"✏️ Tahrirlangan xabar haqida xabar: {on('notify_edit')}", "tg:notify_edit:nt")],
            [(f"🎞 O'chirilgan rasm/video/audioni qayta yuborish: {on('media')}", "tg:media:nt")],
            [("🔙 Orqaga", "home")]]
    return "🔔 Bildirishnomalar\n\nBot sizga nimalar haqida xabar berishini tanlang.", kb(rows)


def screen_keys():
    rows = db.all_("SELECT k.code, k.used_by, k.active, u.name FROM keys k LEFT JOIN users u ON u.user_id=k.used_by "
                   "ORDER BY k.rowid DESC LIMIT 15")
    lines, btn = [], [[("➕ Yangi kalit", "kn")]]
    for r in rows:
        if r["used_by"]:
            lines.append(f"{r['code']} — ✅ {r['name'] or r['used_by']}")
        elif r["active"]:
            lines.append(f"{r['code']} — ⏳ bo'sh")
            btn.append([(f"⛔ Bekor qilish: {r['code']}", f"kx:{r['code']}")])
        else:
            lines.append(f"{r['code']} — ⛔ bekor qilingan")
    btn.append([("🔙 Orqaga", "home")])
    return ("🔑 Kirish kalitlari (faqat bot YOPIQ rejimda kerak)\n\nHar bir kalit bir marta ishlaydi. Kalitni odamga yuboring: "
            "u botga /start bosib, kalitni yozadi.\n\n" + ("\n".join(lines) or "Hali kalit yo'q.")), kb(btn)


def screen_users():
    rows = db.all_("SELECT user_id, name FROM users WHERE allowed=1 AND user_id<>? ORDER BY name", (ADMIN_ID,))
    btn = [[(f"⛔ {r['name'] or r['user_id']}", f"ur:{r['user_id']}")] for r in rows[:40]] + [[("🔙 Orqaga", "adm")]]
    return ("👥 Kalit bilan kirganlar (ruxsatni olib tashlash uchun bosing):" if rows else "Hali foydalanuvchi yo'q."), kb(btn)


def screen_admin():
    s = db.stats()
    lb = db.one("SELECT value FROM settings WHERE key='last_backup'")
    text = (f"👑 Admin\n\n👤 Foydalanuvchilar: {s['users']}\n🔗 Ulanganlar: {s['conn']}\n💾 Saqlangan xabarlar: {s['msgs']}\n"
            f"📢 Majburiy kanal: {CHANNEL}\n"
            f"🚪 Kirish rejimi: {'🔓 ochiq (kalitsiz)' if is_open() else '🔒 yopiq (kalit bilan)'}\n"
            f"🗄 Zaxira: {lb['value'] if lb else 'hali olinmagan'}")
    rows = [[("🔒 Yopiq rejimga qaytish" if is_open() else "🔓 Ochiq rejimni yoqish (kalitsiz)", "op")],
            [("💾 Zaxirani hozir olish", "bk")], [("👥 Kalit bilan kirganlar", "au"), ("🔑 Kalitlar", "keys")],
            [("🔙 Orqaga", "home")]]
    return text, kb(rows)


HELP = ("📖 QANDAY ULANADI?\n\n"
        "1️⃣ Shu botga /start bosing va ismingizni yozing — suhbatdoshlarga shu ism ko'rinadi.\n"
        "2️⃣ Telegram → Sozlamalar → Business → Chatbotlar (yoki «Chatlarni avtomatlashtirish») ga kiring.\n"
        "3️⃣ @{bot} ni qo'shing va «Xabarlarga javob berish» ruxsatini yoqing.\n\n"
        "✅ Tayyor! Endi sizga yangi odam yozsa, bot sizning nomingizdan salomlashadi.\n\n"
        "🤖 Bot nima qiladi?\n"
        "• yangi odamga salomlashadi;\n"
        "• «salom», «narx» kabi kalit so'zlarga tayyor javob beradi;\n"
        "• «raqam/telefon» deb so'ragan odamdan tug'ilgan sanani so'rab, to'g'ri bo'lsa raqamingizni beradi;\n"
        "• spam va havolali xabarlarga ogohlantirish beradi;\n"
        "• xabar o'chirilsa yoki tahrirlansa (rasm, video, audio ham) sizga yuboradi.\n\n"
        "🛠 Hammasini /start dagi panelda o'zgartirasiz: ism, telefon va sana, avto-javoblar, matnlar.\n\n"
        "⚠️ Bilish kerak: bot faqat shaxsiy chatlarda va oxirgi 24 soat ichida yozgan odamlarga javob beradi. "
        "Bir martalik (view-once) rasm/video saqlanmaydi. Xabarlar {days} kun saqlanadi; «Ma'lumotlar» bo'limida o'chirishingiz mumkin.\n\n"
        "{access}")


async def send_help(msg, ctx):
    access = ("📢 Botdan foydalanish uchun {channel} kanaliga obuna bo'ling." if is_open()
              else "🔒 Bot hozir yopiq: kirish uchun bot egasidan kalit oling va {channel} kanaliga obuna bo'ling.")
    await msg.reply_text(HELP.replace("{access}", access).replace("{bot}", STATE["bot"] or "bot")
                         .replace("{days}", str(RETENTION_DAYS)).replace("{channel}", CHANNEL))


async def cmd_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Sizning Telegram ID raqamingiz: {update.effective_user.id}")


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    db.ensure_user(u.id, u.first_name, u.username)
    g = await gate_msg(ctx, u.id)
    if g:
        return await update.message.reply_text(g[0], reply_markup=g[1])
    await send_help(update.message, ctx)


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    db.ensure_user(u.id, u.first_name, u.username)
    ctx.user_data["mode"] = None
    g = await gate_msg(ctx, u.id)
    if g:
        return await update.message.reply_text(g[0], reply_markup=g[1])
    if not db.uget(u.id, "dname"):  # birinchi ro'yxatdan o'tish: avval xabarlarda ko'rinadigan ism
        ctx.user_data["mode"] = ("dname", True)
        return await update.message.reply_text(
            f"Assalomu alaykum, {u.first_name}! 👋\nMen shaxsiy yordamchi botman: akkauntingizga ulanib, siz yo'q paytingizda yangi "
            "odamlarga javob beraman.\n\n✍️ Avval ismingizni yozing — suhbatdoshlarga xabarlarda shu ism ko'rinadi "
            "(masalan: Kuchimboyev). Keyin istagan paytda panelda o'zgartira olasiz.")
    text, mk = screen_home(u.id)
    await update.message.reply_text(text, reply_markup=mk)


async def try_key(update: Update, ctx: ContextTypes.DEFAULT_TYPE, t):
    u = update.effective_user
    code = re.sub(r"\W", "", t).upper()
    if not re.fullmatch(r"[0-9A-F]{8}", code):
        return await update.message.reply_text("🔒 Bu bot hozir yopiq. Kirish uchun bot egasidan kalit oling va shu yerga yuboring.")
    if db.count_recent(u.id, "key_fail", 3600) >= 5:
        return await update.message.reply_text("Juda ko'p noto'g'ri urinish. Keyinroq urinib ko'ring.")
    if db.use_key(code, u.id):
        db.log(u.id, u.id, "key_ok", code)
        await update.message.reply_text("✅ Kirish ochildi!")
        await cmd_start(update, ctx)
    else:
        db.log(u.id, u.id, "key_fail", "")
        await update.message.reply_text("❌ Kalit noto'g'ri yoki allaqachon ishlatilgan.")


def add_words(t, adder):
    added, dup, short = [], [], []
    for w in re.split(r"[\n,;]+", t):
        w = w.strip()
        if not w:
            continue
        n = rules.norm(w)
        res = adder(w[:60], n)
        if res:
            added.append(w)
            if len(n) < 3:
                short.append(w)
        elif res is False:
            dup.append(w)
    msg = f"✅ Qo'shildi: {', '.join(added)}" if added else "Yangi so'z qo'shilmadi."
    if dup:
        msg += f"\nAllaqachon bor: {', '.join(dup)}"
    if short:
        msg += f"\n⚠️ Qisqa so'z ({', '.join(short)}) faqat alohida so'z sifatida topiladi."
    return msg


async def on_user_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    db.ensure_user(u.id, u.first_name, u.username)
    t = update.message.text.strip()
    if not allowed(u.id):
        return await try_key(update, ctx, t)
    g = await gate_msg(ctx, u.id)
    if g:
        return await update.message.reply_text(g[0], reply_markup=g[1])
    mode = ctx.user_data.get("mode")
    if not mode:
        return await update.message.reply_text("Panel: /start  •  Yo'riqnoma: /help")
    k = mode[0]
    if k == "dname":
        name = t[:40].strip()
        if len(name) < 2:
            return await update.message.reply_text("Ism kamida 2 ta belgidan iborat bo'lsin. Qayta yozing:")
        db.uput(u.id, "dname", name)
        ctx.user_data["mode"] = None
        if mode[1]:  # birinchi ro'yxatdan o'tish
            await update.message.reply_text(f"✅ Rahmat! Xabarlarda siz «{name}» deb ko'rinasiz.\n\n"
                                            "Endi botni Telegram'ga ulang — qisqa yo'riqnoma: /help")
        else:
            await update.message.reply_text(f"✅ Ism o'zgartirildi: {name}")
        text, mk = screen_home(u.id)
        await update.message.reply_text(text, reply_markup=mk)
    elif k == "kw":
        rid = mode[1]
        if not db.one("SELECT 1 FROM rules WHERE id=? AND owner=?", (rid, u.id)):
            ctx.user_data["mode"] = None
            return await update.message.reply_text("Qoida topilmadi. /start")
        if db.one("SELECT COUNT(*) c FROM rkw WHERE rule_id=?", (rid,))["c"] >= 200:
            return await update.message.reply_text("Bu qoidada kalit so'zlar limiti (200) to'ldi.")
        msg = add_words(t, lambda w, n: db.add_rule_kw(rid, w, n))
        await update.message.reply_text(msg + "\nYana yuboring yoki tugating.", reply_markup=kb([[("✔ Tugatdim", f"ru:{rid}")]]))
    elif k == "spam":
        msg = add_words(t, lambda w, n: db.add_spam_kw(u.id, w, n))
        await update.message.reply_text(msg + "\nYana yuboring yoki tugating.", reply_markup=kb([[("✔ Tugatdim", "sp")]]))
    elif k == "rtext":
        rid = mode[1]
        if db.one("SELECT 1 FROM rules WHERE id=? AND owner=?", (rid, u.id)):
            db.run("UPDATE rules SET reply=? WHERE id=?", (t[:3500], rid))
        ctx.user_data["mode"] = None
        text, mk = screen_rule(u.id, rid)
        await update.message.reply_text(("✅ Saqlandi.\n\n" + text) if text else "Qoida topilmadi.", reply_markup=mk)
    elif k == "rnew1":
        ctx.user_data["mode"] = ("rnew2", t[:30])
        await update.message.reply_text("Endi shu qoida uchun javob matnini yuboring:", reply_markup=kb([[("❌ Bekor", "rl")]]))
    elif k == "rnew2":
        if db.one("SELECT COUNT(*) c FROM rules WHERE owner=?", (u.id,))["c"] >= 20:
            ctx.user_data["mode"] = None
            return await update.message.reply_text("Qoidalar limiti (20) to'ldi.")
        rid = db.new_rule(u.id, mode[1], t[:3500])
        ctx.user_data["mode"] = ("kw", rid)
        await update.message.reply_text("✅ Qoida yaratildi. Endi kalit so'zlarni yuboring (har birini alohida yoki vergul bilan):",
                                        reply_markup=kb([[("✔ Tugatdim", f"ru:{rid}")]]))
    elif k == "txt":
        key, value = mode[1], t
        back = "vf" if key in ("phone", "birthdate") else "txt"
        if key in ("phone", "birthdate", "ad") and t == "-":
            value = ""
        elif key == "birthdate":
            value = rules.find_date(t)
            if not value:
                return await update.message.reply_text("Sana DD.MM.YYYY shaklida bo'lishi kerak (masalan: 31.12.1999). Qayta yuboring:")
        elif key == "phone":
            if len(re.sub(r"\D", "", t)) < 7:
                return await update.message.reply_text("Telefon raqamni to'liq yozing (masalan: +998901234567). Qayta yuboring:")
            value = t[:30]
        ctx.user_data["mode"] = None
        db.uput(u.id, key, value)
        await update.message.reply_text(f"✅ Saqlandi: {rules.TEXT_LABELS[key]}",
                                        reply_markup=kb([[("🔙 " + ("Raqam va sana" if back == "vf" else "Matnlar"), back)]]))


async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    p = (q.data or "").split(":")
    c = p[0]
    await q.answer()
    db.ensure_user(uid, q.from_user.first_name, q.from_user.username)
    ud = ctx.user_data

    if c == "chk":  # obunani qayta tekshirish
        if allowed(uid) and await subscribed(ctx, uid, force=True):
            return await edit(q, *screen_home(uid))
        g = await gate_msg(ctx, uid)
        return await edit(q, ("⏳ Hali obuna bo'lmagansiz.\n\n" + g[0]) if g else "Ruxsat yo'q.", g[1] if g else None)
    g = await gate_msg(ctx, uid)
    if g:
        return await edit(q, g[0], g[1])
    if c == "op" and is_admin(uid):  # kirish rejimini almashtirish: ochiq <-> yopiq (kalit bilan)
        db.run("INSERT OR REPLACE INTO settings(key, value) VALUES('open_access', ?)", ("0" if is_open() else "1",))
        c = "adm"

    def own(rid):
        return db.one("SELECT * FROM rules WHERE id=? AND owner=?", (rid, uid))

    async def show_rule(rid):
        text, mk = screen_rule(uid, rid)
        await edit(q, text or "Qoida topilmadi.", mk or kb([[("🔙 Orqaga", "rl")]]))

    if c == "home":
        ud["mode"] = None
        await edit(q, *screen_home(uid))
    elif c == "nm":
        ud["mode"] = ("dname", False)
        await edit(q, f"👤 Hozirgi ism: {owner_name(uid)}\n\nXabarlarda ko'rinadigan yangi ismni yuboring "
                      "(masalan: Kuchimboyev):", kb([[("❌ Bekor", "home")]]))
    elif c == "vf":
        ud["mode"] = None
        await edit(q, *screen_verify(uid))
    elif c == "help":
        await send_help(q.message, ctx)
    elif c == "rl":
        ud["mode"] = None
        await edit(q, *screen_rules(uid))
    elif c == "ru":
        ud["mode"] = None
        await show_rule(int(p[1]))
    elif c == "rn":
        ud["mode"] = ("rnew1",)
        await edit(q, "➕ Yangi qoida\n\nQoida nomini yozing (masalan: Narx):", kb([[("❌ Bekor", "rl")]]))
    elif c == "rk":
        rid = int(p[1])
        if own(rid):
            ud["mode"] = ("kw", rid)
            await edit(q, "➕ Kalit so'zlarni yuboring — har birini alohida xabar qilib (yoki vergul bilan). Kirill/lotin, katta-kichik harf va "
                          "qo'shimchalar avtomatik hisobga olinadi. 1–3 harfli so'z faqat alohida so'z sifatida topiladi.\n\n"
                          "Tugagach «✔ Tugatdim» ni bosing.", kb([[("✔ Tugatdim", f"ru:{rid}")]]))
    elif c in ("rkd", "rkx"):
        rid = int(p[1])
        if own(rid):
            if c == "rkx":
                db.run("DELETE FROM rkw WHERE id=? AND rule_id=?", (int(p[2]), rid))
            ud["mode"] = None
            rows = db.all_("SELECT id, word FROM rkw WHERE rule_id=? ORDER BY id", (rid,))
            btn = [[(f"🗑 {r['word']}", f"rkx:{rid}:{r['id']}")] for r in rows[:40]] + [[("🔙 Orqaga", f"ru:{rid}")]]
            await edit(q, "O'chirish uchun kalit so'zni tanlang:" if rows else "Kalit so'z yo'q.", kb(btn))
    elif c == "rr":
        rid = int(p[1])
        r = own(rid)
        if r:
            ud["mode"] = ("rtext", rid)
            await edit(q, f"✏️ Hozirgi javob:\n{r['reply']}\n\nYangi javob matnini yuboring ({{name}} — ismingiz):",
                       kb([[("❌ Bekor", f"ru:{rid}")]]))
    elif c in ("rt", "rg"):
        rid = int(p[1])
        r = own(rid)
        if r:
            col = "enabled" if c == "rt" else "greet"
            db.run(f"UPDATE rules SET {col}=? WHERE id=?", (0 if r[col] else 1, rid))
        await show_rule(rid)
    elif c == "rx":
        rid = int(p[1])
        if own(rid):
            await edit(q, "🗑 Bu qoida va uning kalit so'zlari o'chiriladi. Davom etamizmi?",
                       kb([[("✅ Ha", f"rxo:{rid}"), ("❌ Yo'q", f"ru:{rid}")]]))
    elif c == "rxo":
        rid = int(p[1])
        if own(rid):
            db.run("DELETE FROM rkw WHERE rule_id=?", (rid,))
            db.run("DELETE FROM rules WHERE id=?", (rid,))
        await edit(q, *screen_rules(uid))
    elif c == "txt":
        ud["mode"] = None
        await edit(q, *screen_txt(uid))
    elif c == "txe":
        key = p[1]
        if key in rules.TEXT_LABELS:
            ud["mode"] = ("txt", key)
            back = "vf" if key in ("phone", "birthdate") else "txt"
            cur = T(uid, key) or "(bo'sh)"
            await edit(q, f"{rules.TEXT_LABELS[key]}\n\nHozirgi qiymat:\n{cur}\n\n"
                          "Yangi qiymatni yuboring ({name} — ismingiz, {phone} — raqamingiz, {bot} — bot):",
                       kb([[("♻️ Standartga qaytarish / tozalash", f"txr:{key}")], [("❌ Bekor", back)]]))
    elif c == "txr":
        db.run("DELETE FROM uset WHERE owner=? AND key=?", (uid, p[1]))
        ud["mode"] = None
        await edit(q, *(screen_verify(uid) if p[1] in ("phone", "birthdate") else screen_txt(uid)))
    elif c == "tg":
        key, scr = p[1], p[2]
        if key in TOGGLES:
            db.uput(uid, key, "0" if flag(uid, key) else "1")
        await edit(q, *{"nt": screen_notify, "sp": screen_spam, "txt": screen_txt}.get(scr, screen_notify)(uid))
    elif c == "sp":
        ud["mode"] = None
        await edit(q, *screen_spam(uid))
    elif c == "sk":
        ud["mode"] = ("spam",)
        await edit(q, "➕ Spam so'zlarini yuboring (har birini alohida yoki vergul bilan). Xabarda shu so'z bo'lsa, ogohlantirish yuboriladi.",
                   kb([[("✔ Tugatdim", "sp")]]))
    elif c in ("skd", "skx"):
        if c == "skx":
            db.run("DELETE FROM spamkw WHERE id=? AND owner=?", (int(p[1]), uid))
        rows = db.all_("SELECT id, word FROM spamkw WHERE owner=? ORDER BY id", (uid,))
        btn = [[(f"🗑 {r['word']}", f"skx:{r['id']}")] for r in rows[:40]] + [[("🔙 Orqaga", "sp")]]
        await edit(q, "O'chirish uchun so'zni tanlang:" if rows else "Spam so'z yo'q.", kb(btn))
    elif c == "nt":
        ud["mode"] = None
        await edit(q, *screen_notify(uid))
    elif c == "dels":
        rows = db.all_("SELECT datetime(m.ts,'+5 hours') t, m.chat_id, m.kind, m.text, m.sender FROM messages m "
                       "WHERE m.owner=? AND m.id IN (SELECT MAX(id) FROM messages WHERE owner=? GROUP BY chat_id, msg_id) "
                       "AND m.deleted=1 AND m.is_owner=0 ORDER BY m.id DESC LIMIT 10", (uid, uid))
        lines = [f"{r['t'][5:16]} · {r['sender'] or chat_name(uid, r['chat_id'])}: {(r['text'] or '<' + r['kind'] + '>')[:80]}"
                 for r in rows]
        await edit(q, "🗑 Oxirgi o'chirilgan xabarlar:\n\n" + ("\n".join(lines) or "Hali yo'q."),
                   kb([[("🔄 Yangilash", "dels")], [("🔙 Orqaga", "home")]]))
    elif c == "log":
        rows = db.all_("SELECT datetime(ts,'+5 hours') t, chat_id, action, details FROM log WHERE owner=? "
                       "ORDER BY id DESC LIMIT 15", (uid,))
        lines = [f"{r['t'][5:16]} · {r['action']} · {(r['details'] or '')[:50]}" for r in rows]
        await edit(q, "📜 Oxirgi harakatlar:\n\n" + ("\n".join(lines) or "Hali harakat yo'q."),
                   kb([[("🔄 Yangilash", "log")], [("🔙 Orqaga", "home")]]))
    elif c == "keys" and is_admin(uid):
        await edit(q, *screen_keys())
    elif c == "kn" and is_admin(uid):
        code = db.new_key()
        text, mk = screen_keys()
        await edit(q, f"🆕 Yangi kalit: {code}\n\n" + text, mk)
    elif c == "kx" and is_admin(uid):
        db.run("UPDATE keys SET active=0 WHERE code=? AND used_by IS NULL", (p[1],))
        await edit(q, *screen_keys())
    elif c == "au" and is_admin(uid):
        await edit(q, *screen_users())
    elif c == "ur" and is_admin(uid):
        db.run("UPDATE users SET allowed=0 WHERE user_id=? AND user_id<>?", (int(p[1]), ADMIN_ID))
        await edit(q, *screen_users())
    elif c == "adm" and is_admin(uid):
        await edit(q, *screen_admin())
    elif c == "bk" and is_admin(uid):
        try:
            ok = await backup.make(ctx.bot, ADMIN_ID, force=True)
        except Exception as e:  # noqa: BLE001
            ok = False
            db.log(uid, uid, "error", f"zaxira: {e}")
        await edit(q, "💾 Zaxira olindi: shu chatdagi qadalgan fayl." if ok else "⚠️ Zaxira yuborilmadi. Render logini tekshiring.",
                   kb([[("🔙 Orqaga", "adm")]]))
    elif c == "dt":
        n = db.one("SELECT COUNT(*) c FROM messages WHERE owner=?", (uid,))["c"]
        k = db.one("SELECT COUNT(*) c FROM contacts2 WHERE owner=?", (uid,))["c"]
        await edit(q, f"🔒 Ma'lumotlar\n\nSaqlangan xabarlar: {n}\nKontaktlar: {k}\n"
                      f"Xabarlar {RETENTION_DAYS} kundan keyin avtomatik o'chadi.",
                   kb([[("🧹 Tarixni o'chirish", "dt1")], [("❌ Hisobni butunlay o'chirish", "dt2")], [("🔙 Orqaga", "home")]]))
    elif c == "dt1":
        await edit(q, "🧹 Barcha saqlangan xabarlar, jurnal va kontaktlar o'chiriladi (sozlamalar qoladi). Davom etamizmi?",
                   kb([[("✅ Ha", "dt1o"), ("❌ Yo'q", "dt")]]))
    elif c == "dt1o":
        db.wipe(uid, False)
        await edit(q, "✅ Tarix o'chirildi.", kb([[("🔙 Panel", "home")]]))
    elif c == "dt2":
        await edit(q, "❌ Hisobingiz butunlay o'chiriladi: xabarlar, sozlamalar, qoidalar. Qayta boshlash uchun /start kerak. "
                      "Davom etamizmi?", kb([[("✅ Ha, o'chirish", "dt2o"), ("❌ Yo'q", "dt")]]))
    elif c == "dt2o":
        db.wipe(uid, True)
        ud["mode"] = None
        await edit(q, "✅ Hisobingiz o'chirildi. Qayta boshlash: /start")


async def on_error(update, ctx):
    print("XATO:", ctx.error)
    try:
        db.log(0, 0, "error", str(ctx.error)[:200])
    except Exception:  # noqa: BLE001
        pass


async def purge_loop():
    while True:
        try:
            db.purge_old(RETENTION_DAYS)
        except Exception as e:  # noqa: BLE001
            print("tozalashda xato:", e)
        await asyncio.sleep(6 * 3600)


async def post_init(app):
    STATE["bot"] = app.bot.username or ""
    await backup.restore_if_empty(app.bot, ADMIN_ID)      # Render diski o'chgan bo'lsa, zaxiradan tiklaydi
    db.migrate(ADMIN_ID, OWNER_PHONE, ADMIN_BIRTH)
    db.migrate_v3(ADMIN_ID, ADMIN_DISPLAY)
    if ADMIN_ID:
        db.ensure_user(ADMIN_ID)
    s = db.stats()
    print(f"Baza: {db.PATH} | foydalanuvchilar: {s['users']} | ulanganlar: {s['conn']} | rejim: "
          f"{'ochiq' if is_open() else 'yopiq'}")
    if not os.getenv("DATA_DIR"):
        print("ESLATMA: DATA_DIR yo'q — server qayta ishga tushsa baza o'chadi, lekin Telegram zaxirasi tiklaydi.")
    app.bot_data["purge"] = asyncio.create_task(purge_loop())
    app.bot_data["backup"] = asyncio.create_task(backup.loop(app.bot, ADMIN_ID))
    try:
        from telegram import BotCommand
        await app.bot.set_my_commands([BotCommand("start", "Panel"), BotCommand("help", "Yo'riqnoma"),
                                       BotCommand("id", "Telegram ID")])
    except TelegramError:
        pass


async def post_stop(app):
    """Server to'xtayotganda oxirgi zaxirani yuboradi (SIGTERM)."""
    try:
        await backup.make(app.bot, ADMIN_ID)
    except Exception as e:  # noqa: BLE001
        print("To'xtashdagi zaxira xatosi:", e)


def check_version():
    try:
        v = tuple(int(x) for x in re.findall(r"\d+", telegram.__version__)[:2])
    except Exception:  # noqa: BLE001
        return
    if v < (21, 1):
        sys.exit(f"python-telegram-bot eski ({telegram.__version__}). Yangilang: pip install -U python-telegram-bot")


def main():
    if not TOKEN:
        sys.exit("BOT_TOKEN topilmadi. Render'da Environment yoki .env fayliga bot tokenini yozing.")
    check_version()
    db.init()
    if not ADMIN_ID:
        print("DIQQAT: ADMIN_ID yo'q — zaxira va admin funksiyalari ishlamaydi. Botga /id yozib raqamingizni oling.")
    builder = Application.builder().token(TOKEN).post_init(post_init)
    if hasattr(builder, "post_stop"):
        builder = builder.post_stop(post_stop)
    app = builder.build()
    priv = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", cmd_start, filters=priv))
    app.add_handler(CommandHandler("help", cmd_help, filters=priv))
    app.add_handler(CommandHandler("id", cmd_id, filters=priv))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.UpdateType.MESSAGES
                                   & (filters.TEXT | filters.CAPTION), on_group_message))
    app.add_handler(MessageHandler(priv & filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND, on_user_text))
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
