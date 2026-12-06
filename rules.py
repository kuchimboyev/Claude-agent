"""Toza mantiq (Telegramsiz): matnni normallashtirish, kalit so'z, havola, sana va qaror qabul qilish."""
import re
import unicodedata

# ---- standart matnlar (admin paneldagi «Matnlar» orqali o'zgartiriladi)
DEFAULTS = {
    "greeting": ("Assalomu alaykum 👋\nMen Kuchimboyevning shaxsiy AI yordamchisiman.\n"
                 "Men Kuchimboyevga sizdan xabar kelganini yetkazdim. Tez orada javob olasiz."),
    "offer": ("Agar yanada tezroq bog'lanishni xohlasangiz, uning shaxsiy telefon raqamini berishim mumkin.\n\n"
              "Buning uchun sizni uning yaqin insoni ekanligingizni tekshirishim lozim. "
              "Iltimos, menga bir urinishda uning tug'ilgan sanasini yuboring: DD.MM.YYYY shaklida "
              "(masalan: 31.12.1999).\n⚠️ Faqat 1 ta urinish beriladi."),
    "ok_text": "✅ To'g'ri! Kuchimboyevning shaxsiy raqami: {phone}",
    "fail_text": ("❌ Afsuski, javob noto'g'ri. Xavfsizlik uchun raqam berilmaydi.\n"
                  "Kuchimboyev xabaringizni ko'rgach, o'zi javob beradi."),
    "remind_text": "Iltimos, faqat tug'ilgan sanani DD.MM.YYYY shaklida yuboring (masalan: 31.12.1999). Bu yagona urinish.",
    "spam": ("⚠️ Diqqat! Siz yuborgan xabarda havola bor, bu spam deb hisoblanadi.\n"
             "Kuchimboyev bunday ishlarga aralashmaydi."),
    "kw_reply": "@Shedevr_javobbot ushbu bot orqali kitoblarning javoblarini javobini olishingiz mumkin.",
    "phone": "",
    "birthdate": "28.07.2008",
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
def decide(text, link, c, kws, birthdate):
    """
    c: {"greeted", "state" (none|awaiting|verified|failed), "reminded", "known"}.
    known — egasi shu chatda o'zi yozgan (do'st/tanish): spam ogohlantirishi va birinchi xabar yuborilmaydi.
    Qaytaradi: spam | date_ok | date_fail | keyword | first_contact | remind | ignore
    """
    known = bool(c.get("known"))
    if link and not known:
        return "spam"
    if c.get("state") == "awaiting" and not known:
        d = find_date(text)
        if d:
            return "date_ok" if d == find_date(birthdate) else "date_fail"
    if match_keyword(text, kws):
        return "keyword"
    if not c.get("greeted") and not known:
        return "first_contact"
    if c.get("state") == "awaiting" and not c.get("reminded") and not known:
        return "remind"
    return "ignore"
