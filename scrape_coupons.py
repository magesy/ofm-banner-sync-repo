"""Scrape coupons from https://www.ofm.co.th/discount-coupon?coupon=<Group> (guest, headless Chrome).

Each coupon card gives: title ("ส่วนลด ฿350"), minimum spend, valid-until date, coupon code.
Clicking "เงื่อนไข >>" opens the terms, which also give the start date and the full terms text.
Returns Braze-catalog-ready items (see COUPON_FIELDS) for catalog `web_coupons`.
"""
import re
import sys
from datetime import datetime, timezone

from playwright.sync_api import sync_playwright

BASE = "https://www.ofm.co.th/discount-coupon?coupon="
TZ = "+07:00"  # Thai dates on the site are Bangkok time

MONTHS = {  # Thai month names (full and short) -> number
    "มกราคม": 1, "กุมภาพันธ์": 2, "มีนาคม": 3, "เมษายน": 4, "พฤษภาคม": 5, "มิถุนายน": 6,
    "กรกฎาคม": 7, "สิงหาคม": 8, "กันยายน": 9, "ตุลาคม": 10, "พฤศจิกายน": 11, "ธันวาคม": 12,
    "ม.ค.": 1, "ก.พ.": 2, "มี.ค.": 3, "เม.ย.": 4, "พ.ค.": 5, "มิ.ย.": 6,
    "ก.ค.": 7, "ส.ค.": 8, "ก.ย.": 9, "ต.ค.": 10, "พ.ย.": 11, "ธ.ค.": 12,
}
MONTH_RE = "|".join(re.escape(m) for m in sorted(MONTHS, key=len, reverse=True))
DATE_RE = re.compile(rf"(\d{{1,2}})\s*({MONTH_RE})\s*(\d{{4}})")

# Catalog fields (type) for web_coupons
COUPON_FIELDS = [
    ("id", "string"), ("coupon_group", "string"), ("title", "string"), ("code", "string"),
    ("discount_amount", "number"), ("min_spend", "number"),
    ("valid_from", "time"), ("valid_until", "time"),
    ("terms_text", "string"), ("source_url", "string"), ("updated_at", "time"),
]


def thai_date(text, end_of_day):
    """'31 ธ.ค. 2569' -> '2026-12-31T23:59:59.000+07:00' (Buddhist year -> Gregorian)."""
    m = DATE_RE.search(text or "")
    if not m:
        return None
    d, mon, y = int(m.group(1)), MONTHS[m.group(2)], int(m.group(3))
    if y > 2400:
        y -= 543
    return f"{y:04d}-{mon:02d}-{d:02d}T{'23:59:59' if end_of_day else '00:00:00'}.000{TZ}"


def num(text):
    m = re.search(r"([\d,]+(?:\.\d+)?)", text or "")
    return float(m.group(1).replace(",", "")) if m else None


def scrape_coupons(group="Platform", poll_seconds=20):
    url = BASE + group
    items = []
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, channel="chrome")
        pg = b.new_context(locale="th-TH", viewport={"width": 1400, "height": 1000}).new_page()
        pg.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            pg.wait_for_selector(".coupon-title", timeout=poll_seconds * 1000)
        except Exception:
            b.close()
            return items  # no coupons (or page not loaded) -> caller decides
        pg.wait_for_timeout(1500)
        info = pg.evaluate("() => (document.body.innerText.match(/(\\d+)-(\\d+) จาก (\\d+) รายการ/)||[])")
        if info and int(info[2]) < int(info[3]):
            print(f"coupons-{group}: WARNING page shows {info[2]} of {info[3]} coupons; pagination not handled", file=sys.stderr)
        cards = pg.evaluate("""() => [...document.querySelectorAll('.coupon-title')].map(t => {
            const card = t.closest('.media-body');
            const bold = card.querySelector('.fw-bold'), sec = card.querySelector('.text-secondary');
            const inp = card.querySelector('input[readonly]');
            return { title: t.innerText.trim(), min: bold ? bold.innerText.trim() : '',
                     until: sec ? sec.innerText.trim() : '', code: inp ? inp.value.trim() : '' };
        })""")
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000")
        for i, c in enumerate(cards):
            if not c["code"]:
                continue
            terms, valid_from = "", None
            try:  # terms modal: diff the page text before/after clicking "เงื่อนไข >>"
                before = set(pg.evaluate("() => document.body.innerText").split("\n"))
                pg.locator(".coupon-link").nth(i).click()
                pg.wait_for_timeout(1500)
                after = pg.evaluate("() => document.body.innerText").split("\n")
                added = [l.replace("\xa0", " ").strip() for l in after if l not in before and l.strip()]
                terms = "\n".join(added)[:4500]
                m = re.search(rf"ตั้งแต่วันที่\s*({DATE_RE.pattern})", terms)
                valid_from = thai_date(m.group(1), False) if m else None
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(500)
            except Exception as e:
                print(f"coupon {c['code']}: terms not read ({type(e).__name__})", file=sys.stderr)
            items.append({
                "id": f"coupon_{group.lower()}_{re.sub(r'[^a-z0-9]+', '_', c['code'].lower()).strip('_')}",
                "coupon_group": group,
                "title": c["title"],
                "code": c["code"],
                "discount_amount": num(c["title"].replace("฿", " ")),
                "min_spend": num(c["min"]),
                "valid_from": valid_from,
                "valid_until": thai_date(c["until"], True),
                "terms_text": terms,
                "source_url": url,
                "updated_at": now,
            })
        b.close()
    return items


if __name__ == "__main__":
    import json
    out = scrape_coupons(sys.argv[1] if len(sys.argv) > 1 else "Platform")
    print(json.dumps(out, ensure_ascii=False, indent=1)[:3000])
