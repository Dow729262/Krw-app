"""Бот магазина ARCHIVE.P: слежка за товарами и новинки.

Запускается роботом GitHub Actions раз в ~10 минут (и сразу после обновления цен):
  1) читает новые сообщения и нажатия кнопок, отвечает на команды;
  2) сравнивает каталог prices.json с прошлым разом и рассылает уведомления:
     новинки — всем, кто их не выключил; снижение цены и появление в наличии — тем, кто следит за товаром.
Состояние (подписчики, слежки, известные товары) хранится в bot_state.json,
который workflow сохраняет в закрытый кэш Actions, а не в публичный репозиторий.
Только стандартная библиотека Python.
"""
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request

TOKEN = os.environ.get("BOT_TOKEN", "").strip()
API = os.getenv("TG_API", "https://api.telegram.org").rstrip("/")
STATE_FILE = os.getenv("STATE_FILE", "bot_state.json")
PRICES_FILE = os.getenv("PRICES_FILE", "prices.json")
CBR_URL = os.getenv("CBR_URL", "https://www.cbr-xml-daily.ru/daily_json.js")
NEW_LIMIT = 8  # сколько новинок перечислять в одном сообщении


# ---------- Telegram ----------
def tg(method: str, **params):
    data = json.dumps(params).encode()
    req = urllib.request.Request(f"{API}/bot{TOKEN}/{method}", data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r).get("result")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"{method}: {e.code} {body[:200]}") from None


def send(chat_id, text, buttons=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    try:
        tg("sendMessage", **params)
        return True
    except RuntimeError as e:
        print(f"не отправилось в {chat_id}: {e}")
        return "403" not in str(e) and "chat not found" not in str(e)  # False — пользователь заблокировал бота


# ---------- данные ----------
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def cbr_rate():
    try:
        with urllib.request.urlopen(CBR_URL, timeout=20) as r:
            v = json.load(r)["Valute"]["KRW"]
        return v["Value"] / v["Nominal"]
    except Exception as e:  # noqa: BLE001
        print(f"курс ЦБ недоступен: {e}")
        return 0


def money(krw, rate=None):
    """Цена в вонах в том же виде, что на сайте ARCHIVE.P: 139,000원."""
    return f"{int(krw):,}원"


def product_id(text: str):
    m = re.search(r"/product/[^/\s]+/(\d+)", text) or re.search(r"product_no=(\d+)", text)
    if m:
        return m.group(1)
    m = re.fullmatch(r"\s*(?:w|№\s*)?(\d{1,6})\s*", text)
    return m.group(1) if m else None


# ---------- команды ----------
HELP = (
    "Я слежу за магазином <b>ARCHIVE.P</b>.\n\n"
    "🆕 Присылаю новинки (выключить или включить — /new).\n"
    "🔔 Слежу за товарами: напишу, когда товар подешевеет или снова появится в наличии.\n\n"
    "Как следить: в магазине откройте товар и нажмите «Следить», или пришлите мне ссылку на товар с archivep.kr.\n\n"
    "/list — за чем я слежу\n/new — новинки вкл/выкл\n/stop — отписаться от всего\n\n"
    "Отвечаю с задержкой до 10–20 минут: я проверяю сообщения по расписанию."
)


def shop_button(shop_url):
    return [[{"text": "🛍 Открыть магазин", "web_app": {"url": shop_url}}]] if shop_url else None


def describe(pid, p, rate):
    if not p:
        return f"товар № {pid}"
    name = html.escape(p.get("r") or p.get("t") or f"№ {pid}")   # r — русское название от ru.js
    url = html.escape(p.get("u", ""), quote=True)
    return f'<a href="{url}">{name}</a> — {money(p["p"], rate)}' + (" (распродано)" if p.get("s") else "")


def watch(state, chat_id, pid, catalog, rate):
    chat = state["chats"].setdefault(str(chat_id), {"new": True, "watch": {}})
    p = catalog.get(pid)
    chat["watch"][pid] = {"p": p["p"], "s": int(bool(p.get("s")))} if p else None
    if p:
        what = "появится в наличии" if p.get("s") else "подешевеет или закончится и снова появится"
        text = f"🔔 Слежу за товаром:\n{describe(pid, p, rate)}\n\nНапишу, когда он {what}."
    else:
        text = (f"🔔 Слежу за товаром № {pid}. Его пока нет в каталоге цен — "
                "напишу, когда он появится, и дальше буду следить за ценой.")
    send(chat_id, text, [[{"text": "Перестать следить", "callback_data": f"uw:{pid}"}]])


def handle_message(state, msg, catalog, rate, shop_url):
    chat_id = msg["chat"]["id"]
    if msg["chat"].get("type") != "private":
        return
    text = (msg.get("text") or "").strip()
    key = str(chat_id)
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()

    if cmd == "/start":
        is_new = key not in state["chats"]
        state["chats"].setdefault(key, {"new": True, "watch": {}})
        payload = arg.strip()
        if payload.startswith("w") and payload[1:].isdigit():
            watch(state, chat_id, payload[1:], catalog, rate)
            if is_new:
                send(chat_id, "Вы подписаны и на новинки ARCHIVE.P. Выключить — /new.", shop_button(shop_url))
            return
        send(chat_id, "Привет! " + HELP, shop_button(shop_url))
    elif cmd in ("/help", "помощь"):
        send(chat_id, HELP, shop_button(shop_url))
    elif cmd == "/list":
        w = state["chats"].get(key, {}).get("watch", {})
        if not w:
            send(chat_id, "Пока ни за чем не слежу. Откройте товар в магазине и нажмите «Следить».", shop_button(shop_url))
            return
        lines = [f"• {describe(pid, catalog.get(pid), rate)}" for pid in w]
        buttons = [[{"text": f"Не следить № {pid}", "callback_data": f"uw:{pid}"}] for pid in list(w)[:20]]
        send(chat_id, "🔔 Слежу за товарами:\n" + "\n".join(lines), buttons)
    elif cmd == "/new":
        chat = state["chats"].setdefault(key, {"new": True, "watch": {}})
        chat["new"] = not chat.get("new", True)
        send(chat_id, "🆕 Новинки включены." if chat["new"] else "🔕 Новинки выключены. Включить снова — /new.")
    elif cmd == "/stop":
        state["chats"].pop(key, None)
        send(chat_id, "Вы отписаны от новинок и всех слежек. Вернуться — /start.")
    elif cmd in ("/watch", "/unwatch"):
        pid = product_id(arg)
        if not pid:
            send(chat_id, f"Пришлите номер или ссылку: {cmd} 1635")
        elif cmd == "/watch":
            watch(state, chat_id, pid, catalog, rate)
        else:
            state["chats"].get(key, {}).get("watch", {}).pop(pid, None)
            send(chat_id, f"Больше не слежу за товаром № {pid}.")
    else:
        pid = product_id(text) if ("archivep" in text or text.strip().isdigit()) else None
        if pid:
            watch(state, chat_id, pid, catalog, rate)
        else:
            send(chat_id, HELP, shop_button(shop_url))


def handle_callback(state, cq):
    data = cq.get("data", "")
    chat_id = cq["message"]["chat"]["id"] if cq.get("message") else cq["from"]["id"]
    if data.startswith("uw:"):
        pid = data[3:]
        state["chats"].get(str(chat_id), {}).get("watch", {}).pop(pid, None)
        try:
            tg("answerCallbackQuery", callback_query_id=cq["id"], text=f"Больше не слежу за № {pid}")
        except RuntimeError:
            pass
        send(chat_id, f"Больше не слежу за товаром № {pid}.")


# ---------- уведомления ----------
def notify(state, catalog, rate, shop_url):
    if not catalog:
        return
    ids = set(catalog)
    if not state.get("known"):
        state["known"] = sorted(ids, key=int)  # первый запуск: всё, что есть, новинками не считаем
        print(f"запомнил товаров: {len(ids)}")
    known = set(state["known"])
    fresh = sorted(ids - known, key=int)
    if fresh and len(fresh) <= 60:  # если «новинок» подозрительно много, это сбой обхода, а не новинки
        lines = [f"• {describe(pid, catalog[pid], rate)}" for pid in fresh[:NEW_LIMIT]]
        more = f"\n…и ещё {len(fresh) - NEW_LIMIT}" if len(fresh) > NEW_LIMIT else ""
        text = "🆕 Новинки на ARCHIVE.P:\n" + "\n".join(lines) + more
        for cid, chat in list(state["chats"].items()):
            if chat.get("new", True) and not send(cid, text, shop_button(shop_url)):
                state["chats"].pop(cid, None)
    state["known"] = sorted(known | ids, key=int)

    for cid, chat in list(state["chats"].items()):
        alerts = []
        for pid, snap in list(chat.get("watch", {}).items()):
            p = catalog.get(pid)
            if not p:
                continue
            now = {"p": p["p"], "s": int(bool(p.get("s")))}
            if snap is None:
                alerts.append(f"📦 Появился в каталоге: {describe(pid, p, rate)}")
            else:
                if snap["s"] and not now["s"]:
                    alerts.append(f"✅ Снова в наличии: {describe(pid, p, rate)}")
                if now["p"] < snap["p"]:
                    alerts.append(f"📉 Подешевел: {describe(pid, p, rate)} (было {money(snap['p'])})")
            chat["watch"][pid] = now
        if alerts and not send(cid, "\n\n".join(alerts), shop_button(shop_url)):
            state["chats"].pop(cid, None)


def main() -> int:
    if not TOKEN:
        print("Нет токена бота: добавьте секрет SHOP_BOT_TOKEN в настройках репозитория")
        return 1
    state = load_json(STATE_FILE, {})
    state.setdefault("offset", 0)
    state.setdefault("chats", {})
    catalog = load_json(PRICES_FILE, {}).get("products", {})
    rate = None  # цены показываем в вонах, как на сайте

    me = tg("getMe")
    repo = os.getenv("GITHUB_REPOSITORY", "")
    shop_url = os.getenv("SHOP_URL") or (
        f"https://{repo.split('/')[0].lower()}.github.io/{repo.split('/')[1]}/shop.html?bot={me['username']}" if "/" in repo else "")
    # версия в ссылке: после каждой загрузки файлов ссылка новая, и Telegram не показывает старый магазин из кэша
    if shop_url and os.getenv("GITHUB_SHA"):
        shop_url += ("&" if "?" in shop_url else "?") + "v=" + os.environ["GITHUB_SHA"][:7]

    updates = tg("getUpdates", offset=state["offset"], timeout=0, allowed_updates=["message", "callback_query"]) or []
    print(f"новых сообщений: {len(updates)}, подписчиков: {len(state['chats'])}, товаров в каталоге: {len(catalog)}")
    for u in updates:
        state["offset"] = u["update_id"] + 1
        try:
            if "message" in u:
                handle_message(state, u["message"], catalog, rate, shop_url)
            elif "callback_query" in u:
                handle_callback(state, u["callback_query"])
        except Exception as e:  # noqa: BLE001 — одно сломанное сообщение не должно останавливать бота
            print(f"ошибка при обработке {u.get('update_id')}: {e}")
    if updates:  # подтверждаем Telegram, что эти сообщения обработаны
        tg("getUpdates", offset=state["offset"], timeout=0, limit=1)

    notify(state, catalog, rate, shop_url)

    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
