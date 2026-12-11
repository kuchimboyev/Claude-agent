"""Zaxira: baza kichik nusxasi adminning Telegram chatiga yuboriladi va qadab qo'yiladi.
Render diski o'chib ketsa (bepul tarif), bot ishga tushganda oxirgi zaxirani o'zi tiklaydi."""
import asyncio
import os
import sqlite3
import tempfile
import time

import db

CAPTION = "BIZNES_BACKUP"
_state = {"hash": None, "prev": None, "no_delete": False}


async def restore_if_empty(bot, admin_id):
    """Baza bo'sh bo'lsa (yangi/tozalangan server), oxirgi zaxirani tiklaydi. Zaxira xabari ID sini qaytaradi."""
    if not admin_id or db.has_users():
        return None
    try:
        chat = await bot.get_chat(admin_id)
        pm = getattr(chat, "pinned_message", None)
        doc = getattr(pm, "document", None) if pm else None
        if not doc or not (getattr(pm, "caption", "") or "").startswith(CAPTION):
            print("Zaxira topilmadi (yangi o'rnatish).")
            return None
        f = await bot.get_file(doc.file_id)
        tmp = os.path.join(tempfile.mkdtemp(), "restore.db")
        await f.download_to_drive(tmp)
        c = sqlite3.connect(tmp)
        try:
            n = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        finally:
            c.close()
        if n < 1:
            return None
        db.replace_with(tmp)
        _state["prev"] = pm.message_id
        print(f"✅ Zaxira tiklandi: {n} ta foydalanuvchi")
        return pm.message_id
    except Exception as e:  # noqa: BLE001
        _state["no_delete"] = True  # tiklab bo'lmadi: eski zaxirani o'chirib yubormaymiz
        print("Zaxirani tiklab bo'lmadi:", e)
        return None


async def make(bot, admin_id, force=False):
    """Zaxira oladi (o'zgargan bo'lsa yoki force). Yuborilsa True."""
    if not admin_id:
        return False
    tmp = os.path.join(tempfile.gettempdir(), "biznes_backup.db")
    if os.path.exists(tmp):
        os.remove(tmp)
    h = db.snapshot(tmp)
    if not force and h == _state["hash"]:
        return False
    if _state["prev"] is None and not _state["no_delete"]:  # oldingi qadalgan zaxirani topamiz (to'planib qolmasligi uchun)
        try:
            pm = getattr(await bot.get_chat(admin_id), "pinned_message", None)
            if pm and (getattr(pm, "caption", "") or "").startswith(CAPTION):
                _state["prev"] = pm.message_id
        except Exception:  # noqa: BLE001
            pass
    with open(tmp, "rb") as fh:
        m = await bot.send_document(admin_id, document=fh, filename="biznes_backup.db",
                                    caption=f"{CAPTION} {time.strftime('%Y-%m-%d %H:%M', time.gmtime())} UTC",
                                    disable_notification=True)
    pinned = False
    try:
        await bot.pin_chat_message(admin_id, m.message_id, disable_notification=True)
        pinned = True
    except Exception as e:  # noqa: BLE001
        print("Zaxirani qadab bo'lmadi (tiklash ishlamasligi mumkin):", e)
    old = _state["prev"]
    _state["hash"], _state["prev"] = h, m.message_id
    if pinned and old and old != m.message_id:  # yangisi qadalgandan keyingina eskisini o'chiramiz
        try:
            await bot.delete_message(admin_id, old)
        except Exception:  # noqa: BLE001
            pass
    db.run("INSERT OR REPLACE INTO settings(key, value) VALUES('last_backup', ?)",
           (time.strftime("%Y-%m-%d %H:%M", time.gmtime()) + " UTC" + ("" if pinned else " (qadalmadi!)"),))
    return True


async def loop(bot, admin_id, every=900):
    """Har 15 daqiqada, baza o'zgargan bo'lsa, zaxira yuboradi."""
    await asyncio.sleep(90)
    while True:
        try:
            await make(bot, admin_id)
        except Exception as e:  # noqa: BLE001
            print("Zaxirada xato:", e)
        await asyncio.sleep(every)
