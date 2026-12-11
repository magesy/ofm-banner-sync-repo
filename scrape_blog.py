"""Latest blog posts from https://www.ofm.co.th/blog/ (WordPress RSS feed, no browser needed).

Returns Braze-catalog-ready items for catalog `web_blog`: the N newest posts under FIXED ids
blog_latest_1 .. blog_latest_N (1 = newest), so a Liquid template can always ask for
{% catalog_items web_blog blog_latest_1 %} and never needs pruning (the 3 ids are just overwritten).
"""
import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

import requests

FEED = "https://www.ofm.co.th/blog/feed/"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ofm-banner-sync)"}
CATALOG = "web_blog"
BLOG_FIELDS = [("id", "string"), ("position", "number"), ("title", "string"), ("url", "string"),
               ("thumbnail_url", "string"), ("published_at", "time"), ("updated_at", "time")]
NS = {"content": "http://purl.org/rss/1.0/modules/content/"}


def _og_image(url):
    try:
        html = requests.get(url, headers=HEADERS, timeout=30).text
    except Exception:
        return None
    m = (re.search(r'property="og:image"\s+content="([^"]+)"', html)
         or re.search(r'content="([^"]+)"\s+property="og:image"', html))
    return m.group(1) if m else None


def scrape_blog(n=3, now_iso=None):
    r = requests.get(FEED, headers=HEADERS, timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    posts = []
    for it in root.iterfind("./channel/item"):
        link = (it.findtext("link") or "").strip()
        title = (it.findtext("title") or "").strip()
        pub = parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc)
        body = it.findtext("content:encoded", namespaces=NS) or ""
        m = re.search(r'<img[^>]+src="([^"]+)"', body)
        fallback = re.sub(r"-\d+x\d+(\.\w+)$", r"\1", m.group(1)) if m else None
        if link and title:
            posts.append((pub, title, link, fallback))
    posts.sort(key=lambda p: p[0], reverse=True)
    items = []
    for i, (pub, title, link, fallback) in enumerate(posts[:n], 1):
        items.append({"id": f"blog_latest_{i}", "position": i, "title": title, "url": link,
                      "thumbnail_url": _og_image(link) or fallback or "",
                      "published_at": pub.strftime("%Y-%m-%dT%H:%M:%S.000"),
                      "updated_at": now_iso})
    return items


if __name__ == "__main__":
    import json
    print(json.dumps(scrape_blog(3, "2026-01-01T00:00:00.000"), ensure_ascii=False, indent=1))
