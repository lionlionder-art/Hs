import io, json, os, random, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests

# Kalitlar Render > Environment bo'limidan olinadi
MANAGER_TOKEN = os.environ["BOT_TOKEN"]
GEMINI_KEY = os.environ["GEMINI_KEY"]
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))  # 0 = hamma foydalana oladi
MODEL = "gemini-flash-latest"
DB_FILE = "bots.json"

lock = threading.Lock()
bots = {}     # bot_id -> {token, owner, username, prompt}
waiting = {}  # owner_id -> bot_id (tavsif kutilmoqda)

if os.path.exists(DB_FILE):
    with open(DB_FILE, encoding="utf-8") as f:
        bots = json.load(f)


def save():
    with lock:
        with open(DB_FILE, "w", encoding="utf-8") as f:
            json.dump(bots, f, ensure_ascii=False, indent=2)


def api(token, method, files=None, **params):
    url = f"https://api.telegram.org/bot{token}/{method}"
    if files:
        r = requests.post(url, data=params, files=files, timeout=70)
    else:
        r = requests.post(url, json=params, timeout=70)
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram xatosi"))
    return data["result"]


def send(token, chat_id, text):
    for i in range(0, len(text), 4000):
        api(token, "sendMessage", chat_id=chat_id, text=text[i:i + 4000])


def gemini(system, text):
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}]}
    error = "Gemini javob bermadi"
    for attempt, model in enumerate([MODEL, MODEL, "gemini-flash-lite-latest",
                                     "gemini-flash-lite-latest"]):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            data = requests.post(url, json=body, headers={"x-goog-api-key": GEMINI_KEY},
                                 timeout=60).json()
        except (requests.RequestException, ValueError):
            data = {}
        if "candidates" in data:
            parts = data["candidates"][0].get("content", {}).get("parts", [])
            return "".join(p.get("text", "") for p in parts) or "Javob topilmadi."
        error = data.get("error", {}).get("message", error)
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(error)


def guest(token, msg, prompt):
    text = msg.get("text")
    if not text:
        return
    try:
        answer = gemini(prompt, text)[:4096]
    except Exception as e:
        print("Gemini xatosi:", e)
        answer = "Hozir javob bera olmadim."
    api(token, "answerGuestQuery", guest_query_id=msg["guest_query_id"],
        result={"type": "article", "id": "1", "title": "Javob",
                "input_message_content": {"message_text": answer}})


def poll(token, handler, alive=lambda: True):
    offset = 0
    while alive():
        try:
            updates = api(token, "getUpdates", offset=offset, timeout=50,
                          allowed_updates=["message", "managed_bot", "guest_message"])
            for u in updates:
                offset = u["update_id"] + 1
                try:
                    handler(u)
                except Exception as e:
                    print("Xato:", str(e).replace(token, "***"))
        except Exception as e:
            print("Ulanish xatosi:", str(e).replace(token, "***"))
            time.sleep(5)


def start_child(bot_id):
    token = bots[bot_id]["token"]

    def handle(u):
        if "guest_message" in u:
            return guest(token, u["guest_message"], bots[bot_id]["prompt"])
        msg = u.get("message", {})
        text = msg.get("text")
        if not text:
            return
        chat = msg["chat"]["id"]
        if text == "/start":
            text = "Salom! O'zingni tanishtir."
        try:
            send(token, chat, gemini(bots[bot_id]["prompt"], text))
        except Exception as e:
            print("Gemini xatosi:", e)
            send(token, chat, "Hozir javob bera olmadim, keyinroq urinib ko'ring.")

    threading.Thread(target=poll, args=(token, handle), daemon=True).start()


def manager(u):
    if "guest_message" in u:
        msg = u["guest_message"]
        if ADMIN_ID and msg.get("from", {}).get("id") != ADMIN_ID:
            return
        return guest(MANAGER_TOKEN, msg, "Sen foydali yordamchisan. Foydalanuvchi tilida javob ber.")
    if "managed_bot" in u:  # yangi bot yaratildi
        owner = u["managed_bot"]["user"]["id"]
        child = u["managed_bot"]["bot"]
        bot_id = str(child["id"])
        if ADMIN_ID and owner != ADMIN_ID:
            return
        token = api(MANAGER_TOKEN, "getManagedBotToken", user_id=child["id"])
        is_new = bot_id not in bots
        old = bots.get(bot_id, {})
        bots[bot_id] = {"token": token, "owner": owner, "username": child["username"],
                        "prompt": old.get("prompt", "Sen foydali yordamchisan.")}
        save()
        if is_new:
            start_child(bot_id)
        waiting[owner] = bot_id
        send(MANAGER_TOKEN, owner,
             f"✅ @{child['username']} yaratildi va ishga tushdi!\n\n"
             "Endi u nima qilishi kerakligini yozing.")
        return

    msg = u.get("message", {})
    text = msg.get("text")
    if not text:
        return
    user = msg["from"]["id"]
    chat = msg["chat"]["id"]
    if ADMIN_ID and user != ADMIN_ID:
        return send(MANAGER_TOKEN, chat, "Bu bot shaxsiy.")

    if text in ("/start", "/newbot"):
        me = api(MANAGER_TOKEN, "getMe")["username"]
        name = f"my{random.randint(10000, 99999)}_bot"
        send(MANAGER_TOKEN, chat,
             "Yangi bot yaratish uchun havolani bosing va tasdiqlang:\n"
             f"https://t.me/newbot/{me}/{name}?name=Yangi+Bot")
    elif text == "/mybots":
        names = [f"@{b['username']}" for b in bots.values() if b["owner"] == user]
        send(MANAGER_TOKEN, chat, "\n".join(names) or "Hali bot yo'q. /newbot")
    elif user in waiting:
        bot_id = waiting.pop(user)
        bots[bot_id]["prompt"] = ("Sen Telegram botsan. Foydalanuvchi tilida javob ber. "
                                  "Vazifang: " + text)
        save()
        send(MANAGER_TOKEN, chat,
             f"Tayyor! @{bots[bot_id]['username']} ga yozib ko'ring.")
    elif text.startswith("/code "):
        send(MANAGER_TOKEN, chat, "Kod yozilmoqda...")
        code = gemini("Faqat to'liq Python (pyTelegramBotAPI) kodi qaytar, markdownsiz. "
                      "Token o'rniga 'TOKEN' yoz.", text[6:])
        api(MANAGER_TOKEN, "sendDocument", chat_id=chat,
            files={"document": ("bot.py", io.BytesIO(code.encode()))})
    else:
        send(MANAGER_TOKEN, chat, "/newbot - yangi bot\n/mybots - botlarim\n/code tavsif - bot kodi")


class Ping(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    do_HEAD = do_GET


def web_server():
    port = int(os.environ.get("PORT", 10000))
    HTTPServer(("0.0.0.0", port), Ping).serve_forever()


if __name__ == "__main__":
    threading.Thread(target=web_server, daemon=True).start()
    me = api(MANAGER_TOKEN, "getMe")
    if not me.get("can_manage_bots"):
        raise SystemExit("BotFather mini-ilovasida 'Bot Management Mode' ni yoqing!")
    for bot_id in bots:
        start_child(bot_id)
    print(f"@{me['username']} ishlayapti...")
    poll(MANAGER_TOKEN, manager)
