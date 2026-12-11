"""Собирает цены всех товаров archivep.kr в prices.json (запускается роботом GitHub Actions)."""
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO

try:  # Pillow уменьшает фото товаров; без него приложение берёт фото прямо с сайта
    from PIL import Image
except ImportError:
    Image = None

BASE = os.getenv("SHOP_BASE", "https://archivep.kr").rstrip("/")
OUT = os.getenv("PRICES_FILE", "prices.json")
IMG_DIR = os.getenv("IMG_DIR", "img")  # маленькие копии фото товаров, лежат рядом с приложением
DET_DIR = os.getenv("DET_DIR", "details")  # подробности товара (характеристики, описание, фото) — по файлу на товар
DELAY = float(os.getenv("CRAWL_DELAY", "0.6"))  # пауза между запросами в каждом потоке, чтобы не нагружать магазин
THREADS = int(os.getenv("CRAWL_THREADS", "3"))
DEBUG_IDS = {"1627", "1633", "1635"}  # для этих товаров сохраняем фрагменты страницы, чтобы проверить признак «распродано»
DEBUG = {}
MAX_ID = int(os.getenv("SCAN_MAX_ID", "2000"))   # до какого номера искать товары при первом полном обходе
AHEAD = 120                                      # насколько дальше последнего известного номера искать новинки
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def get_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ko,en;q=0.8", "Referer": BASE + "/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def get(url: str) -> str:
    return get_bytes(url).decode("utf-8", "replace")


THUMB_V = 2   # версия миниатюр: 2 — 640 px, чётко на экране телефона (раньше было 360 px)


def thumbnail(pid: str, src: str, old: dict):
    """Сохраняет фото товара 640 px в img/<номер>.webp; повторно не качает, если фото и версия те же."""
    if not Image or not src:
        return None
    path = f"{IMG_DIR}/{pid}.webp"
    if old.get("iu") == src and old.get("tv") == THUMB_V and os.path.exists(path):
        return path
    try:
        im = Image.open(BytesIO(get_bytes(src)))
        im = im.convert("RGBA") if im.mode in ("P", "LA", "RGBA") else im.convert("RGB")
        im.thumbnail((640, 640), Image.LANCZOS)
        os.makedirs(IMG_DIR, exist_ok=True)
        im.save(path, "WEBP", quality=84, method=6)
        return path
    except Exception as e:  # noqa: BLE001
        print(f"фото {pid}: {e}")
        return None


def product_id(url: str):
    m = re.search(r"/product/[^/]+/(\d+)", url) or re.search(r"product_no=(\d+)", url)
    return m.group(1) if m else None


def from_sitemap() -> dict:
    """Ссылки на товары из карты сайта (в том числе вложенных карт)."""
    found, queue, seen = {}, [BASE + "/sitemap.xml"], set()
    while queue:
        url = queue.pop(0)
        if url in seen or len(seen) > 30:
            continue
        seen.add(url)
        try:
            xml = get(url)
        except Exception as e:  # noqa: BLE001
            print(f"карта сайта недоступна: {url}: {e}")
            continue
        for loc in re.findall(r"<loc>\s*(.*?)\s*</loc>", xml, re.S):
            loc = html.unescape(loc)
            if loc.endswith(".xml") or ".xml?" in loc or loc.endswith(".xml.gz"):
                queue.append(loc)
            elif (pid := product_id(loc)):
                found.setdefault(pid, loc)
    return found


def meta(page: str, name: str):
    for tag in re.findall(r"<meta\b[^>]*>", page, re.I):
        if re.search(rf'(?:property|name)\s*=\s*["\']{re.escape(name)}["\']', tag, re.I):
            m = re.search(r'content\s*=\s*"([^"]*)"', tag, re.I) or re.search(r"content\s*=\s*'([^']*)'", tag, re.I)
            if m:
                return html.unescape(m.group(1)).strip()
    return None


def num(s) -> int:
    digits = re.sub(r"[^\d]", "", str(s or "").split(".")[0])
    return int(digits) if digits else 0


def parse(page: str, url: str):
    is_product = bool(meta(page, "product:price:amount")) or (meta(page, "og:type") or "").lower() == "product"
    if not is_product:
        return None
    pretty = meta(page, "og:url")
    if pretty and pretty.startswith("http"):
        url = pretty
    full = num(meta(page, "product:price:amount"))
    price = num(meta(page, "product:sale_price:amount")) or full
    if not price:
        m = re.search(r"(\d{1,3}(?:,\d{3})+)\s*원", page)
        price = num(m.group(1)) if m else 0
    if not price:
        return None
    title = meta(page, "og:title") or ""
    title = re.sub(r"\s*[-|:]\s*ARCHIVE\.?P.*$", "", title, flags=re.I).strip() or "Товар"
    image = meta(page, "og:image") or ""
    if image.startswith("//"):
        image = "https:" + image
    avail = (meta(page, "product:availability") or "").lower()
    sold = "out of stock" in avail or "oos" == avail or is_sold_out(page)
    item = {"t": title, "p": price, "i": image, "u": url}
    if full > price:
        item["f"] = full
    if sold:
        item["s"] = 1
    desc = meta(page, "og:description") or meta(page, "description") or ""
    desc = re.sub(r"\s+", " ", desc).strip()
    if desc and desc != title:
        item["d"] = desc[:260]
    opts, sold_opts = options(page)
    if opts:
        item["o"] = opts
    if sold_opts:
        item["x"] = sold_opts
    item["_det"] = details(page)   # уйдёт в отдельный файл details/<номер>.json
    return item


# ---------- Подробности товара: характеристики, описание, фото из блока «상세정보» ----------
def clean(s: str) -> str:
    s = re.sub(r"<(script|style)\b.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", s, flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    return re.sub(r"\s*\n\s*", "\n", s).strip()


# строки, которые относятся к покупке, а не к самому товару
SKIP_LABEL = re.compile(r"상품명|판매가|소비자가|할인|적립|구매방법|배송주기|수량|총 상품|옵션|결제|쿠폰|최소주문|최대주문|공급가|정기배송|^배송$|^사이즈$|^배송비$")
SHIP_LABEL = re.compile(r"^배송 ?(방법|지역|비용|기간|안내)$")


def details(page: str) -> dict:
    spec, seen = [], set()
    pairs = [(m.group(1), m.group(2)) for m in re.finditer(r"<th\b[^>]*>(.*?)</th>\s*<td\b[^>]*>(.*?)</td>", page, re.S | re.I)]
    pairs += [(m.group(1), m.group(2)) for m in re.finditer(r"<dt\b[^>]*>(.*?)</dt>\s*<dd\b[^>]*>(.*?)</dd>", page, re.S | re.I)]
    for k, v in pairs:
        k, v = clean(k).replace("\n", " "), clean(v)
        if not k or not v or len(k) > 24 or len(v) > 400 or "필수" in v or "선택해" in v or "{" in v:
            continue
        if SHIP_LABEL.search(k):
            continue   # доставка не нужна
        if not SKIP_LABEL.search(k) and k not in seen:
            seen.add(k)
            spec.append([k, v[:300]])
    det = {}
    if spec:
        det["spec"] = spec[:15]
    # дополнительные фото товара — галерея наверху страницы (кроме первого: оно уже есть как главное фото)
    photos = []
    g = re.search(r"xans-product-addimage.*?</ul>", page, re.S)
    if g:
        for src in re.findall(r'<img\b[^>]*\bsrc\s*=\s*"([^"]+)"', g.group(0)):
            src = "https:" + src if src.startswith("//") else (BASE + src if src.startswith("/") else src)
            if src not in photos:
                photos.append(src)
    # подробное описание — только блок prdDetailContent (до «관련상품»/отзывов); на этом сайте это картинки
    imgs, text = [], ""
    m = re.search(r'id\s*=\s*"prdDetailContent"', page)
    if m:
        tag_end = page.find(">", m.start())
        end_m = re.search(r"<!--\s*관련상품|xans-product-relation|id\s*=\s*\"(prdReview|prdQnA|prdInfo)\"", page[tag_end:])
        region = page[tag_end + 1: tag_end + end_m.start()] if end_m else page[tag_end + 1: tag_end + 80000]
        for tag in re.findall(r"<img\b[^>]*>", region, re.I):
            if re.search(r'data-origin-src\s*=\s*"[^"]*notice', tag, re.I):
                continue   # общая памятка магазина (доставка, обмен) — не про товар
            src = (re.search(r'ec-data-src\s*=\s*"([^"]+)"', tag) or re.search(r'\bsrc\s*=\s*"([^"]+)"', tag) or [None, None])[1]
            if not src or re.search(r"\.(svg|gif)(\?|$)|morenvyimg|/icon|btn_|blank\.|spacer|loading", src, re.I):
                continue
            src = html.unescape(src)
            src = "https:" + src if src.startswith("//") else (BASE + src if src.startswith("/") else src)
            if src not in imgs:
                imgs.append(src)
        region = re.sub(r"<upsell-[^>]*>.*?</upsell-[^>]*>|<!--.*?-->", " ", region, flags=re.S)
        text = clean(region)
        if re.search(r"수량증가|장바구니|총 상품금액", text):
            text = ""   # это не описание, а служебный текст страницы
        # строки про доставку не нужны
        lines = text.split("\n")
        kept = [l for l in lines if not re.search(r"배송|발송|택배|delivery|shipping", l, re.I)]
        text = "\n".join(kept).strip()
        if len(kept) < len(lines) and len(text) < 40:
            text = ""   # от объявления о доставке остались одни обрывки
    if photos[1:]:
        det["ph"] = photos[1:8]
    if imgs:
        det["img"] = imgs[:30]
    if len(text) >= 15:
        det["text"] = text[:2500]
    return det


def is_sold_out(page: str) -> bool:
    """Распродан ли товар. Магазин на Cafe24 сам пишет это в данных страницы:
    is_soldout_icon = 'T' или остаток stock_number = 0; плюс видимая кнопка «SOLD OUT» (у скрытой в class есть displaynone)."""
    if re.search(r"is_soldout_icon\s*=\s*'T'", page):
        return True
    m = re.search(r"var stock_number\s*=\s*'(\d+)'", page)
    if m and m.group(1) == "0" and re.search(r'"use_stock\\?":\s*true', page) and re.search(r'use_soldout\\?":\\?"T', page):
        return True
    for cls in re.findall(r'class\s*=\s*"([^"]*)"', page):
        c = cls.lower()
        if ("soldout" in c or "sold_out" in c or "sold-out" in c) and "displaynone" not in c and "icon" not in c:
            return True
    for tag in re.findall(r"<img\b[^>]*>", page, re.I):   # значок «품절» в списке значков товара
        if re.search(r'alt\s*=\s*"품절"', tag) and "displaynone" not in tag:
            return True
    return False


def detail_excerpt(page: str) -> list:
    """Куски исходной страницы вокруг описания и таблиц — чтобы проверить разбор подробностей."""
    out = []
    for pat in (r'prdDetail', r'detailArea', r'상세정보', r'xans-product-detaildesign', r'xans-product-additional', r'ec-data-src'):
        m = re.search(pat, page)
        if m:
            out.append(pat + ": " + re.sub(r"\s+", " ", page[max(0, m.start() - 200): m.start() + 1800]))
    return out


def debug_snippets(page: str) -> list:
    out = []
    for m in re.finditer(r"품절|soldout|sold_out|SOLD OUT|btnBuy|구매하기", page, re.I):
        s = page[max(0, m.start() - 90): m.end() + 60]
        out.append(re.sub(r"\s+", " ", s))
        if len(out) >= 25:
            break
    return out


def options(page: str):
    """Варианты товара из выпадающих списков (размеры, цвета и т.п.). Возвращает (все, распроданные)."""
    opts, sold = [], []
    for sel in re.findall(r"<select\b[^>]*(?:product_option|option)[^>]*>(.*?)</select>", page, re.S | re.I):
        for value, text in re.findall(r"<option\b[^>]*?value\s*=\s*[\"']([^\"']*)[\"'][^>]*>(.*?)</option>", sel, re.S | re.I):
            text = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
            if (value in ("", "*", "**") or not text or "필수" in text or "선택" in text or set(text) <= set("-= ")
                    or "배송" in text):  # выбор доставки (국내배송 / 해외배송) — не вариант товара
                continue
            is_sold = "품절" in text
            text = re.sub(r"\s*\[?\s*품절\s*\]?", "", text).strip()
            if text and text not in opts:
                opts.append(text)
                if is_sold:
                    sold.append(text)
    return opts[:60], sold


def detail_url(pid: str) -> str:
    return f"{BASE}/product/detail.html?product_no={pid}"


def fetch_item(pid: str, url: str):
    """Страница товара с повторными попытками: магазин иногда отвечает ошибкой, если запросов много."""
    item = None
    for attempt in range(4):
        try:
            page = get(url)
            item = parse(page, url)
            if pid in DEBUG_IDS:
                DEBUG[pid] = {"found": bool(item), "sold": bool(item and item.get("s")),
                              "parsed": (item or {}).get("_det", {}) if isinstance(item, dict) else {}}
            break
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "404" in msg or "410" in msg:
                item = None
                break
            item = ("error", msg[:60])
            time.sleep(3 * (attempt + 1))   # 3, 6, 9 секунд и снова пробуем
    time.sleep(DELAY)
    return pid, item


# разделы сайта, на которые ведут баннеры: номер раздела -> вид страницы
BANNER_CATS = {126: "project", 121: "list", 119: "list", 120: "list", 111: "project", 112: "project",
               98: "project", 95: "project", 96: "project", 97: "project", 90: "list", 153: "list"}


def category_ids(cate: int, kind: str) -> list:
    """Номера товаров раздела в том порядке, как на сайте (все страницы)."""
    ids, seen = [], set()
    for page in range(1, 11):
        html = get(f"{BASE}/product/{kind}.html?cate_no={cate}&page={page}")
        found = re.findall(r"/product/[^\"'\s<>]*?/(\d+)/category/%d/" % cate, html)
        found += re.findall(r"product_no=(\d+)[^\"'<>]*?cate_no=%d\b" % cate, html)
        new = [i for i in dict.fromkeys(found) if i not in seen]   # на странице ссылка на товар бывает дважды
        if not new:
            break
        for i in new:
            seen.add(i); ids.append(i)
        time.sleep(DELAY)
    return ids


def new_ids() -> list:
    """Товары из блока «새롭게 제작되었어요» (новинки) на главной странице сайта — по ним ставим метку «Новинка»."""
    try:
        html = get(BASE + "/")
    except Exception as e:
        print("главная не открылась:", e)
        return []
    i = html.find("새롭게")
    if i < 0:
        print("блок новинок на главной не найден")
        return []
    start = html.find("xans-product-listmain", i)
    end = html.find("xans-product-listmain", start + 40) if start >= 0 else -1
    chunk = html[i:end] if 0 <= start < end and end - i < 200000 else html[i:i + 60000]
    found = re.findall(r"/product/[^\"'\s<>]*?/(\d+)/category/", chunk) + re.findall(r"product_no=(\d+)", chunk)
    ids = list(dict.fromkeys(found))[:40]
    print(f"новинок на главной: {len(ids)}")
    return ids


def collect_cats(prev: dict) -> dict:
    cats = {}
    for cate, kind in BANNER_CATS.items():
        try:
            ids = category_ids(cate, kind)
        except Exception as e:  # сайт не ответил — оставляем прошлый состав раздела
            print(f"раздел {cate}: ошибка {e}")
            ids = []
        cats[str(cate)] = ids or prev.get(str(cate), [])
        print(f"раздел {cate}: {len(cats[str(cate)])} товаров")
    return cats


def main() -> int:
    try:
        prev_data = json.load(open(OUT, encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        prev_data = {}
    old = prev_data.get("products", {})
    # полный перебор всех номеров: при ручном запуске (Run workflow) и если полного обхода ещё не было
    full = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch" or not prev_data.get("full") or os.getenv("FULL_SCAN") == "1"

    # 1) какие номера товаров проверять: из карты сайта, из прошлого каталога и перебором номеров
    links = from_sitemap()
    print(f"в карте сайта товаров: {len(links)}")
    for pid, item in old.items():
        links.setdefault(pid, detail_url(pid))
    known_max = max([int(k) for k in links] or [0])
    # первый запуск — полный перебор; потом только номера после последнего известного (новинки)
    top = max(MAX_ID, known_max + AHEAD) if full else known_max + AHEAD
    start = 1 if full else max(1, known_max - 10)
    for n in range(start, top + 1):
        links.setdefault(str(n), detail_url(str(n)))
    print(f"{'ПОЛНЫЙ обход' if full else 'Обычный обход'}: проверяю номеров {len(links)} (перебор {start}–{top})")

    # 2) обходим в несколько потоков
    products, errors, error_kinds = {}, 0, {}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with ThreadPoolExecutor(THREADS) as pool:
        for done, (pid, item) in enumerate(pool.map(lambda kv: fetch_item(*kv), links.items()), 1):
            if isinstance(item, tuple):      # страница не открылась даже после повторов — оставляем прошлую цену
                errors += 1
                kind = re.sub(r"\d{4,}", "", item[1])[:40]
                error_kinds[kind] = error_kinds.get(kind, 0) + 1
                if pid in old:
                    products[pid] = old[pid]
                continue
            if item:
                thumb = thumbnail(pid, item["i"], old.get(pid, {}))
                if thumb:
                    item["th"], item["iu"], item["tv"] = thumb, item["i"], THUMB_V
                # дата, когда товар впервые попал в каталог (для плашки «Новинка» в магазине);
                # при самом первом полном обходе старые товары новинками не считаем
                first_seen = old.get(pid, {}).get("n")
                if first_seen:
                    item["n"] = first_seen
                elif prev_data.get("full"):
                    item["n"] = today
                products[pid] = item
            if done % 200 == 0:
                print(f"  проверено {done}/{len(links)}, найдено товаров: {len(products)}")

    print(f"готово: {len(products)} товаров, ошибок сети: {errors}")
    if not products or len(products) < len(old) // 2:
        print("слишком мало товаров по сравнению с прошлым разом — не перезаписываю prices.json")
        return 1
    # подробности каждого товара — в details/<номер>.json (перезаписываем, только если изменились)
    os.makedirs(DET_DIR, exist_ok=True)
    wrote = 0
    for pid, item in products.items():
        det = item.pop("_det", None)
        if det is None:
            continue
        path = f"{DET_DIR}/{pid}.json"
        new = json.dumps(det, ensure_ascii=False, separators=(",", ":"))
        try:
            old_text = open(path, encoding="utf-8").read()
        except FileNotFoundError:
            old_text = ""
        if det and new != old_text:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
            wrote += 1
        elif not det and old_text:
            os.remove(path)   # описания больше нет — старый файл (с мусором прошлых версий) убираем
            wrote += 1
        if det:
            item["dt"] = 1   # у товара есть файл с подробностями
    print(f"подробности обновлены у {wrote} товаров")
    data = {"updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "full": 1 if (full or prev_data.get("full")) else 0, "count": len(products),
            "stats": {"checked": len(links), "errors": errors, "error_kinds": error_kinds,
                      "sold": sum(1 for x in products.values() if x.get("s"))},
            "debug": DEBUG,
            "cats": collect_cats(prev_data.get("cats") or {}),
            "newIds": new_ids() or prev_data.get("newIds") or [],
            "products": dict(sorted(products.items(), key=lambda kv: int(kv[0])))}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
