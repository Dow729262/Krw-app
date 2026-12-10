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
from datetime import datetime, timezone

BASE = os.getenv("SHOP_BASE", "https://archivep.kr").rstrip("/")
OUT = os.getenv("PRICES_FILE", "prices.json")
DELAY = float(os.getenv("CRAWL_DELAY", "0.8"))  # пауза между запросами, чтобы не нагружать магазин
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ko,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8", "replace")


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


def from_listing() -> dict:
    """Запасной путь: обходим страницы каталога «ALL», пока появляются новые товары."""
    found = {}
    for page in range(1, 120):
        try:
            text = get(f"{BASE}/product/list.html?cate_no=72&page={page}")
        except Exception as e:  # noqa: BLE001
            print(f"каталог, стр. {page}: {e}")
            break
        before = len(found)
        for href in re.findall(r'href="([^"]*/product/[^"]+)"', text):
            href = urllib.parse.urljoin(BASE + "/", html.unescape(href))
            if (pid := product_id(href)):
                found.setdefault(pid, href)
        if len(found) == before:
            break
        time.sleep(DELAY)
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
    sold = "out of stock" in avail or "oos" == avail or bool(
        re.search(r'class="[^"]*\bbtnSoldout\b(?![^"]*\bdisplaynone\b)[^"]*"', page))
    item = {"t": title, "p": price, "i": image, "u": url}
    if full > price:
        item["f"] = full
    if sold:
        item["s"] = 1
    return item


def main() -> int:
    links = from_sitemap()
    print(f"в карте сайта товаров: {len(links)}")
    if len(links) < 20:
        extra = from_listing()
        print(f"в каталоге товаров: {len(extra)}")
        for k, v in extra.items():
            links.setdefault(k, v)
    if not links:
        print("не нашёл ни одного товара — оставляю старый prices.json")
        return 1

    try:
        old = json.load(open(OUT, encoding="utf-8")).get("products", {})
    except (FileNotFoundError, ValueError):
        old = {}

    products, failed = {}, 0
    for n, (pid, url) in enumerate(sorted(links.items(), key=lambda kv: int(kv[0])), 1):
        try:
            item = parse(get(url), url)
        except Exception as e:  # noqa: BLE001
            item = None
            print(f"[{n}/{len(links)}] {pid}: ошибка {e}")
        if item:
            products[pid] = item
        else:
            failed += 1
            if pid in old:  # страница временно не открылась — оставляем прошлую цену
                products[pid] = old[pid]
        time.sleep(DELAY)

    print(f"готово: {len(products)} товаров, не удалось прочитать: {failed}")
    if not products or len(products) < len(old) // 2:
        print("слишком мало товаров по сравнению с прошлым разом — не перезаписываю prices.json")
        return 1
    data = {"updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "products": products}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
