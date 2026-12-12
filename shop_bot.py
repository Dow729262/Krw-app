"""Бот магазина ARCHIVE.P: заказы, слежка за товарами и новинки.

Запускается роботом GitHub Actions раз в ~10 минут (и сразу после обновления цен):
  1) читает новые сообщения и нажатия кнопок, отвечает на команды;
  2) сравнивает каталог prices.json с прошлым разом и рассылает уведомления:
     новинки — всем, кто их не выключил; снижение цены и появление в наличии — тем, кто следит за товаром.
  3) принимает заказы из магазина (кнопка «🛍 Shop» под полем ввода), выдаёт им номер
     и пересылает продавцу (ADMIN_ID); переписка покупателя и продавца идёт через бота,
     покупатель видит только номер заказа, а не аккаунт продавца.
Состояние (подписчики, слежки, известные товары, заказы) хранится в bot_state.json,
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
ADMIN = os.getenv("ADMIN_ID", "").strip()   # Telegram id продавца: сюда приходят заказы и вопросы покупателей
SHIP_NAMES = {"ozon": "Ozon", "post": "Почта России", "cdek": "СДЭК"}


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


def send(chat_id, text, buttons=None, kb=None, reply_to=None):
    """Отправить сообщение. Возвращает само сообщение (для номера), True при временной ошибке,
    False — если пользователь заблокировал бота."""
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons:
        params["reply_markup"] = {"inline_keyboard": buttons}
    elif kb:
        params["reply_markup"] = kb
    if reply_to:
        params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    try:
        return tg("sendMessage", **params) or True
    except RuntimeError as e:
        print(f"не отправилось в {chat_id}: {e}")
        return "403" not in str(e) and "chat not found" not in str(e)


def copy(to_chat, from_chat, message_id):
    """Скопировать сообщение (фото, стикер, голосовое) без подписи «переслано от» — так аккаунты не видны."""
    try:
        return tg("copyMessage", chat_id=to_chat, from_chat_id=from_chat, message_id=message_id)
    except RuntimeError as e:
        print(f"не скопировалось в {to_chat}: {e}")
        return None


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
    "Я бот магазина <b>ARCHIVE.P</b>.\n\n"
    "🛍 Заказ: откройте магазин кнопкой «🛍 Shop» внизу чата, соберите корзину и нажмите «Оформить заказ». "
    "Заказу дадут номер, а продавец напишет вам сюда.\n"
    "🆕 Присылаю новинки (выключить или включить — /new).\n"
    "🔔 Слежу за товарами: напишу, когда товар подешевеет или снова появится в наличии.\n\n"
    "Как следить: в магазине откройте товар и нажмите «Следить», или пришлите мне ссылку на товар с archivep.kr.\n\n"
    "/list — за чем я слежу\n/new — новинки вкл/выкл\n/stop — отписаться от всего\n\n"
    "Отвечаю с задержкой до 10–20 минут: я проверяю сообщения по расписанию."
)


def shop_keyboard(shop_url):
    """Кнопка магазина под полем ввода. Только из неё магазин может отправить заказ боту (sendData)."""
    if not shop_url:
        return None
    return {"keyboard": [[{"text": "🛍 Shop", "web_app": {"url": shop_url}}]], "resize_keyboard": True, "is_persistent": True}


# ---------- заказы ----------
def opt_extra(opt):
    m = re.search(r"\(\s*\+\s*([\d,]+)\s*원\s*\)", opt or "")
    return int(m.group(1).replace(",", "")) if m else 0


def who(user):
    name = html.escape(" ".join(x for x in (user.get("first_name"), user.get("last_name")) if x) or "без имени")
    nick = f" @{html.escape(user['username'])}" if user.get("username") else ""
    return f"{name}{nick} (id {user.get('id')})"


def order_lines(order, catalog):
    lines, total, n = [], 0, 0
    for pid, opt, q in order["items"]:
        p = catalog.get(pid) or {}
        price = (p.get("p", 0) + opt_extra(opt)) * q
        total += price; n += q
        name = html.escape(p.get("r") or p.get("t") or f"товар № {pid}")
        url = html.escape(p.get("u", ""), quote=True)
        title = f'<a href="{url}">{name}</a>' if url else name
        lines.append(f"{len(lines) + 1}. {title}{' (' + html.escape(opt) + ')' if opt else ''} × {q} — {money(price)}")
    return "\n".join(lines), total, n


def handle_order(state, msg, catalog, shop_url):
    chat_id = msg["chat"]["id"]
    try:
        data = json.loads(msg["web_app_data"]["data"])
        items = [(str(i[0]), str(i[1] or "")[:80], max(1, min(99, int(i[2])))) for i in data["i"]][:60]
        ship = SHIP_NAMES.get(data.get("s"), "—")
        addr = str(data.get("a", "")).strip()[:600]
        assert items and addr
    except Exception as e:  # noqa: BLE001
        print(f"плохой заказ: {e}")
        send(chat_id, "Не получилось прочитать заказ. Откройте магазин кнопкой «🛍 Shop» и попробуйте ещё раз.", kb=shop_keyboard(shop_url))
        return
    state["seq"] = state.get("seq", 0) + 1
    code = f"{state['seq']:04d}"
    order = {"chat": chat_id, "user": msg.get("from", {}), "items": items, "ship": ship, "addr": addr, "t": msg.get("date")}
    state.setdefault("orders", {})[code] = order
    state["chats"].setdefault(str(chat_id), {"new": True, "watch": {}})["order"] = code
    lines, total, n = order_lines(order, catalog)
    body = (f"{lines}\n\nИтого: {n} шт. · {money(total)}\n"
            f"Доставка: {html.escape(ship)}\nАдрес доставки: {html.escape(addr)}")
    send(chat_id, f"✅ <b>Заказ №{code} принят!</b>\n\n{body}\n\n"
                  "Продавец напишет вам сюда, в этот чат. Вопрос по заказу — просто отправьте сообщение, я передам.",
         kb=shop_keyboard(shop_url))
    if ADMIN:
        m = send(ADMIN, f"🧾 <b>Новый заказ №{code}</b>\nПокупатель: {who(order['user'])}\n\n{body}\n\n"
                        "↩️ Ответьте на это сообщение (свайп влево), чтобы написать покупателю. Он увидит только номер заказа.")
        if isinstance(m, dict):
            state.setdefault("amsg", {})[str(m["message_id"])] = code
    else:
        print("ADMIN_ID не задан: заказ сохранён, но продавцу не отправлен")


def relay_to_admin(state, msg, code):
    """Сообщение покупателя по заказу -> продавцу."""
    head = f"💬 <b>Заказ №{code}</b> · покупатель {who(msg.get('from', {}))}:"
    text = (msg.get("text") or "").strip()
    m = send(ADMIN, f"{head}\n{html.escape(text)}" if text else head)
    if not text:
        m = copy(ADMIN, msg["chat"]["id"], msg["message_id"]) or m
    if isinstance(m, dict):
        state.setdefault("amsg", {})[str(m["message_id"])] = code


def relay_to_buyer(state, msg, code):
    """Ответ продавца -> покупателю, от имени магазина, с номером заказа."""
    order = state.get("orders", {}).get(code)
    if not order:
        send(ADMIN, f"Не нашёл заказ №{code}.")
        return
    text = (msg.get("text") or "").strip()
    head = f"💬 <b>Продавец · заказ №{code}:</b>"
    ok = send(order["chat"], f"{head}\n{html.escape(text)}" if text else head)
    if not text and ok:
        ok = copy(order["chat"], msg["chat"]["id"], msg["message_id"])
    send(ADMIN, f"✉️ Отправлено покупателю (заказ №{code})." if ok else f"⚠️ Не доставлено: покупатель заказа №{code} заблокировал бота.",
         reply_to=msg["message_id"])


def admin_command(state, msg, catalog):
    """Команды продавца. Возвращает True, если сообщение обработано."""
    text = (msg.get("text") or "").strip()
    reply = msg.get("reply_to_message")
    if reply and str(reply.get("message_id")) in state.get("amsg", {}):
        relay_to_buyer(state, msg, state["amsg"][str(reply["message_id"])])
        return True
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    if cmd == "/to":
        num, _, rest = arg.strip().partition(" ")
        code = f"{int(num):04d}" if num.isdigit() else ""
        if not code or not rest.strip():
            send(ADMIN, "Как написать покупателю: /to 7 Здравствуйте! Ваш заказ отправлен.")
        else:
            relay_to_buyer(state, {**msg, "text": rest}, code)
        return True
    if cmd == "/orders":
        orders = list(state.get("orders", {}).items())[-10:]
        if not orders:
            send(ADMIN, "Заказов пока нет.")
        for code, o in orders:
            lines, total, n = order_lines(o, catalog)
            m = send(ADMIN, f"🧾 <b>Заказ №{code}</b> · {who(o['user'])}\n{lines}\nИтого: {n} шт. · {money(total)}\n"
                            f"Доставка: {html.escape(o['ship'])}\nАдрес доставки: {html.escape(o['addr'])}")
            if isinstance(m, dict):
                state.setdefault("amsg", {})[str(m["message_id"])] = code
        return True
    return False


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
    if msg.get("web_app_data"):
        handle_order(state, msg, catalog, shop_url)
        return
    if ADMIN and str(chat_id) == ADMIN and admin_command(state, msg, catalog):
        return
    text = (msg.get("text") or "").strip()
    key = str(chat_id)
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()

    if cmd == "/myid":
        send(chat_id, f"Ваш id: <code>{chat_id}</code>")
    elif cmd == "/start":
        is_new = key not in state["chats"]
        state["chats"].setdefault(key, {"new": True, "watch": {}})
        payload = arg.strip()
        if payload == "order":
            send(chat_id, "Чтобы отправить заказ, откройте магазин кнопкой «🛍 Shop» внизу чата и нажмите «Оформить заказ» ещё раз — корзина сохранилась.",
                 kb=shop_keyboard(shop_url))
            return
        if payload.startswith("w") and payload[1:].isdigit():
            watch(state, chat_id, payload[1:], catalog, rate)
            if is_new:
                send(chat_id, "Вы подписаны и на новинки ARCHIVE.P. Выключить — /new.", kb=shop_keyboard(shop_url))
            return
        send(chat_id, "Привет! " + HELP, kb=shop_keyboard(shop_url))
    elif cmd in ("/help", "помощь"):
        send(chat_id, HELP, kb=shop_keyboard(shop_url))
    elif cmd == "/list":
        w = state["chats"].get(key, {}).get("watch", {})
        if not w:
            send(chat_id, "Пока ни за чем не слежу. Откройте товар в магазине и нажмите «Следить».", kb=shop_keyboard(shop_url))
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
        code = state["chats"].get(key, {}).get("order")
        if pid:
            watch(state, chat_id, pid, catalog, rate)
        elif code and ADMIN and not text.startswith("/"):
            relay_to_admin(state, msg, code)
            send(chat_id, f"Передал продавцу ✅ Ответ придёт сюда (заказ №{code}).")
        else:
            send(chat_id, HELP, kb=shop_keyboard(shop_url))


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
            if chat.get("new", True) and not send(cid, text, kb=shop_keyboard(shop_url)):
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
        if alerts and not send(cid, "\n\n".join(alerts), kb=shop_keyboard(shop_url)):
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

    if len(state.get("amsg", {})) > 1000:  # помним только последние сообщения продавцу
        state["amsg"] = dict(list(state["amsg"].items())[-1000:])
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
