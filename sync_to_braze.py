"""Sync scraped banners into the Braze catalog `web_banners`.

Usage:
  python sync_to_braze.py create-catalog          # one-off
  python sync_to_braze.py sync home.json [cat.json ...] [--dry-run]

Key is read from the shared API-Key folder at runtime and never printed.
Each input file = one page's full banner set; items of that page that are no
longer on the page get deleted (prune), so expired banners disappear.
"""
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import requests

CATALOG = "web_banners"
BASE = "https://rest.iad-07.braze.com"
KEY_FILE = Path(r"H:\My Drive\OFM - Mage\API-Key\braze-new-key.txt")

FIELDS = [
    {"name": "id", "type": "string"},
    {"name": "page", "type": "string"},          # "/" or "/category/<decoded name>"
    {"name": "placement", "type": "string"},     # Hero_Banner, Slide_Banner, Category_Main ...
    {"name": "position", "type": "number"},
    {"name": "image_url", "type": "string"},
    {"name": "link_url", "type": "string"},
    {"name": "category", "type": "string"},      # code derived from link prefix (paper, cleaning ...)
    {"name": "campaign_name", "type": "string"},
    {"name": "start_date", "type": "time"},
    {"name": "end_date", "type": "time"},
    {"name": "updated_at", "type": "time"},
]


def key():
    t = KEY_FILE.read_text()
    return re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", t)[-1]


def hdr():
    return {"Authorization": f"Bearer {key()}", "Content-Type": "application/json"}


def item_id(it):
    if it.get("id"):  # stable id supplied by the scraper (e.g. promo_<hash>)
        return it["id"]
    page = it["page"]
    slug = "home" if page == "/" else "p" + hashlib.md5(unquote(page).encode("utf8")).hexdigest()[:8]
    return f"{slug}_{it['placement']}_{it['position']}".lower()


def iso(d, end=False):
    return f"{d}T{'23:59:59' if end else '00:00:00'}.000" if d else None


def to_catalog_item(it, now):
    out = {
        "id": item_id(it),
        "page": unquote(it["page"]),
        "placement": it["placement"],
        "position": it["position"],
        "image_url": it["image_url"],
        "link_url": it["link_url"] or "",
        "category": it["category"] or "",
        "campaign_name": it["campaign_name"] or "",
        "updated_at": now,
    }
    if it.get("start_date"):
        out["start_date"] = iso(it["start_date"])
    if it.get("end_date"):
        out["end_date"] = iso(it["end_date"], end=True)
    return out


def create_catalog():
    r = requests.post(f"{BASE}/catalogs", headers=hdr(), timeout=30, json={"catalogs": [{
        "name": CATALOG,
        "description": "Central banner pool scraped daily from ofm.co.th (home, category pages)",
        "fields": FIELDS}]})
    print(r.status_code, r.text[:400])


def existing_ids(page):
    ids, cursor = [], None
    while True:
        r = requests.get(f"{BASE}/catalogs/{CATALOG}/items", headers=hdr(), timeout=30,
                         params={"cursor": cursor} if cursor else None)
        r.raise_for_status()
        for i in r.json().get("items", []):
            if i.get("page") == page:
                ids.append(i["id"])
        m = re.search(r"cursor=([^>;& ]+)", r.headers.get("Link", ""))
        cursor = m.group(1) if m else None
        if not cursor:
            return ids


def sync(files, dry=False):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000")
    for f in files:
        data = json.loads(Path(f).read_text(encoding="utf8"))
        if not data:
            print(f, "no banners scraped -> skip (never wipe the catalog on an empty scrape)")
            continue
        items = [to_catalog_item(x, now) for x in data]
        page = items[0]["page"]
        stale = [i for i in existing_ids(page) if i not in {x["id"] for x in items}] if not dry else []
        print(f"{f}: page={page} upsert={len(items)} prune={len(stale)}")
        if dry:
            print(json.dumps(items[:2], ensure_ascii=False, indent=1))
            continue
        for i in range(0, len(items), 50):
            r = requests.put(f"{BASE}/catalogs/{CATALOG}/items", headers=hdr(), timeout=60,
                             json={"items": items[i:i + 50]})
            print(" PUT", r.status_code, r.text[:300])
        if stale:
            r = requests.delete(f"{BASE}/catalogs/{CATALOG}/items", headers=hdr(), timeout=60,
                                json={"items": [{"id": s} for s in stale]})
            print(" DELETE", r.status_code, r.text[:300])


if __name__ == "__main__":
    a = sys.argv[1:]
    if a and a[0] == "create-catalog":
        create_catalog()
    elif a and a[0] == "sync":
        sync([x for x in a[1:] if not x.startswith("--")], dry="--dry-run" in a)
    else:
        print(__doc__)
