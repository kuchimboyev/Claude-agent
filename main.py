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

import db
import rules

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
TOKEN = os.getenv("BOT_TOKEN", "").strip()
_m = re.search(r"\d+", os.getenv("ADMIN_ID", ""))
ADMIN_ID = int(_m.group()) if _m else 0  # bosh admin: statistika va majburiy obunani boshqaradi
# Faqat bosh admin (ADMIN_ID) uchun boshlang'ich qiymatlar (bazaga birinchi marta yozilganda):
OWNER_PHONE = os.getenv("OWNER_PHONE", "").strip()
OWNER_BIRTHDATE = os.getenv("OWNER_BIRTHDATE", "").strip()
ADMIN_KW_REPLY = os.getenv("ADMIN_KW_REPLY",
                           "@Shedevr_javobbot ushbu bot orqali kitoblarning javoblarini javobini olishingiz mumkin.").strip()
# Majburiy obuna kanallari (vergul bilan): @kanal1,@kanal2. Admin paneldan ham qo'shish mumkin.
ENV_CHANNELS = [x for x in re.split(r"[,\s]+", os.getenv("REQUIRED_CHANNELS", "")) if x]


def kb(rows):
    return M([[B(t, callback_data=d) for t, d in r] for r in rows])


def is_admin(uid):
    return bool(ADMIN_ID) and uid == ADMIN_ID


# ================================================================ foydalanuvchi (biznes egasi) va uning matnlari
def ensure_owner(user, connected=None):
    """Foydalanuvchini bazaga yozadi. Birinchi marta bo'lsa, bosh admin uchun boshlang'ich sozlamalarni qo'yadi."""
    if not user:
        return
    name = user.first_name or user.full_name or "egasi"
    fresh = db.one("SELECT 1 FROM owners WHERE user_id=?", (user.id,)) is None
    db.run("INSERT INTO owners(user_id, name, username) VALUES(?,?,?) "
           "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, username=excluded.username",
           (user.id, name, user.username))
    if connected is not None:
        db.run("UPDATE owners SET connected=? WHERE user_id=?", (int(connected), user.id))
    if fresh and is_admin(user.id):
        if OWNER_PHONE:
            db.set_owner_setting(user.id, "phone", OWNER_PHONE)
        if OWNER_BIRTHDATE:
            db.set_owner_setting(user.id, "birthdate", OWNER_BIRTHDATE)
        if ADMIN_KW_REPLY:
            db.set_owner_setting(user.id, "kw_reply", ADMIN_KW_REPLY)
            db.add_keyword(user.id, "javob", rules.norm("javob"))


def T(owner, key):
    return db.get_owner_setting(owner, key, rules.DEFAULTS.get(key, ""))


def owner_name(owner):
    r = db.one("SELECT name FROM owners WHERE user_id=?", (owner,))
    return (r["name"] if r and r["name"] else "egasi")


def render(owner, text, **extra):
    out = text.replace("{name}", owner_name(owner))
    for k, v in extra.items():
        out = out.replace("{" + k + "}", v)
    return out


def flag(owner, key):
    return db.get_owner_setting(owner, key, "1") == "1"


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
    r = db.one("SELECT name, username FROM contacts WHERE owner_id=? AND chat_id=?", (owner, chat_id))
    if not r:
        return str(chat_id)
    return (r["name"] or str(chat_id)) + (f" (@{r['username']})" if r["username"] else "")


_last_clean = 0.0


def maybe_cleanup():
    """Eski xabarlar/jurnal 7 kundan keyin o'chiriladi (maxfiylik va hajm uchun)."""
    global _last_clean
    if time.time() - _last_clean > 6 * 3600:
        _last_clean = time.time()
        db.cleanup(7)


# ================================================================ BIZNES: kelgan xabarlarga avtojavob
async def say(ctx, owner, m, text, action, details=""):
    """Egasining nomidan javob yuboradi (oxiriga majburiy reklama qo'shiladi) va harakatni bazaga yozadi."""
    try:
        await ctx.bot.send_message(chat_id=m.chat.id, text=(text + rules.AD_TEXT)[:4096],
                                   business_connection_id=m.business_connection_id)
        db.log(owner, m.chat.id, action, details or text[:100])
        return True
    except TelegramError as e:
        db.log(owner, m.chat.id, "error", f"{action}: {e}")
        if "peer_invalid" in str(e).lower():
            print("MASLAHAT: Telegram > Chatlarni avtomatlashtirish > bot > Bot ruxsatlari: «Xabarlarga javob berish» "
                  "yoqilganini va bu chat «Istisno qilingan chatlar» ichida yo'qligini tekshiring.")
        return False


async def on_connection(bc):
    can_reply = getattr(bc, "can_reply", None)
    if can_reply is None:
        can_reply = getattr(getattr(bc, "rights", None), "can_reply", None)
    ensure_owner(bc.user, connected=bool(bc.is_enabled))
    db.run("INSERT OR REPLACE INTO connections(conn_id, user_id, enabled, can_reply) VALUES(?,?,?,?)",
           (bc.id, bc.user.id, int(bool(bc.is_enabled)), int(bool(can_reply))))
    db.log(bc.user.id, 0, "connection", f"{'yoqildi' if bc.is_enabled else 'uzildi'}; javob yozish: {can_reply}")


async def get_owner(ctx, conn):
    """Ulanish (conn) kimga tegishli ekanini qaytaradi. Aniqlab bo'lmasa None (boshqaning sozlamasi ishlatilmaydi)."""
    r = db.one("SELECT user_id FROM connections WHERE conn_id=?", (conn,))
    if r:
        return r["user_id"]
    try:
        bc = await ctx.bot.get_business_connection(conn)
        await on_connection(bc)
        return bc.user.id
    except Exception as e:  # noqa: BLE001
        db.log(0, 0, "error", f"get_business_connection: {e}")
        return None


async def on_business_message(m, ctx):
    u = m.from_user
    if not u or u.is_bot:
        return
    maybe_cleanup()
    chat = m.chat.id
    conn = m.business_connection_id
    owner = await get_owner(ctx, conn)
    if owner is None:
        return
    text = m.text or m.caption or ""
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    link = rules.is_ad(text, ents)
    kind = kind_of(m)
    is_owner = u.id == owner
    db.save_message(owner, chat, m.message_id, conn, u.id, is_owner, kind, text, link, file_id=file_id_of(m))

    if is_owner:  # egasi shu chatda o'zi yozdi: tanish deb belgilanadi, avtojavob berilmaydi
        db.touch_contact(owner, chat, m.chat.full_name, m.chat.username, known=True)
        db.log(owner, chat, "owner_message", (text or f"<{kind}>")[:100])
        return

    db.touch_contact(owner, chat, u.full_name, u.username)
    db.log(owner, chat, "incoming", (text or f"<{kind}>")[:200])

    c = dict(db.one("SELECT * FROM contacts WHERE owner_id=? AND chat_id=?", (owner, chat)))
    kws = [r["norm"] for r in db.all_("SELECT norm FROM keywords WHERE owner_id=?", (owner,))]
    greet = flag(owner, "greet_auto") and bool(rules.match_greet(text, T(owner, "greet_words")))
    action = rules.decide(text, link, c, kws, T(owner, "birthdate"), greet)

    if action == "spam":
        if not db.recent(owner, chat, "spam_warning", 60):
            await say(ctx, owner, m, render(owner, T(owner, "spam")), "spam_warning")
    elif action == "keyword":
        reply = T(owner, "kw_reply")
        if reply and not db.recent(owner, chat, "keyword_reply", 20):
            await say(ctx, owner, m, render(owner, reply), "keyword_reply",
                      f"kalit so'z: {rules.match_keyword(text, kws)}")
    elif action == "greet":
        if T(owner, "greet_reply") and not db.recent(owner, chat, "greet_reply", 20):
            await say(ctx, owner, m, render(owner, T(owner, "greet_reply")), "greet_reply",
                      f"salom: {rules.match_greet(text, T(owner, 'greet_words'))}")
    elif action == "first_contact":
        verify = bool(T(owner, "phone") and T(owner, "birthdate"))  # sana-tekshiruv faqat ikkalasi sozlangan bo'lsa
        if await say(ctx, owner, m, render(owner, T(owner, "greeting")), "greeting"):
            if verify:
                await asyncio.sleep(1.5)
                await say(ctx, owner, m, render(owner, T(owner, "offer")), "offer")
                db.run("UPDATE contacts SET greeted=1, state='awaiting' WHERE owner_id=? AND chat_id=?", (owner, chat))
            else:
                db.run("UPDATE contacts SET greeted=1 WHERE owner_id=? AND chat_id=?", (owner, chat))
    elif action == "date_ok":
        phone = T(owner, "phone")
        out = (render(owner, T(owner, "ok_text"), phone=phone) if phone
               else render(owner, "✅ To'g'ri! Raqam hali sozlanmagan, {name} o'zi bog'lanadi."))
        db.run("UPDATE contacts SET state='verified' WHERE owner_id=? AND chat_id=?", (owner, chat))
        await say(ctx, owner, m, out, "date_ok", f"kiritilgan sana: {rules.find_date(text)} (to'g'ri)")
    elif action == "date_fail":
        db.run("UPDATE contacts SET state='failed' WHERE owner_id=? AND chat_id=?", (owner, chat))
        await say(ctx, owner, m, render(owner, T(owner, "fail_text")), "date_fail",
                  f"kiritilgan sana: {rules.find_date(text)} (noto'g'ri)")
    elif action == "remind":
        db.run("UPDATE contacts SET reminded=1 WHERE owner_id=? AND chat_id=?", (owner, chat))
        await say(ctx, owner, m, render(owner, T(owner, "remind_text")), "remind")


async def notify_owner(ctx, owner, text):
    try:
        await ctx.bot.send_message(owner, text[:4000])
    except TelegramError as e:
        db.log(owner, 0, "error", f"egasiga xabar yuborilmadi: {e}")


async def resend_saved(ctx, owner, kind, file_id):
    """O'chirilgan mediani file_id orqali egasiga qayta yuboradi."""
    if kind not in ("photo", "video", "voice", "audio", "document", "animation", "video_note", "sticker"):
        return
    send = getattr(ctx.bot, "send_" + kind, None)
    if not send:
        return
    try:
        await send(owner, file_id)
    except TelegramError as e:
        db.log(owner, 0, "error", f"media qayta yuborilmadi: {e}")


async def on_edited(m, ctx):
    u = m.from_user
    owner = await get_owner(ctx, m.business_connection_id)
    if owner is None:
        return
    text = m.text or m.caption or ""
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    is_owner = bool(u and u.id == owner)
    prev = db.one("SELECT text FROM messages WHERE owner_id=? AND chat_id=? AND msg_id=? ORDER BY id DESC LIMIT 1",
                  (owner, m.chat.id, m.message_id))
    db.save_message(owner, m.chat.id, m.message_id, m.business_connection_id, u.id if u else 0, is_owner,
                    kind_of(m), text, rules.is_ad(text, ents), edited=True, file_id=file_id_of(m))
    db.log(owner, m.chat.id, "edited", text[:200])
    if not is_owner and flag(owner, "notify_edit") and (not prev or (prev["text"] or "") != text):
        old = prev["text"] if prev else "(bazada yo'q: bot yoqilgunga qadar yuborilgan)"
        await notify_owner(ctx, owner, f"✏️ {chat_name(owner, m.chat.id)} xabarni tahrir qildi:\n\n"
                                       f"Eski: {old or '<matnsiz>'}\nYangi: {text or '<matnsiz>'}")


async def on_deleted(d, ctx):
    owner = await get_owner(ctx, d.business_connection_id)
    if owner is None:
        return
    ids = list(d.message_ids)
    name = chat_name(owner, d.chat.id)
    missing = 0
    for i in ids:
        row = db.one("SELECT * FROM messages WHERE owner_id=? AND chat_id=? AND msg_id=? ORDER BY id DESC LIMIT 1",
                     (owner, d.chat.id, i))
        db.run("UPDATE messages SET deleted=1 WHERE owner_id=? AND chat_id=? AND msg_id=?", (owner, d.chat.id, i))
        if not row:
            missing += 1
            continue
        if row["is_owner"] or not flag(owner, "notify_del"):  # egasining o'z xabarlari haqida xabar berilmaydi
            continue
        head = f"🗑 {name} xabarni o'chirdi" + (" (tahrirlangan edi)" if row["edited"] else "")
        body = row["text"] or ""
        if row["kind"] == "text":
            await notify_owner(ctx, owner, f"{head}:\n\n{body}")
        else:
            await notify_owner(ctx, owner, f"{head} [{row['kind']}]" + (f":\n\n{body}" if body else ""))
            if row["file_id"]:
                await resend_saved(ctx, owner, row["kind"], row["file_id"])
    db.log(owner, d.chat.id, "deleted", f"{len(ids)} ta xabar: {ids}" + (f"; bazada yo'q: {missing}" if missing else ""))
    if missing == len(ids) and flag(owner, "notify_del"):
        await notify_owner(ctx, owner, f"🗑 {name} {missing} ta xabarni o'chirdi, lekin ular bot yoqilgunga qadar "
                                       "yuborilgan edi (matni bazada yo'q).")


async def router(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Biznes xabarlari, guruh xabarlari va botning guruhdagi holati o'zgarishi shu yerga keladi."""
    if update.business_connection:
        return await on_connection(update.business_connection)
    if update.business_message:
        return await on_business_message(update.business_message, ctx)
    if update.edited_business_message:
        return await on_edited(update.edited_business_message, ctx)
    if update.deleted_business_messages:
        return await on_deleted(update.deleted_business_messages, ctx)
    if update.my_chat_member:
        return await on_my_chat_member(update.my_chat_member, ctx)
    if update.message and update.message.chat.type in ("group", "supergroup"):
        return await on_group_message(update.message, ctx)


# ================================================================ MAJBURIY OBUNA
def norm_channel(c):
    c = (c or "").strip()
    c = re.sub(r"^(https?://)?(t\.me|telegram\.me)/", "", c).lstrip("@").strip("/ ")
    if not c:
        return ""
    return c if re.fullmatch(r"-?\d+", c) else "@" + c


def channels():
    extra = [x for x in db.get_global("req_channels", "").split(",") if x]
    out = []
    for c in ENV_CHANNELS + extra:
        c = norm_channel(c)
        if c and c not in out:
            out.append(c)
    return out


async def missing_channels(ctx, uid):
    """Foydalanuvchi obuna bo'lmagan kanallar ro'yxati. Admin uchun doim bo'sh.
    Tekshirib bo'lmasa (bot kanalda admin emas), foydalanuvchini to'smaydi, faqat jurnalga yozadi."""
    if is_admin(uid):
        return []
    missing = []
    for ch in channels():
        try:
            cm = await ctx.bot.get_chat_member(int(ch) if re.fullmatch(r"-?\d+", ch) else ch, uid)
            ok = cm.status in ("member", "administrator", "creator") or (
                cm.status == "restricted" and getattr(cm, "is_member", False))
            if not ok:
                missing.append(ch)
        except TelegramError as e:
            db.log(0, 0, "error", f"obuna tekshiruvi {ch}: {e} (bot kanalda admin bo'lishi kerak)")
    return missing


def gate_text(missing):
    return ("📢 Botdan foydalanish uchun quyidagi kanallarga obuna bo'ling, so'ng «✅ Tekshirish» ni bosing:\n\n"
            + "\n".join(missing))


def gate_kb(missing):
    rows = [[B(f"📢 {c}", url=f"https://t.me/{c[1:]}")] for c in missing if c.startswith("@")]
    rows.append([B("✅ Tekshirish", callback_data="chk")])
    return M(rows)


# ================================================================ PANEL (har bir foydalanuvchi o'z sozlamalari uchun)
WELCOME = ("👋 Men avto-javob botiman. Telegram Business orqali shaxsiy chatlaringizga sizning nomingizdan avtomatik javob beraman, "
           "o'chirilgan xabarlarni sizga yuboraman va guruhlaringizni reklamadan tozalayman.\n\n"
           "Qanday ishlatishni 0 dan o'rganish: /help\n\nSozlamalar paneli:")

HELP_PARTS = [
    ("📖 QO'LLANMA 1/4 — Bot nima qiladi?\n\n"
     "Bot 3 ta ish qiladi:\n\n"
     "1️⃣ Shaxsiy chatlaringizda SIZNING NOMINGIZDAN avtomatik javob beradi: salomlashuv, «salom»ga javob, "
     "kalit so'zlarga javob, spamdan ogohlantirish.\n\n"
     "2️⃣ Sizga yozgan odam xabarini o'chirsa yoki tahrirlasa, buni sizga bildiradi. O'chirilgan rasm, video, audio, "
     "ovozli va dumaloq video xabarlarni ham sizga qayta yuboradi.\n\n"
     "3️⃣ Guruhlaringizda reklama xabarlarini va «kirdi-chiqdi» xabarlarini o'chiradi.\n\n"
     "Bot akkauntingizga Telegram'ning «Chat-bot» (Business) funksiyasi orqali ulanadi. Sizning parol yoki kodingiz kerak emas."),
    ("📖 QO'LLANMA 2/4 — Ulash (bir marta, 2 daqiqa)\n\n"
     "1. Telegram → Sozlamalar → Telegram Business → Chat-botlar. (Bu bo'lim Telegram Premium'da bo'ladi.)\n"
     "2. Qidiruvga shu botning @username'ini yozib, tanlang.\n"
     "3. «Xabarlarga javob berish» ruxsatini yoqing. Bot javob bermasligi kerak bo'lgan chatlarni «Istisno» ro'yxatiga qo'shing.\n"
     "4. Shu botga qaytib /start bosing. Sozlamalar paneli ochiladi.\n\n"
     "Tayyor! Endi sizga kim yozsa, bot ishlaydi.\n\n"
     "Eslatma: agar botga obuna majburiy bo'lsa, avval ko'rsatilgan kanallarga a'zo bo'lasiz."),
    ("📖 QO'LLANMA 3/4 — Shaxsiy chatlarda nima bo'ladi\n\n"
     "• Yangi odam birinchi marta yozsa — salomlashuv xabari yuboriladi.\n"
     "• «salom», «assalomu alaykum», «hi», «hello», «privet», «nima gap» kabi qisqa salom — «Va alaykum assalom» deb javob beriladi.\n"
     "• Sizning kalit so'zlaringiz — siz yozgan javob yuboriladi.\n"
     "• Havola, «@» belgisi yoki «start» so'zi bor xabar — spam ogohlantirishi yuboriladi.\n"
     "• Telefon raqami va tug'ilgan sanangizni kiritsangiz: yaqin odamingiz sanani to'g'ri yozsa, unga raqamingiz beriladi (faqat 1 urinish).\n"
     "• O'chirilgan/tahrirlangan xabarlar haqida sizga bot orqali xabar keladi.\n"
     "• O'zingiz yozgan chatlar «tanish» hisoblanadi, u yerda bot ortiqcha gapirmaydi.\n"
     "• Har bir avto-xabar oxirida bot reklamasi bor (uni o'chirib bo'lmaydi).\n\n"
     "⚙️ Panel tugmalari:\n"
     "📝 Kalit so'zlar — qo'shasiz/o'chirasiz va javob matnini yozasiz.\n"
     "✏️ Matnlar — salomlashuv, telefon, tug'ilgan sana, spam va boshqa barcha avto-xabarlarni o'zgartirasiz. "
     "Matnda {name} yozsangiz, u ismingizga almashadi.\n"
     "👋 Salomga javob — «salom»ga javobni yoqish/o'chirish (so'zlar va matn «Matnlar»da).\n"
     "🗑/✏️ bildirishlar — o'chirilgan va tahrirlangan xabar haqidagi xabarlarni yoqish/o'chirish.\n"
     "🗑 Oxirgi o'chirilganlar, 📜 Jurnal — nima bo'lganini ko'rasiz."),
    ("📖 QO'LLANMA 4/4 — Guruhlar va ma'lumotlar\n\n"
     "👥 Guruhni tozalash:\n"
     "1. Botni guruhingizga qo'shing.\n"
     "2. Botni ADMIN qiling va «Xabarlarni o'chirish» huquqini bering.\n"
     "3. Bot o'zi ishga tushadi: reklama (havola, «@», «start», www, https:) xabarlarini va «kimdir qo'shildi / chiqib ketdi» xabarlarini o'chiradi. "
     "Guruh adminlarining xabarlariga tegmaydi.\n"
     "4. Panelda «👥 Guruhlarim» orqali har bir guruh uchun tozalashni yoqish/o'chirish mumkin.\n"
     "5. Bot o'chirgan reklamalar saqlanadi va sizga yuboriladi («🧹 Guruhdagi o'chirilganlar»).\n"
     "⚠️ Telegram odamlar o'chirgan xabarlarni botlarga bildirmaydi, shuning uchun guruhda faqat BOT o'chirganlarini saqlash mumkin.\n"
     "Eslatma: «@» bor oddiy xabarlar ham o'chadi. Kerak bo'lmasa, guruh sozlamasida tozalashni o'chiring.\n\n"
     "🔒 Maxfiylik: bot xabarlarni faqat o'chirilganini bildirish uchun 7 kun saqlaydi, keyin o'chiradi.\n\n"
     "Buyruqlar: /start — panel, /help — shu qo'llanma, /id — Telegram ID raqamingiz.\n\n"
     "Bot javob bermasa: Business sozlamalarida bot ulanganini va «Xabarlarga javob berish» yoqilganini tekshiring."),
]


def panel_kb(uid):
    on = lambda k: "✅" if flag(uid, k) else "🔕"
    rows = [[("📝 Kalit so'zlar", "kw"), ("✏️ Matnlar", "txt")],
            [("👥 Guruhlarim", "grp")],
            [(f"👋 Salomga «Va alaykum assalom»: {on('greet_auto')}", "tg:greet_auto")],
            [(f"🗑 O'chirilgan xabar bildirishi: {on('notify_del')}", "tg:notify_del")],
            [(f"✏️ Tahrirlangan xabar bildirishi: {on('notify_edit')}", "tg:notify_edit")],
            [("🗑 Oxirgi o'chirilganlar", "dels"), ("🧹 Guruhdagi o'chirilganlar", "gdel")],
            [("📜 Harakatlar jurnali", "log")],
            [("ℹ️ Yordam / qo'llanma", "help")]]
    if is_admin(uid):
        rows.append([("📊 Statistika", "stats"), ("📢 Majburiy obuna", "chn")])
    return kb(rows)


async def edit(q, text, mk=None):
    try:
        await q.edit_message_text(text[:3900], reply_markup=mk)
    except TelegramError:
        pass


async def cmd_id(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Sizning Telegram ID raqamingiz: {update.effective_user.id}")


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        return
    u = update.effective_user
    ensure_owner(u)
    ctx.user_data["mode"] = None
    missing = await missing_channels(ctx, u.id)
    if missing:
        return await update.message.reply_text(gate_text(missing), reply_markup=gate_kb(missing))
    await update.message.reply_text(WELCOME + "\n\n🛠 Panel:", reply_markup=panel_kb(u.id))


async def kw_view(q, uid):
    kws = db.all_("SELECT word FROM keywords WHERE owner_id=? ORDER BY id", (uid,))
    words = ", ".join(k["word"] for k in kws) or "yo'q"
    await edit(q, f"📝 Javob matni\n\n{T(uid, 'kw_reply') or '(hali yozilmagan)'}\n\n🔑 Kalit so'zlar ({len(kws)}): {words}\n\n"
                  "Kalit so'zlarni kiriting — har birini alohida xabar qilib yuboring (bir xabarda vergul bilan ham bo'ladi). "
                  "Kirill va lotin, katta-kichik harf, shrift va qo'shimchalar avtomatik hisobga olinadi.\n\n"
                  "Tugagach «✔ Tugatdim» ni bosing.",
               kb([[("✔ Tugatdim", "kwdone")], [("✏️ Javob matnini o'zgartirish", "txe:kw_reply")],
                   [("🗑 Kalit so'zni o'chirish", "kwdel")]]))


async def kw_delete_view(q, uid):
    rows = db.all_("SELECT id, word FROM keywords WHERE owner_id=? ORDER BY id", (uid,))
    btn = [[(f"🗑 {r['word']}", f"kwx:{r['id']}")] for r in rows[:40]] + [[("🔙 Orqaga", "kw")]]
    await edit(q, "O'chirish uchun kalit so'zni tanlang:" if rows else "Kalit so'z yo'q.", kb(btn))


async def channels_view(q):
    db_ch = [norm_channel(x) for x in db.get_global("req_channels", "").split(",") if x]
    lines = [f"• {c}" + (" (muhit o'zgaruvchisidan)" if c in [norm_channel(e) for e in ENV_CHANNELS] else "")
             for c in channels()] or ["Hozircha majburiy kanal yo'q."]
    btn = [[(f"🗑 {c}", f"chx:{c}")] for c in db_ch if c] + [[("➕ Kanal qo'shish", "chadd")], [("🔙 Orqaga", "home")]]
    await edit(q, "📢 Majburiy obuna kanallari:\n\n" + "\n".join(lines) +
               "\n\nBot har bir kanalda ADMIN bo'lishi kerak, aks holda obuna tekshirilmaydi.\n"
               "Eslatma: tekin hostingda bu ro'yxat qayta ishga tushganda o'chadi. Doimiy qilish uchun Render'da "
               "REQUIRED_CHANNELS o'zgaruvchisiga yozing.", kb(btn))


async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    d = q.data
    ensure_owner(q.from_user)
    missing = await missing_channels(ctx, uid)
    if missing:
        await q.answer("Avval kanalga obuna bo'ling", show_alert=(d != "chk"))
        return await edit(q, gate_text(missing), gate_kb(missing))
    await q.answer()
    if d == "chk" or d == "home":
        ctx.user_data["mode"] = None
        await edit(q, "🛠 Panel", panel_kb(uid))
    elif d == "help":
        for part in HELP_PARTS:
            await ctx.bot.send_message(uid, part)
        await ctx.bot.send_message(uid, "🛠 Panel", reply_markup=panel_kb(uid))
    elif d == "grp":
        await groups_view(q, uid)
    elif d.startswith("g:"):
        await group_view(q, uid, int(d[2:]))
    elif d.startswith("gt:"):
        _, cid, key = d.split(":")
        if key in ("clean_ads", "clean_service", "save_deleted"):
            db.run(f"UPDATE groups SET {key}=1-{key} WHERE chat_id=? AND owner_id=?", (int(cid), uid))
        await group_view(q, uid, int(cid))
    elif d.startswith("gd:"):
        await group_deleted_view(q, uid, int(d[3:]))
    elif d == "gdel":
        await group_deleted_view(q, uid)
    # ---- faqat bosh admin uchun
    elif d == "stats" and is_admin(uid):
        total = db.one("SELECT COUNT(*) c FROM owners")["c"]
        conn = db.one("SELECT COUNT(DISTINCT user_id) c FROM connections WHERE enabled=1")["c"]
        day = db.one("SELECT COUNT(*) c FROM log WHERE action IN ('greeting','keyword_reply','date_ok','date_fail','spam_warning') "
                     "AND ts > datetime('now','-1 day')")["c"]
        await edit(q, f"📊 Statistika\n\nFoydalanuvchilar: {total}\nUlangan (Business): {conn}\n"
                      f"Oxirgi 24 soatda yuborilgan avtojavoblar: {day}",
                   kb([[("🔄 Yangilash", "stats")], [("🔙 Orqaga", "home")]]))
    elif d == "chn" and is_admin(uid):
        ctx.user_data["mode"] = None
        await channels_view(q)
    elif d == "chadd" and is_admin(uid):
        ctx.user_data["mode"] = "chadd"
        await edit(q, "Kanal manzilini yuboring, masalan: @kanal_nomi\n(bot shu kanalda admin bo'lishi kerak)",
                   kb([[("❌ Bekor", "chn")]]))
    elif d.startswith("chx:") and is_admin(uid):
        gone = d[4:]
        left = [x for x in db.get_global("req_channels", "").split(",") if x and norm_channel(x) != gone]
        db.set_global("req_channels", ",".join(left))
        await channels_view(q)


async def on_user_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    uid = u.id
    ensure_owner(u)
    missing = await missing_channels(ctx, uid)
    if missing:
        return await update.message.reply_text(gate_text(missing), reply_markup=gate_kb(missing))
    mode = ctx.user_data.get("mode")
    t = update.message.text.strip()
    if mode == "kw":
        added, dup, short = [], [], []
        for w in re.split(r"[\n,;]+", t):
            w = w.strip()
            if not w:
                continue
            res = db.add_keyword(uid, w, rules.norm(w))
            if res:
                added.append(w)
                if len(rules.norm(w)) < 3:
                    short.append(w)
            elif res is False:
                dup.append(w)
        n = db.one("SELECT COUNT(*) c FROM keywords WHERE owner_id=?", (uid,))["c"]
        msg = (f"✅ Qo'shildi: {', '.join(added)} (jami {n})" if added else "Yangi so'z qo'shilmadi.")
        if dup:
            msg += f"\nAllaqachon bor: {', '.join(dup)}"
        if short:
            msg += f"\n⚠️ Qisqa so'z ({', '.join(short)}) ko'p xabarga mos tushishi mumkin."
        if not T(uid, "kw_reply"):
            msg += "\n\n❗ Javob matni hali yozilmagan: «✏️ Javob matnini o'zgartirish» orqali kiriting."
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
        db.set_owner_setting(uid, key, value)
        db.log(uid, 0, "setting", f"{key} o'zgartirildi")
        await update.message.reply_text(f"✅ Saqlandi: {rules.TEXT_LABELS[key]}", reply_markup=panel_kb(uid))
    elif mode == "chadd" and is_admin(uid):
        ch = norm_channel(t)
        if not ch:
            return await update.message.reply_text("Kanal manzili noto'g'ri. Masalan: @kanal_nomi")
        cur = [x for x in db.get_global("req_channels", "").split(",") if x]
        if ch not in [norm_channel(x) for x in cur]:
            cur.append(ch)
            db.set_global("req_channels", ",".join(cur))
        ctx.user_data["mode"] = None
        await update.message.reply_text(f"✅ Qo'shildi: {ch}\n\nBot shu kanalda admin ekanini tekshiring.",
                                        reply_markup=panel_kb(uid))
    else:
        await update.message.reply_text("Panelni ochish: /start")


# ================================================================ GURUHLAR: reklama va kirdi-chiqdi xabarlarini tozalash
_admins = {}      # chat_id -> (vaqt, {admin id lar})
_recheck = {}     # chat_id -> oxirgi tekshiruv vaqti
_gnotify = {}     # chat_id -> yuborilgan bildirishlar vaqtlari (soatiga 20 tagacha)


async def ensure_group(ctx, chat, adder=None):
    """Guruh haqidagi yozuvni qaytaradi; yo'q bo'lsa, botning huquqlarini tekshirib yaratadi."""
    g = db.one("SELECT * FROM groups WHERE chat_id=?", (chat.id,))
    if g and (g["is_admin"] or time.time() - _recheck.get(chat.id, 0) < 600):
        return g
    _recheck[chat.id] = time.time()
    owner = g["owner_id"] if g else (adder.id if adder else 0)
    is_adm = False
    try:
        me = await ctx.bot.get_chat_member(chat.id, ctx.bot.id)
        is_adm = me.status == "administrator" and bool(getattr(me, "can_delete_messages", False))
        if not owner:
            for a in await ctx.bot.get_chat_administrators(chat.id):
                if a.status == "creator":
                    owner = a.user.id
                    break
    except TelegramError as e:
        db.log(owner or 0, chat.id, "error", f"guruh huquqlari: {e}")
    if g:
        db.run("UPDATE groups SET is_admin=?, title=?, active=1 WHERE chat_id=?", (int(is_adm), chat.title, chat.id))
    else:
        db.run("INSERT INTO groups(chat_id, title, owner_id, is_admin) VALUES(?,?,?,?)",
               (chat.id, chat.title, owner, int(is_adm)))
    return db.one("SELECT * FROM groups WHERE chat_id=?", (chat.id,))


async def is_group_admin(ctx, chat_id, uid):
    t, ids = _admins.get(chat_id, (0, set()))
    if time.time() - t > 300:
        try:
            ids = {a.user.id for a in await ctx.bot.get_chat_administrators(chat_id)}
            _admins[chat_id] = (time.time(), ids)
        except TelegramError:
            pass
    return uid in ids


async def on_my_chat_member(u, ctx):
    """Bot guruhga qo'shilganda / admin qilinganda / chiqarilganda."""
    chat = u.chat
    if chat.type not in ("group", "supergroup"):
        return
    new, old = u.new_chat_member.status, u.old_chat_member.status
    row = db.one("SELECT * FROM groups WHERE chat_id=?", (chat.id,))
    if new in ("left", "kicked"):
        db.run("UPDATE groups SET active=0, is_admin=0 WHERE chat_id=?", (chat.id,))
        return
    is_adm = new == "administrator" and bool(getattr(u.new_chat_member, "can_delete_messages", False))
    who = u.from_user
    ensure_owner(who)
    if not row:
        db.run("INSERT INTO groups(chat_id, title, owner_id, is_admin) VALUES(?,?,?,?)",
               (chat.id, chat.title, who.id, int(is_adm)))
        owner = who.id
    else:
        owner = who.id if old in ("left", "kicked") else row["owner_id"]
        db.run("UPDATE groups SET title=?, active=1, is_admin=?, owner_id=? WHERE chat_id=?",
               (chat.title, int(is_adm), owner, chat.id))
    db.log(owner, chat.id, "group", f"{chat.title}: {old} -> {new}; o'chirish huquqi: {is_adm}")
    if is_adm:
        text = (f"✅ Bot «{chat.title}» guruhida ishga tushdi. Endi reklama xabarlari va kirdi-chiqdi xabarlari o'chiriladi.\n"
                "Sozlash: /start → 👥 Guruhlarim")
    else:
        text = (f"ℹ️ Bot «{chat.title}» guruhiga qo'shildi, lekin tozalash uchun uni ADMIN qilib, "
                "«Xabarlarni o'chirish» huquqini berish kerak.")
    try:
        await ctx.bot.send_message(owner, text)
    except TelegramError:
        pass  # egasi botga hali /start bosmagan bo'lishi mumkin


async def on_group_message(m, ctx):
    if m.chat.type not in ("group", "supergroup"):
        return
    g = await ensure_group(ctx, m.chat)
    if not g or not g["is_admin"] or not g["active"]:
        return
    owner = g["owner_id"]
    # 1) kirdi-chiqdi xabarlari
    if m.new_chat_members or m.left_chat_member:
        if g["clean_service"]:
            await delete_group_msg(ctx, m, g, "kirdi-chiqdi", save=False)
        return
    # 2) reklama
    if not g["clean_ads"]:
        return
    text = m.text or m.caption or ""
    ents = list(m.entities or ()) + list(m.caption_entities or ())
    if not rules.is_ad(text, ents):
        return
    if getattr(m, "is_automatic_forward", False):
        return
    if m.sender_chat and m.sender_chat.id == m.chat.id:  # anonim admin
        return
    u = m.from_user
    if not u or u.is_bot or await is_group_admin(ctx, m.chat.id, u.id):
        return
    await delete_group_msg(ctx, m, g, "reklama", save=bool(g["save_deleted"]))


async def delete_group_msg(ctx, m, g, reason, save):
    owner = g["owner_id"]
    try:
        await ctx.bot.delete_message(m.chat.id, m.message_id)
    except TelegramError as e:
        db.log(owner, m.chat.id, "error", f"guruhda o'chirib bo'lmadi: {e}")
        if "rights" in str(e).lower() or "administrator" in str(e).lower():
            db.run("UPDATE groups SET is_admin=0 WHERE chat_id=?", (m.chat.id,))
        return
    db.log(owner, m.chat.id, "group_deleted", reason)
    if not save:
        return
    u = m.from_user
    name = (u.full_name if u else None) or "noma'lum"
    text = m.text or m.caption or ""
    kind, fid = kind_of(m), file_id_of(m)
    db.run("INSERT INTO group_deleted(chat_id, owner_id, from_id, from_name, kind, text, reason, file_id) "
           "VALUES(?,?,?,?,?,?,?,?)", (m.chat.id, owner, u.id if u else 0, name, kind, text, reason, fid))
    now = time.time()
    recent = [t for t in _gnotify.get(m.chat.id, []) if now - t < 3600]
    if len(recent) >= 20:  # guruhga reklama hujumi bo'lsa, egasiga ko'p xabar bormasligi uchun
        _gnotify[m.chat.id] = recent
        return
    recent.append(now)
    _gnotify[m.chat.id] = recent
    await notify_owner(ctx, owner, f"🧹 «{m.chat.title}» guruhida {name} xabari o'chirildi ({reason}):\n\n"
                                   f"{text or '<' + kind + '>'}")
    if kind != "text" and fid:
        await resend_saved(ctx, owner, kind, fid)


async def groups_view(q, uid):
    rows = db.all_("SELECT chat_id, title, is_admin FROM groups WHERE owner_id=? AND active=1 ORDER BY added", (uid,))
    btn = [[(("✅ " if r["is_admin"] else "⚠️ ") + (r["title"] or str(r["chat_id"]))[:35], f"g:{r['chat_id']}")]
           for r in rows[:30]] + [[("🧹 Guruhdagi o'chirilganlar", "gdel")], [("🔙 Orqaga", "home")]]
    await edit(q, "👥 Guruhlaringiz:\n\n" + ("✅ — bot admin, tozalaydi\n⚠️ — bot admin emas (admin qiling va «Xabarlarni o'chirish» huquqini bering)"
               if rows else "Hozircha guruh yo'q. Botni guruhga qo'shib, admin qiling."), kb(btn))


async def group_view(q, uid, chat_id):
    g = db.one("SELECT * FROM groups WHERE chat_id=? AND owner_id=?", (chat_id, uid))
    if not g:
        return await edit(q, "Guruh topilmadi.", kb([[("🔙 Orqaga", "grp")]]))
    on = lambda k: "✅" if g[k] else "🔕"
    status = "✅ Bot admin, xabarlarni o'chira oladi" if g["is_admin"] else "⚠️ Bot admin emas yoki «Xabarlarni o'chirish» huquqi yo'q"
    await edit(q, f"👥 {g['title']}\n\n{status}",
               kb([[(f"🧹 Reklamani o'chirish: {on('clean_ads')}", f"gt:{chat_id}:clean_ads")],
                   [(f"🚪 Kirdi-chiqdi xabarlari: {on('clean_service')}", f"gt:{chat_id}:clean_service")],
                   [(f"💾 O'chirilganlarni saqlab, menga yuborish: {on('save_deleted')}", f"gt:{chat_id}:save_deleted")],
                   [("🗑 Shu guruhda o'chirilganlar", f"gd:{chat_id}")], [("🔙 Orqaga", "grp")]]))


async def group_deleted_view(q, uid, chat_id=None):
    if chat_id is None:
        rows = db.all_("SELECT datetime(ts,'+5 hours') t, from_name, kind, text, reason FROM group_deleted "
                       "WHERE owner_id=? ORDER BY id DESC LIMIT 10", (uid,))
        back = "grp"
    else:
        rows = db.all_("SELECT datetime(ts,'+5 hours') t, from_name, kind, text, reason FROM group_deleted "
                       "WHERE owner_id=? AND chat_id=? ORDER BY id DESC LIMIT 10", (uid, chat_id))
        back = f"g:{chat_id}"
    lines = [f"{r['t'][5:16]} · {r['from_name']} ({r['reason']}): {(r['text'] or '<' + r['kind'] + '>')[:80]}" for r in rows]
    await edit(q, "🧹 Bot o'chirgan oxirgi xabarlar:\n\n" + ("\n".join(lines) or "Hali yo'q."), kb([[("🔙 Orqaga", back)]]))


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        return
    for part in HELP_PARTS:
        await update.message.reply_text(part)
    await update.message.reply_text("Sozlamalar paneli: /start")


async def on_error(update, ctx):
    print("XATO:", ctx.error)
    try:
        db.log(0, 0, "error", str(ctx.error)[:200])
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
    db.cleanup(7)
    if not ADMIN_ID:
        print("DIQQAT: ADMIN_ID yo'q. Botga /id yozing, raqamingizni ADMIN_ID ga qo'ying va qayta ishga tushiring.")
    print(f"Majburiy obuna kanallari: {channels() or 'yo`q'}")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
                                   on_user_text))
    app.add_handler(TypeHandler(Update, router), group=1)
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
