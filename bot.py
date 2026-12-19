#!/usr/bin/env python3
"""Post new myboardgames.ir products and articles to a Telegram channel.

Runs on a schedule (GitHub Actions). Remembers what it already posted in state.json.
Needs env: BOT_TOKEN (secret), CHANNEL (e.g. @myboardgamesnews), SITE_URL.
Optional: BACKFILL=1 to also post existing items on the very first run,
MAX_PER_RUN (default 5), DRY_RUN=1 to print instead of sending.
"""
import html
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SITE = os.environ.get("SITE_URL", "https://myboardgames.ir").rstrip("/")
CHANNEL = os.environ.get("CHANNEL", "@myboardgamesnews")
TOKEN = os.environ.get("BOT_TOKEN", "")
BACKFILL = os.environ.get("BACKFILL", "0") == "1"
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "5"))
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"
BACKLOG_PER_RUN = int(os.environ.get("BACKLOG_PER_RUN", "1"))
BUILD_BACKLOG = os.environ.get("BUILD_BACKLOG", "0") == "1"
FORCE_ONE = os.environ.get("FORCE_ONE", "0") == "1"
INCLUDE_OOS = os.environ.get("BACKLOG_INCLUDE_OOS", "0") == "1"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def get_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.loads(r.read().decode("utf-8"))


def clean(text, limit):
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    text = re.sub(r"\[[^\]]*\]", " ", text)          # shortcodes / [...]
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0] + "…"
    return text


def fmt_price(p):
    prices = p.get("prices") or {}
    raw = prices.get("price")
    if not raw:
        return ""
    minor = int(prices.get("currency_minor_unit") or 0)
    value = int(raw) / (10 ** minor) if minor else int(raw)
    code = (prices.get("currency_code") or "").upper()
    unit = {"IRT": "تومان", "IRR": "ریال", "IRHT": "هزار تومان"}.get(
        code, (prices.get("currency_suffix") or prices.get("currency_symbol") or code).strip())
    num = f"{int(value):,}".translate(FA_DIGITS).replace(",", "٬")
    regular = prices.get("regular_price")
    out = f"💰 قیمت: {num} {unit}"
    if regular and raw and int(regular) > int(raw):
        r = int(regular) / (10 ** minor) if minor else int(regular)
        pct = round(100 * (int(regular) - int(raw)) / int(regular))
        out = f"🔥 {str(pct).translate(FA_DIGITS)}٪ تخفیف\n💰 قیمت: <s>{f'{int(r):,}'.translate(FA_DIGITS).replace(',', '٬')}</s> ← {num} {unit}"
    return out


# ---------- sources ----------

def fetch_products():
    for path in ("/wp-json/wc/store/v1/products", "/wp-json/wc/store/products"):
        try:
            return get_json(f"{SITE}{path}?per_page=20&orderby=date&order=desc")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
    return []


def fetch_posts():
    return get_json(f"{SITE}/wp-json/wp/v2/posts?per_page=10&_embed=1")


SPEC_RULES = [  # (keywords, emoji, label)
    (("تعداد بازیکن",), "👥", "تعداد بازیکن"),
    (("مدت", "زمان بازی"), "⏱", "زمان بازی"),
    (("سن", "رده سنی"), "🧒", "رده سنی"),
    (("سختی", "پیچیدگی"), "🧠", "سختی"),
    (("طراح",), "✍️", "طراح"),
]


def first_paragraph(html_text):
    for m in re.finditer(r"<p[^>]*>(.*?)</p>", html_text or "", re.S):
        t = clean(m.group(1), 10_000)
        if len(t) > 30:
            return t
    return clean(html_text, 10_000)


def sentences(text, limit):
    """Cut text at a sentence end close to limit."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for mark in ("! ", ". ", "؟ ", "! ", "!", ".", "؟"):
        i = cut.rfind(mark)
        if i > limit * 0.4:
            return cut[: i + 1].strip()
    return cut.rsplit(" ", 1)[0] + "…"


def extract_specs(*html_parts):
    specs = {}
    for part in html_parts:
        for li in re.findall(r"<li[^>]*>(.*?)</li>", part or "", re.S):
            t = clean(li, 300)
            if ":" not in t:
                continue
            key, val = [x.strip() for x in t.split(":", 1)]
            for kws, emoji, label in SPEC_RULES:
                if label not in specs and any(k in key for k in kws) and val:
                    specs[label] = (emoji, val[:80])
    return [specs[l] + (l,) for _, _, l in SPEC_RULES if l in specs]


def product_message(p):
    name = html.unescape(p.get("name", ""))
    short_html = p.get("short_description") or ""
    long_html = p.get("description") or ""
    hook = first_paragraph(short_html) if short_html else ""
    if not hook:
        hook = first_paragraph(long_html)
    hook = sentences(hook, 260)
    specs = extract_specs(short_html, long_html)

    lines = [f"🎲 <b>{html.escape(name)}</b>", ""]
    if hook:
        lines += [f"✨ {html.escape(hook)}", ""]
    if specs:
        lines += [f"{e} {html.escape(l)}: {html.escape(v)}" for e, v, l in specs] + [""]
    price = fmt_price(p)
    if price:
        lines.append(price)
    if p.get("is_in_stock") is False:
        lines.append("⛔️ فعلاً ناموجود")
    elif price:
        lines.append("✅ موجود در مای بردگیمز")
    tags = ["#بازی_فکری"] + ["#" + re.sub(r"\s+", "_", html.unescape(c.get("name", "")))
                             for c in (p.get("categories") or [])[:2]]
    lines += ["", " ".join(dict.fromkeys(tags)), f"🆔 {html.escape(CHANNEL)}"]
    img = (p.get("images") or [{}])[0].get("src")
    return "\n".join(lines)[:1024], img, "🛒 خرید از مای بردگیمز", p.get("permalink")


SKIP_HEADINGS = ("سؤالات متداول", "سوالات متداول", "جمع‌بندی", "جمع بندی", "منابع", "نتیجه")


def post_message(a):
    title = clean(a.get("title", {}).get("rendered"), 200)
    content = a.get("content", {}).get("rendered") or ""
    teaser = first_paragraph(content) or clean(a.get("excerpt", {}).get("rendered"), 400)
    heads = []
    for h in re.findall(r"<h[23][^>]*>(.*?)</h[23]>", content, re.S):
        t = clean(h, 70)
        if t and not any(s in t for s in SKIP_HEADINGS) and t not in heads:
            heads.append(t)
    heads = heads[:4]

    def build(teaser_len):
        lines = [f"📰 <b>{html.escape(title)}</b>", ""]
        if teaser:
            lines += [f"💬 {html.escape(sentences(teaser, teaser_len))}", ""]
        if heads:
            lines.append("📌 <b>در این مقاله می‌خوانید:</b>")
            lines += [f"🔹 {html.escape(h)}" for h in heads]
            lines.append("")
        lines += ["👇 ادامه‌ی مطلب را در سایت بخوانید", "", f"🆔 {html.escape(CHANNEL)}"]
        return "\n".join(lines)

    text = build(320)
    for n in (350, 250, 150):
        if len(text) <= 1024:
            break
        text = build(n)

    img = None
    media = (a.get("_embedded") or {}).get("wp:featuredmedia") or []
    if media and isinstance(media[0], dict):
        img = media[0].get("source_url")
    if not img:
        img = a.get("jetpack_featured_media_url") or None
    if not img:
        og = (a.get("yoast_head_json") or {}).get("og_image") or []
        img = og[0].get("url") if og else None
    return text[:1024], img, "📖 مطالعه‌ی کامل مقاله", a.get("link")


# ---------- telegram ----------

def tg(method, data):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        res = json.loads(e.read().decode() or "{}")
        if res.get("error_code") == 429:
            time.sleep(int(res.get("parameters", {}).get("retry_after", 5)) + 1)
            return tg(method, data)
        return res


def send_photo_upload(img, text, markup):
    """Download the image here and upload it, for when Telegram can't fetch the URL."""
    try:
        parts = urllib.parse.urlsplit(img)
        safe = urllib.parse.urlunsplit(parts._replace(path=urllib.parse.quote(parts.path, safe="/%")))
        req = urllib.request.Request(safe, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            data, ctype = r.read(), r.headers.get_content_type() or "image/jpeg"
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "description": f"download failed: {e}"}
    boundary = "----mbg" + str(random.randint(10**9, 10**10))
    body = b""
    for k, v in {"chat_id": CHANNEL, "caption": text[:1024], "parse_mode": "HTML",
                 "reply_markup": markup}.items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'
                 f"{v}\r\n").encode()
    ext = {"image/png": "png", "image/webp": "webp"}.get(ctype, "jpg")
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; '
             f'filename="photo.{ext}"\r\nContent-Type: {ctype}\r\n\r\n').encode()
    body += data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendPhoto", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return json.loads(e.read().decode() or "{}")


def send(text, img, btn_text, link):
    markup = json.dumps({"inline_keyboard": [[{"text": btn_text, "url": link}]]})
    if DRY_RUN:
        print("---- DRY RUN ----\n", img, "\n", text, "\n[", btn_text, "→", link, "]")
        return True
    if img:
        res = tg("sendPhoto", {"chat_id": CHANNEL, "photo": img, "caption": text[:1024],
                               "parse_mode": "HTML", "reply_markup": markup})
        if res.get("ok"):
            return True
        print("sendPhoto by URL failed:", res.get("description"), "| uploading file instead")
        res = send_photo_upload(img, text, markup)
        if res.get("ok"):
            return True
        print("sendPhoto upload failed, falling back to text:", res.get("description"))
    res = tg("sendMessage", {"chat_id": CHANNEL, "text": text, "parse_mode": "HTML",
                             "reply_markup": markup, "disable_web_page_preview": "false"})
    if not res.get("ok"):
        print("sendMessage failed:", res.get("description"))
    return bool(res.get("ok"))


# ---------- main ----------

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return None


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def is_test_product(p):
    name = html.unescape(p.get("name", ""))
    sku = (p.get("sku") or "").upper()
    price = int((p.get("prices") or {}).get("price") or 0)
    return "تست" in name or "TEST" in sku or price < 10000


def fetch_all(path):
    items, page = [], 1
    while True:
        sep = "&" if "?" in path else "?"
        batch = get_json(f"{SITE}{path}{sep}per_page=100&page={page}")
        if not batch:
            return items
        items += batch
        if len(batch) < 100:
            return items
        page += 1


def build_backlog(state):
    """Queue every product (shuffled) with articles dropped in at random spots."""
    done_p, done_a = set(state.get("posted_products", [])), set(state.get("posted_posts", []))
    prods = [p["id"] for p in fetch_all("/wp-json/wc/store/v1/products?orderby=date&order=desc")
             if p["id"] not in done_p and not is_test_product(p)
             and (INCLUDE_OOS or p.get("is_in_stock") is not False)]
    posts = [a["id"] for a in fetch_all("/wp-json/wp/v2/posts?_fields=id") if a["id"] not in done_a]
    random.shuffle(prods)
    queue = [["products", i] for i in prods]
    for a in posts:
        queue.insert(random.randint(0, len(queue)), ["posts", a])
    state["backlog"] = queue
    print(f"Backlog built: {len(prods)} products + {len(posts)} articles = {len(queue)} posts.")


def tehran_hour():
    return (time.gmtime().tm_hour * 60 + time.gmtime().tm_min + 210) // 60 % 24


def post_backlog(state, budget):
    sent = 0
    while state.get("backlog") and sent < budget:
        kind, item_id = state["backlog"][0]
        try:
            if kind == "products":
                item = get_json(f"{SITE}/wp-json/wc/store/v1/products/{item_id}")
                ok_item = INCLUDE_OOS or item.get("is_in_stock") is not False
                msg = product_message(item) if ok_item else None
            else:
                item = get_json(f"{SITE}/wp-json/wp/v2/posts/{item_id}?_embed=1")
                msg = post_message(item)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            msg = None
        state["backlog"].pop(0)
        if msg and msg[3] and send(*msg):
            state.setdefault("posted_" + kind, []).append(item_id)
            if item_id not in state[kind]:
                state[kind].append(item_id)
            sent += 1
            time.sleep(3)
        save_state(state)
    return sent


def main():
    if not TOKEN and not DRY_RUN:
        sys.exit("BOT_TOKEN secret is missing.")
    state = load_state()
    first_run = state is None
    state = state or {"products": [], "posts": []}

    if BUILD_BACKLOG:
        build_backlog(state)
        save_state(state)
        return

    try:
        products = fetch_products()
        posts = fetch_posts()
    except Exception as e:  # noqa: BLE001
        sys.exit(f"Could not reach {SITE}: {e!r}. The site may block servers outside Iran.")

    queue = []
    for p in products:
        if p.get("id") not in state["products"] and not is_test_product(p):
            queue.append(("products", p["id"], product_message(p)))
    for a in posts:
        if a.get("id") not in state["posts"]:
            queue.append(("posts", a["id"], post_message(a)))

    if first_run and not BACKFILL:
        for kind, item_id, _ in queue:
            state[kind].append(item_id)
        save_state(state)
        print(f"First run: remembered {len(queue)} existing items without posting them.")
        return

    queue.reverse()  # oldest first, so the channel reads in order
    sent = 0
    for kind, item_id, (text, img, btn, link) in queue:
        if sent >= MAX_PER_RUN:
            break
        if not link:
            continue
        if send(text, img, btn, link):
            state[kind].append(item_id)
            state.setdefault("posted_" + kind, []).append(item_id)
            state["backlog"] = [b for b in state.get("backlog", []) if b != [kind, item_id]]
            sent += 1
            save_state(state)
            time.sleep(3)
    print(f"New items posted: {sent}.")

    if sent == 0 and state.get("backlog") and (FORCE_ONE or 9 <= tehran_hour() < 23):
        n = post_backlog(state, BACKLOG_PER_RUN)
        print(f"Backlog posted: {n}; {len(state['backlog'])} left.")


if __name__ == "__main__":
    main()
