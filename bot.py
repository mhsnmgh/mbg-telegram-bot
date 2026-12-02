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
        out = f"💰 قیمت: <s>{f'{int(r):,}'.translate(FA_DIGITS).replace(',', '٬')}</s> ← {num} {unit}"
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


def product_message(p):
    name = html.unescape(p.get("name", ""))
    desc = clean(p.get("short_description") or p.get("description"), 350)
    lines = [f"🎲 <b>{html.escape(name)}</b>", ""]
    if desc:
        lines += [html.escape(desc), ""]
    price = fmt_price(p)
    if price:
        lines.append(price)
    if p.get("is_in_stock") is False:
        lines.append("⛔️ ناموجود")
    lines += ["", f"🆔 {html.escape(CHANNEL)}"]
    img = (p.get("images") or [{}])[0].get("src")
    return "\n".join(lines), img, "🛒 خرید از سایت", p.get("permalink")


def post_message(a):
    title = clean(a.get("title", {}).get("rendered"), 200)
    excerpt = clean(a.get("excerpt", {}).get("rendered"), 400)
    lines = [f"📰 <b>{html.escape(title)}</b>", ""]
    if excerpt:
        lines += [html.escape(excerpt), ""]
    lines.append(f"🆔 {html.escape(CHANNEL)}")
    img = None
    media = (a.get("_embedded") or {}).get("wp:featuredmedia") or []
    if media and isinstance(media[0], dict):
        img = media[0].get("source_url")
    if not img:
        img = a.get("jetpack_featured_media_url") or None
    if not img:
        og = (a.get("yoast_head_json") or {}).get("og_image") or []
        img = og[0].get("url") if og else None
    return "\n".join(lines), img, "📖 مشاهده کامل", a.get("link")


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
        print("sendPhoto failed, falling back to text:", res.get("description"))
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


def main():
    if not TOKEN and not DRY_RUN:
        sys.exit("BOT_TOKEN secret is missing.")
    state = load_state()
    first_run = state is None
    state = state or {"products": [], "posts": []}

    try:
        products = fetch_products()
        posts = fetch_posts()
    except Exception as e:  # noqa: BLE001
        sys.exit(f"Could not reach {SITE}: {e!r}. The site may block servers outside Iran.")

    queue = []
    for p in products:
        if p.get("id") not in state["products"]:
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
            sent += 1
            save_state(state)
            time.sleep(3)
    print(f"Posted {sent} item(s); {len(queue) - sent} left for next runs.")


if __name__ == "__main__":
    main()
