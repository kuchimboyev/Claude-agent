"""Toza mantiq (Telegramsiz): normallashtirish, kalit so'z, spam, havola, sana va qaror qabul qilish."""
import re
import unicodedata

# ---- standart matnlar. {name} = akkaunt egasining ismi, {phone} = uning raqami.
DEFAULTS = {
    "greeting": ("Assalomu alaykum 👋\nMen {name}ning shaxsiy AI yordamchisiman.\n"
                 "{name}ga sizdan xabar kelganini yetkazdim. Tez orada javob olasiz."),
    "offer": ("Agar yanada tezroq bog'lanishni xohlasangiz, uning shaxsiy telefon raqamini berishim mumkin.\n\n"
              "Buning uchun sizni uning yaqin insoni ekanligingizni tekshirishim lozim. "
              "Iltimos, menga bir urinishda uning tug'ilgan sanasini yuboring: DD.MM.YYYY shaklida "
              "(masalan: 31.12.1999).\n⚠️ Faqat 1 ta urinish beriladi."),
    "ok_text": "✅ To'g'ri! {name}ning shaxsiy raqami: {phone}",
    "fail_text": ("❌ Afsuski, javob noto'g'ri. Xavfsizlik uchun raqam berilmaydi.\n"
                  "{name} xabaringizni ko'rgach, o'zi javob beradi."),
    "remind_text": "Iltimos, faqat tug'ilgan sanani DD.MM.YYYY shaklida yuboring (masalan: 31.12.1999). Bu yagona urinish.",
    "spam": ("⚠️ Diqqat! Siz yuborgan xabar spam deb hisoblandi.\n"
             "{name} bunday ishlarga aralashmaydi."),
    "phone": "",
    "birthdate": "",
    "ad": "🤖 Bu avto-xabar. Siz ham o'zingiz uchun shunday avto-xabarlarni {bot} orqali sozlab olishingiz mumkin.",
}

TEXT_LABELS = {
    "greeting": "👋 Birinchi xabar (tanishuv)",
    "offer": "🎂 «Raqam/telefon» so'ralganda: tug'ilgan sana so'rovi",
    "ok_text": "✅ To'g'ri javob xabari ({phone} = raqam)",
    "fail_text": "❌ Noto'g'ri javob xabari",
    "remind_text": "↩️ Eslatma (sana o'rniga boshqa narsa yozilsa)",
    "spam": "🔗 Spam ogohlantirishi",
    "phone": "📞 Telefon raqamingiz (bo'sh qoldirish: -)",
    "birthdate": "🎂 To'g'ri tug'ilgan sana DD.MM.YYYY (bo'sh qoldirish: -)",
    "ad": "📣 Bot haqida reklama (har kontaktga 1 marta; o'chirish: -)",
}

# ---- normallashtirish: kirill/lotin, katta-kichik harf, shrift va qo'shimchalarga bardoshli
_APOS = set("'ʻʼ’‘`´ʹʾʿ")
_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "",
    "э": "e", "ю": "yu", "я": "ya",
    # o'zbek kirillchasi va o'xshash harflar (apostrof olib tashlangani uchun o' -> o, g' -> g)
    "ў": "o", "ғ": "g", "қ": "q", "ҳ": "h", "ј": "j", "і": "i", "ї": "i", "є": "e", "ү": "u", "ө": "o",
}


def norm(text):
    """Matnni yagona lotin shakliga keltiradi: 'Жавоб', 'JAVOB', '𝓙𝓪𝓿𝓸𝓫', 'javoblari' -> 'javob...'."""
    t = unicodedata.normalize("NFKC", text or "").casefold()
    out = []
    for ch in t:
        if ch in _APOS or unicodedata.category(ch) in ("Mn", "Cf"):
            continue
        out.append(_CYR.get(ch, ch))
    return " ".join("".join(out).split())


def kw_match(n, k):
    """n — normallashtirilgan matn, k — normallashtirilgan kalit so'z.
    4+ belgili so'z: matnning istalgan joyida (qo'shimchalar bilan ham). 1-3 belgili ('hi'): faqat alohida so'z."""
    if not k:
        return False
    if len(k) <= 3:
        return k in re.split(r"[^\w@]+", n)
    return k in n


def match_rule(text, rule_list):
    """rule_list: [{'id','reply','greet','kws':[norm,...]}]. Birinchi mos qoidani ('hit' bilan) qaytaradi."""
    n = norm(text)
    for r in rule_list:
        for k in r["kws"]:
            if kw_match(n, k):
                return {**r, "hit": k}
    return None


# ---- havola
_URL = re.compile(
    r"(https?://|ftp://|tg://|www\.|t\.me/|telegram\.(me|dog)/)\S*"
    r"|\b[a-z0-9][a-z0-9\-]+\.(com|net|org|ru|uz|info|xyz|top|site|online|club|app|shop|store|click|live|link|vip|win|tk|bot)\b(/\S*)?",
    re.I)


def has_link(text, entities=()):
    if any(getattr(e, "type", "") in ("url", "text_link") for e in entities or ()):
        return True
    return bool(_URL.search(unicodedata.normalize("NFKC", text or "")))


# ---- spam
_START = re.compile(r"(?<![a-z0-9_])start(?![a-z0-9_])", re.I)


def spam_hit(text, link, cfg):
    """cfg: {'link','at','start' (bool), 'words': [norm]}. Sababni qaytaradi yoki None."""
    t = unicodedata.normalize("NFKC", text or "")
    if cfg.get("link") and link:
        return "havola"
    if cfg.get("at") and "@" in t:
        return "@"
    if cfg.get("start") and _START.search(t):
        return "start"
    n = norm(t)
    for w in cfg.get("words", ()):
        if kw_match(n, w):
            return w
    return None


def group_ad(text, entities=(), botname=""):
    """Guruhda reklama: start, @, www, https: va boshqa havolalar. Botga yo'naltirilgan /buyruqlar reklama emas."""
    t = unicodedata.normalize("NFKC", text or "").strip()
    if t.startswith("/") and ("@" not in t or f"@{botname}".lower() in t.lower()):
        return False
    return bool(spam_hit(t, has_link(t, entities), {"link": True, "at": True, "start": True}))


# ---- tug'ilgan sana
_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*[./\-\s]\s*(\d{1,2})\s*[./\-\s]\s*(\d{4})(?!\d)")


def find_date(text):
    """Matndan sanani topib 'DD.MM.YYYY' ko'rinishida qaytaradi (topilmasa None)."""
    m = _DATE.search(unicodedata.normalize("NFKC", text or ""))
    if not m:
        return None
    return f"{int(m.group(1)):02d}.{int(m.group(2)):02d}.{m.group(3)}"


# ---- qaror
def decide(text, link, c, cfg):
    """
    c: kontakt {'greeted','state' (none|awaiting|verified|failed),'reminded','known'}.
    cfg: {'rules','spam','verify','birth','greet_on'}.
    known — egasi shu chatda o'zi yozgan (do'st/tanish): spam ogohlantirishi va tanishuv yuborilmaydi.
    Qaytaradi (amal, qoida): spam | date_ok | date_fail | rule | first_contact | remind | ignore
    """
    known = bool(c.get("known"))
    if not known and spam_hit(text, link, cfg["spam"]):
        return "spam", None
    if c.get("state") == "awaiting" and not known:
        d = find_date(text)
        if d:
            return ("date_ok" if d == find_date(cfg["birth"]) else "date_fail"), None
    r = match_rule(text, cfg["rules"])
    if r and r.get("kind") == "phone":  # «raqam/telefon» so'raldi: avval tug'ilgan sana tekshiruvi
        if cfg.get("verify") and not known:
            st = c.get("state")
            if st == "awaiting":
                return ("remind", None) if not c.get("reminded") else ("ignore", None)
            return {"verified": "give_phone", "failed": "deny"}.get(st, "ask_date"), None
        r = None
    if r:
        return "rule", r
    if cfg.get("greet_on") and not c.get("greeted") and not known:
        return "first_contact", None
    if c.get("state") == "awaiting" and not c.get("reminded") and not known:
        return "remind", None
    return "ignore", None
