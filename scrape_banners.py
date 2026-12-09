"""Scrape OFM banners from a page as a guest (no login, no token).

Merges two sources by image filename:
  - dataLayer `promoViewed`  -> placement (creative) + position + campaign name
  - DOM <a><img>              -> destination link

Usage: python scrape_banners.py [url] > out.json
"""
import json
import re
import sys
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

CDN = "ofm-cdn0.ofm.co.th/banner/"
DATE_RE = re.compile(r"(\d{2})/(\d{2})/(\d{2})_(\d{2})/(\d{2})/(\d{2})")  # 01/12/26_31/12/26

# URL prefix -> category code (from observed /promotions/<prefix>-... paths)
PREFIX = {"os": "office-supplies", "cl": "cleaning", "it": "it", "hw": "home-wellness",
          "fn": "furniture", "fs": "flash-sale", "pp": "paper", "pi": "printer-ink",
          "ft": "festival", "in": "industrial", "ofm": "ofm"}


POLL_SECONDS = 26


def clean(u):
    return (u or "").split("?")[0]


def category_from_link(link):
    m = re.search(r"/(?:promotions|activity)/(?:promotion-)?([a-z]+)-", link or "")
    return PREFIX.get(m.group(1), m.group(1)) if m else None


MONTHS = {m: i + 1 for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split())}
FILE_END_RE = re.compile(r"(\d{1,2})(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(\d{2})\.\w+$")


def dates_from_name(name, filename=""):
    m = DATE_RE.search(name or "")
    if not m:
        f = FILE_END_RE.search(filename or "")  # e.g. ...pp11-31dec26.jpg -> end date only
        if f:
            return None, f"20{f.group(3)}-{MONTHS[f.group(2)]:02d}-{int(f.group(1)):02d}"
        return None, None
    d1, m1, y1, d2, m2, y2 = m.groups()
    return f"20{y1}-{m1}-{d1}", f"20{y2}-{m2}-{d2}"


def scrape(url="https://www.ofm.co.th/"):
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, channel="chrome")  # use installed Chrome
        ctx = b.new_context(locale="th-TH", viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2000)
        # Carousels render each slide (and its <a>) only when it comes into view
        # (~4s/slide, hero has 5 slides), so poll the DOM and accumulate links.
        # Scroll in steps to trigger lazy-loaded sections too.
        dom = []
        for i in range(POLL_SECONDS):
            if i % 4 == 0:
                page.mouse.wheel(0, 700)
            page.wait_for_timeout(1000)
            dom += page.evaluate("""() => [...document.querySelectorAll('img')].map(i => {
                const a = i.closest('a');
                return {src: i.currentSrc||i.src||'', href: a ? a.href : null, alt: i.alt||''};
            })""")
        dl =page.evaluate("""() => (window.dataLayer||[])
            .filter(e => e.event==='promoViewed' && e.ecommerce && e.ecommerce.promoView)
            .flatMap(e => e.ecommerce.promoView.promotions)""")
        b.close()

    links = {}
    for d in dom:
        if CDN in d["src"] and d["href"]:
            links.setdefault(clean(d["src"]).split(CDN)[1], urlparse(d["href"]).path)

    if not dl:
        # Pages without `promoViewed` (e.g. /category/<name>): build from DOM.
        # Placement comes from the path/filename: banner/category/<id>/<file>.
        order, dl = {}, []
        for d in dom:
            img = clean(d["src"])
            if "/banner/" not in img or img in order:
                continue
            order[img] = len(order) + 1
            fname = img.split(CDN)[-1]
            if fname.startswith("category/"):
                creative = "Category_Main" if "main" in fname.split("/")[-1] else "Category_Banner"
            else:
                creative = "Page_Banner"
            dl.append({"id": img, "creative": creative, "position": order[img], "name": d["alt"]})

    items, seen = [], set()
    for x in dl:
        img = clean(x.get("id"))
        if CDN not in img:
            continue
        fname = img.split(CDN)[1]
        key = (x.get("creative"), fname)
        if key in seen:
            continue
        seen.add(key)
        link = links.get(fname)
        start, end = dates_from_name(x.get("name"), fname)
        items.append({
            "placement": x.get("creative"),
            "position": x.get("position"),
            "image_url": img,
            "link_url": ("https://www.ofm.co.th" + link) if link else None,
            "category": category_from_link(link),
            "campaign_name": x.get("name"),
            "start_date": start,
            "end_date": end,
            "page": urlparse(url).path or "/",
        })
    return items


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "https://www.ofm.co.th/"
    if len(sys.argv) > 2:
        POLL_SECONDS = int(sys.argv[2])
    print(json.dumps(scrape(url), ensure_ascii=False, indent=1))


# ---------------------------------------------------------------- /promotions/
def scrape_promotions(url="https://www.ofm.co.th/promotions/"):
    """Campaign head-banners listed on /promotions/ (path /campaign/<id>/<file>).

    Each card has a 'see all' link /promotions/<slug> near the image. Duplicates are
    removed by content: the CDN's HEAD response carries ETag (= file MD5), so no file
    is downloaded. Returns (items, report).
    """
    import hashlib
    from concurrent.futures import ThreadPoolExecutor

    import requests

    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, channel="chrome")
        page = b.new_context(locale="th-TH", viewport={"width": 1440, "height": 900}).new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        last, stable = -1, 0
        for _ in range(60):  # infinite scroll: stop when the count stops growing
            page.mouse.wheel(0, 1500)
            page.wait_for_timeout(700)
            n = page.evaluate("() => document.querySelectorAll('img[src*=\"/campaign/\"]').length")
            stable = stable + 1 if n == last else 0
            last = n
            if stable >= 5:
                break
        cards = page.evaluate("""() => [...document.querySelectorAll('img')]
          .filter(i => /\/campaign\//.test(i.currentSrc || i.src)).map(img => {
            let e = img, href = null;
            for (let k = 0; k < 8 && e && !href; k++, e = e.parentElement) {
              const a = e.querySelector && e.querySelector('a[href*="/promotions/"],a[href*="/activity/"]');
              if (a) href = a.getAttribute('href');
            }
            return {src: img.currentSrc || img.src, href, alt: img.alt || ''};
          })""")
        b.close()

    seen_url, rows = set(), []
    for c in cards:
        u = clean(c["src"])
        if u in seen_url:
            continue
        seen_url.add(u)
        rows.append({"url": u, "href": c["href"], "alt": c["alt"]})

    def etag(r):
        try:
            h = requests.head(r["url"], timeout=20, allow_redirects=True)
            return h.headers.get("ETag", "").strip('"') or None
        except requests.RequestException:
            return None

    with ThreadPoolExecutor(8) as ex:
        tags = list(ex.map(etag, rows))

    items, by_tag, dupes = [], {}, []
    for r, tag in zip(rows, tags):
        if tag and tag in by_tag:
            dupes.append((r["url"], by_tag[tag]))
            continue
        if tag:
            by_tag[tag] = r["url"]
        fname = r["url"].rsplit("/", 1)[-1]
        link = ("https://www.ofm.co.th" + r["href"]) if r["href"] else None
        _, end = dates_from_name("", fname)
        items.append({
            "id": "promo_" + hashlib.md5(r["url"].encode()).hexdigest()[:10],
            "placement": "Promotion_Campaign",
            "position": len(items) + 1,
            "image_url": r["url"],
            "link_url": link,
            "category": category_from_link(r["href"]),
            "campaign_name": (r["href"] or "").rsplit("/", 1)[-1] or fname,
            "start_date": None,
            "end_date": end,
            "page": "/promotions/",
        })
    report = {"cards": len(cards), "unique_urls": len(rows), "unique_content": len(items),
              "duplicate_content": len(dupes), "no_etag": tags.count(None),
              "no_link": sum(1 for i in items if not i["link_url"])}
    return items, report
