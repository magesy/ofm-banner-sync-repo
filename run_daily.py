"""Daily job: scrape ofm.co.th banners (guest) and post each page to the n8n webhook.

  python run_daily.py                # home + all top-level categories
  python run_daily.py --only home    # or: --only home,กระดาษ
  python run_daily.py --dry-run      # scrape only, print counts, don't post

n8n then upserts to Braze catalog `web_banners` and prunes banners that left the page.
Schedule this with Windows Task Scheduler (or any always-on host) once a day.
"""
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import requests
from playwright.sync_api import sync_playwright

import scrape_banners as sb
import scrape_blog as sbl
import scrape_coupons as sc
import sync_to_braze as sbz

WEBHOOK = "https://wf-automate.ofm.co.th/webhook/web-banners-sync"
TOKEN_FILE = Path(r"H:\My Drive\OFM - Mage\API-Key\web-banners-webhook-token.txt")


def get_token():
    """Webhook token: env WEBHOOK_TOKEN, else the API-Key folder on the PC (only needed when posting)."""
    return os.environ.get("WEBHOOK_TOKEN") or TOKEN_FILE.read_text().strip()
HOME = "https://www.ofm.co.th/"
PROMOS = "https://www.ofm.co.th/promotions/"
# Static landing pages: one banner each, no link on the image -> use the page itself as link_url
EXTRA_PAGES = [
    ("https://www.ofm.co.th/activity/promotion-crm-inactive-company", 12, "crm-inactive-company"),
    ("https://www.ofm.co.th/activity/promotion-crm-expired-company", 12, "crm-expired-company"),
]


def category_urls():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, channel="chrome")
        pg = b.new_context(locale="th-TH").new_page()
        pg.goto(HOME, wait_until="domcontentloaded", timeout=60000)
        pg.wait_for_timeout(4000)
        hrefs = pg.evaluate("() => [...new Set([...document.querySelectorAll('a')].map(a => a.href))]")
        b.close()
    out = []
    for h in hrefs:
        if "/category/" in h and h.count("/category/") == 1 and h.rstrip("/").count("/") == 4:
            out.append(h)
    return list(dict.fromkeys(out))


def main():
    args = sys.argv[1:]
    dry = "--dry-run" in args
    out_file = args[args.index("--out") + 1] if "--out" in args else None  # write JSON instead of posting
    collected, old_pages = {}, {}
    if out_file:
        try:
            old_pages = {p["label"]: p for p in json.loads(Path(out_file).read_text(encoding="utf-8"))["pages"]}
        except Exception:
            old_pages = {}
    token = None if (dry or out_file) else get_token()
    only = None
    if "--only" in args:
        only = set(args[args.index("--only") + 1].split(","))
    pages = [(HOME, 26, "home"), (PROMOS, 0, "promotions")] + EXTRA_PAGES + [(u, 14, unquote(u.rsplit("/", 1)[1])) for u in category_urls()]
    if only:
        pages = [x for x in pages if x[2] in only]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000")
    failed = 0
    for url, poll, label in pages:
        sb.POLL_SECONDS = poll
        try:
            if label == "promotions":
                items, rep = sb.scrape_promotions(url)
                print("promotions report:", rep)
            else:
                items = sb.scrape(url)
        except Exception as e:  # keep going; a failed page must not wipe anything
            print(label, "SCRAPE FAILED", type(e).__name__, e)
            failed += 1
            if label in old_pages:  # keep yesterday's data so nothing gets pruned by mistake
                collected[label] = old_pages[label]
            continue
        if (url, poll, label) in EXTRA_PAGES:
            for it in items:
                it["link_url"] = it["link_url"] or url
        if not items:
            print(label, "0 banners -> not posted")
            continue
        payload = {"page": unquote(items[0]["page"]),
                   "items": [sbz.to_catalog_item(x, now) for x in items]}
        if dry:
            print(label, len(items), "banners (dry-run)")
            continue
        if out_file:
            collected[label] = {"label": label, **payload}
            print(label, len(items), "banners -> collected")
            continue
        for attempt in range(1, 5):  # the n8n edge sometimes answers 503 on the first call
            r = requests.post(WEBHOOK, json=payload, headers={"X-Banner-Token": token}, timeout=60)
            if r.status_code < 500:
                break
            time.sleep(5 * attempt)
        print(label, len(items), "banners ->", r.status_code, f"(attempt {attempt})")
        failed += r.status_code >= 300
        time.sleep(1)
    if out_file and (not only or "coupons-platform" in only):
        coupons_file = Path(out_file).with_name("coupons.json")
        try:
            old_c = json.loads(coupons_file.read_text(encoding="utf-8")).get("coupons", [])
        except Exception:
            old_c = []
        try:
            coupons = sc.scrape_coupons("Platform")
        except Exception as e:
            print("coupons-platform SCRAPE FAILED", type(e).__name__, e)
            coupons, failed = [], failed + 1
        if not coupons:  # empty = maybe a failed load: keep yesterday's coupons rather than wipe them
            print("coupons-platform 0 coupons -> keeping previous file content")
            coupons = old_c
        else:
            print("coupons-platform", len(coupons), "coupons -> collected")
        coupons_file.parent.mkdir(parents=True, exist_ok=True)
        coupons_file.write_text(json.dumps({"generated_at": now, "coupons": coupons},
                                           ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    if out_file and (not only or "blog" in only):
        blog_file = Path(out_file).with_name("blog.json")
        try:
            old_b = json.loads(blog_file.read_text(encoding="utf-8")).get("posts", [])
        except Exception:
            old_b = []
        try:
            posts = sbl.scrape_blog(3, now)
        except Exception as e:
            print("blog SCRAPE FAILED", type(e).__name__, e)
            posts, failed = [], failed + 1
        if len(posts) < 3:  # fewer than 3 = maybe a failed load: keep the previous file content
            print("blog", len(posts), "posts -> keeping previous file content")
            posts = old_b
        else:
            print("blog", len(posts), "posts -> collected")
        blog_file.parent.mkdir(parents=True, exist_ok=True)
        blog_file.write_text(json.dumps({"generated_at": now, "posts": posts},
                                        ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    if out_file:
        if only:  # partial run: keep the other pages from the existing file
            for k, v in old_pages.items():
                collected.setdefault(k, v)
        Path(out_file).parent.mkdir(parents=True, exist_ok=True)
        Path(out_file).write_text(json.dumps(
            {"generated_at": now, "pages": list(collected.values())}, ensure_ascii=False, indent=1, sort_keys=True),
            encoding="utf-8")
        print("wrote", out_file, "pages:", len(collected), "banners:", sum(len(v["items"]) for v in collected.values()))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
