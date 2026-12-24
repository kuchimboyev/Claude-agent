"""Gemini orqali javob yozish. Kalit: GEMINI_API_KEY (Render → Environment)."""
import os

import httpx


SYSTEM = ("Sen {name}ning Telegramdagi AI yordamchisisan. {name} hozir band. "
          "Suhbatdosh qaysi tilda yozsa, o'sha tilda qisqa (1-3 gap), samimiy javob ber. "
          "O'zingni {name} deb tanishtirma; so'rashsa, AI yordamchi ekaningni ayt. "
          "{name} nomidan va'da, kelishuv yoki pul masalasida javob berma, uning shaxsiy ma'lumotlarini "
          "aytma va o'ylab topma. Bilmasang, {name}ga yetkazishingni ayt. Reklama va havola yozma.")


async def reply(name, history):
    """history: [(egasimi, matn), ...] eskisidan yangisiga. Javob matni yoki None."""
    key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite"
    if not key:
        return None
    contents = []
    for mine, text in history:
        role = "model" if mine else "user"
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"][0]["text"] += "\n" + text
        else:
            contents.append({"role": role, "parts": [{"text": text}]})
    while contents and contents[0]["role"] == "model":
        contents.pop(0)
    if not contents:
        return None
    body = {"system_instruction": {"parts": [{"text": SYSTEM.format(name=name)}]}, "contents": contents}
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                             headers={"x-goog-api-key": key}, json=body)
        r.raise_for_status()
        parts = r.json()["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip() or None
    except Exception as e:  # noqa: BLE001
        print("Gemini xatosi:", e)
        return None
