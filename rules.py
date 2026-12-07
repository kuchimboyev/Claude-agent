"""Toza mantiq (Telegramsiz): matnni normallashtirish, kalit so'z, havola, sana va qaror qabul qilish."""
import re
import unicodedata

# ---- reklama: har bir avto-xabar oxiriga qo'shiladi (majburiy, foydalanuvchi o'chira olmaydi)
AD_TEXT = ("\n\n🤖 Bu avto-xabar. Siz ham o'zingiz uchun shunday avto-xabarlarni "
           "@ZEN_kuchbot orqali sozlab olishingiz mumkin.")

# ---- standart matnlar (har bir foydalanuvchi «Matnlar» orqali o'zinikini o'zgartiradi)
# {name} — biznes egasining ismi, {phone} — uning raqami (avtomatik almashtiriladi)
DEFAULTS = {
    "greeting": ("Assalomu alaykum 👋\nMen {name}ning shaxsiy AI yordamchisiman.\n"
                 "Men {name}ga sizdan xabar kelganini yetkazdim. Tez orada javob olasiz."),
    "offer": ("Agar yanada tezroq bog'lanishni xohlasangiz, uning shaxsiy telefon raqamini berishim mumkin.\n\n"
              "Buning uchun sizni uning yaqin insoni ekanligingizni tekshirishim lozim. "
              "Iltimos, menga bir urinishda uning tug'ilgan sanasini yuboring: DD.MM.YYYY shaklida "
              "(masalan: 31.12.1999).\n⚠️ Faqat 1 ta urinish beriladi."),
    "ok_text": "✅ To'g'ri! {name}ning shaxsiy raqami: {phone}",
    "fail_text": ("❌ Afsuski, javob noto'g'ri. Xavfsizlik uchun raqam berilmaydi.\n"
                  "{name} xabaringizni ko'rgach, o'zi javob beradi."),
    "remind_text": "Iltimos, faqat tug'ilgan sanani DD.MM.YYYY shaklida yuboring (masalan: 31.12.1999). Bu yagona urinish.",
    "spam": ("⚠️ Diqqat! Siz yuborgan xabarda havola, «@» belgisi yoki reklama so'zi bor, bu spam deb hisoblanadi.\n"
             "{name} bunday ishlarga aralashmaydi."),
    "kw_reply": "",
    "phone": "",
    "birthdate": "",
    "greet_words": "salom, assalomu alaykum, assalom, hi, hello, hey, privet, zdravstvuyte, nima gap",
    "greet_reply": "Va alaykum assalom",
}

TEXT_LABELS = {
    "greeting": "👋 Birinchi xabar",
    "offer": "🎂 Ikkinchi xabar (tug'ilgan sana so'rovi)",
    "ok_text": "✅ To'g'ri javob xabari ({phone} = raqam)",
    "fail_text": "❌ Noto'g'ri javob xabari",
    "remind_text": "↩️ Eslatma (sana o'rniga boshqa narsa yozilsa)",
    "spam": "🔗 Spam ogohlantirishi",
    "kw_reply": "📝 Javob matni (kalit so'zlar uchun)",
    "phone": "📞 Telefon raqami",
    "birthdate": "🎂 To'g'ri tug'ilgan sana (DD.MM.YYYY)",
    "greet_words": "👋 Salom so'zlari (vergul bilan)",
    "greet_reply": "🤝 Salomga javob matni",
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


def match_keyword(text, kws):
    """kws — normallashtirilgan kalit so'zlar. Matn ichida (so'zning istalgan qismida) topilsa, shuni qaytaradi."""
    n = norm(text)
    for k in kws:
        if k and k in n:
            return k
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


# ---- reklama/spam: havola + "@" + "start" so'zi + www + http(s):
_AD_EXTRA = re.compile(r"@|(?<![a-z0-9])start(?![a-z0-9])|(?<![a-z0-9])www|https?:", re.I)


def is_ad(text, entities=()):
    t = unicodedata.normalize("NFKC", text or "")
    return has_link(t, entities) or bool(_AD_EXTRA.search(t))


# ---- salomlashuv so'zlari (butun so'z sifatida; faqat qisqa xabarlarda)
def _words(text):
    return re.findall(r"[a-z0-9]+", norm(text))


def match_greet(text, csv, max_words=3):
    ws = _words(text)
    if not ws or len(ws) > max_words:
        return None
    hay = " " + " ".join(ws) + " "
    for w in (csv or "").split(","):
        key = " ".join(_words(w))
        if key and f" {key} " in hay:
            return key
    return None


# ---- tug'ilgan sana
_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*[./\-\s]\s*(\d{1,2})\s*[./\-\s]\s*(\d{4})(?!\d)")


def find_date(text):
    """Matndan sanani topib 'DD.MM.YYYY' ko'rinishida qaytaradi (topilmasa None)."""
    m = _DATE.search(unicodedata.normalize("NFKC", text or ""))
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    return f"{d:02d}.{mo:02d}.{y}"


# ---- qaror
def decide(text, link, c, kws, birthdate, greet=False):
    """
    c: {"greeted", "state" (none|awaiting|verified|failed), "reminded", "known"}.
    known — egasi shu chatda o'zi yozgan (do'st/tanish): spam ogohlantirishi va birinchi xabar yuborilmaydi.
    Qaytaradi: spam | date_ok | date_fail | keyword | greet | first_contact | remind | ignore
    """
    known = bool(c.get("known"))
    if link and not known:
        return "spam"
    if c.get("state") == "awaiting" and not known and birthdate:
        d = find_date(text)
        if d:
            return "date_ok" if d == find_date(birthdate) else "date_fail"
    if match_keyword(text, kws):
        return "keyword"
    if greet and (c.get("greeted") or known):
        return "greet"
    if not c.get("greeted") and not known:
        return "first_contact"
    if c.get("state") == "awaiting" and not c.get("reminded") and not known:
        return "remind"
    return "ignore"
