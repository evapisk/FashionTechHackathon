import os
import re
import json
import html
import base64
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from dotenv import load_dotenv
from flask import Flask, request, jsonify, Response
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials

load_dotenv()

app = Flask(__name__)

# ---- Config (from .env) -----------------------------------------------------
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
OPENAI_BASE = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip()
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "1024"))
# How many order emails to scan / how many to run through the LLM. Each LLM call
# costs OpenRouter credits, so keep this modest unless you've topped up.
# Kept low because the OpenAI free tier is ~10 requests/min: scanning 100 emails
# would either take many minutes or get rate-limited. Drafts are scanned first.
SCAN_MAX_EMAILS = int(os.getenv("SCAN_MAX_EMAILS", "15"))
# Concurrent LLM calls. Low to respect the free-tier rate limit; 429s are retried.
SCAN_CONCURRENCY = int(os.getenv("SCAN_CONCURRENCY", "3"))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "4"))
# Extraction mode: "llm" (OpenAI), "regex" (offline parser), or "auto" (LLM then
# regex fallback). Set EXTRACTOR=regex to populate with no OpenAI calls.
EXTRACTOR = os.getenv("EXTRACTOR", "auto").strip().lower()
# When 1, only scan Drafts (skip inbox) — keeps the regex parser to clean receipts.
DRAFTS_ONLY = os.getenv("DRAFTS_ONLY", "0").strip() == "1"
print(f"[config] EXTRACTOR={EXTRACTOR} DRAFTS_ONLY={DRAFTS_ONLY} "
      f"max_emails={SCAN_MAX_EMAILS}", flush=True)

# Composio (server-side Gmail access via a pre-connected account). Preferred
# over the browser's Google token because it doesn't expire mid-session.
COMPOSIO_API_KEY = os.getenv("COMPOSIO_API_KEY", "").strip()
COMPOSIO_USER_ID = os.getenv("COMPOSIO_USER_ID", "").strip()
COMPOSIO_CONNECTED_ACCOUNT_ID = os.getenv("COMPOSIO_CONNECTED_ACCOUNT_ID", "").strip()
COMPOSIO_BASE = os.getenv("COMPOSIO_BASE_URL", "https://backend.composio.dev").strip()
GMAIL_TOOL_VERSION = os.getenv("GMAIL_TOOL_VERSION", "20251111_00").strip()
# Inbox search for real orders (drafts are always scanned separately too).
# Broad on purpose: the LLM + fashion filter drop anything non-apparel.
GMAIL_QUERY = os.getenv(
    "GMAIL_QUERY",
    "category:purchases OR subject:(order OR receipt OR confirmation OR shipped) newer_than:2y",
).strip()

# Same extraction contract the TS pipeline uses (src/ingest/extract.ts).
SYSTEM_PROMPT = """You extract apparel purchases from order-confirmation emails.

Return ONLY a JSON array. Each element describes one apparel/footwear/accessory
product in the email, with exactly these keys:
  - "brand":       brand or retailer name, or null
  - "item":        the product name as written, or null
  - "category":    a short category like "top", "bottom", "dress", "outerwear",
                   "shoes", "accessory", or null
  - "color":       primary color if stated, or null
  - "price":       numeric price for that item if stated, else null
  - "image_url":   product image URL if present, else null

Rules:
- ONLY include wearable fashion: clothing, footwear, bags, and fashion
  accessories (jewelry, belts, hats, scarves, sunglasses, watches).
- EXCLUDE everything else: electronics, groceries, beauty/skincare/cosmetics,
  home goods, books, supplements, gift cards, shipping, taxes, fees.
- If the email is a shipping/delivery update, a newsletter, a promo, or has NO
  fashion products, return [].
- One array element per DISTINCT product. Never list the same product twice.
- Do not invent products or fields.
- Output the raw JSON array only - no prose, no markdown, no code fences."""


# ---- CORS -------------------------------------------------------------------
def corsify(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    return response


# ---- Email body extraction --------------------------------------------------
def _decode(part_body):
    data = part_body.get("data", "")
    if not data:
        return ""
    return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")


def _walk(payload):
    """Yield every MIME part in the message, depth-first."""
    yield payload
    for part in payload.get("parts", []) or []:
        yield from _walk(part)


def strip_html(s):
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n\s*\n+", "\n\n", s)
    return s.strip()


def get_body(payload):
    """Best-effort readable text: prefer text/plain, fall back to stripped HTML."""
    plain, htmlbody = "", ""
    for part in _walk(payload):
        mime = part.get("mimeType", "")
        if mime == "text/plain" and not plain:
            plain = _decode(part.get("body", {}))
        elif mime == "text/html" and not htmlbody:
            htmlbody = _decode(part.get("body", {}))
    if plain.strip():
        return plain.strip()
    if htmlbody.strip():
        return strip_html(htmlbody)
    return ""


# ---- Extraction: LLM (preferred) with regex fallback ------------------------
def _slice_json_array(text):
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1 or end < start:
        return None
    return text[start:end + 1]


def _retry_after_seconds(res):
    """Seconds to wait after a 429, from header or the message text."""
    hdr = res.headers.get("retry-after")
    if hdr:
        try:
            return float(hdr)
        except ValueError:
            pass
    m = re.search(r"try again in ([\d.]+)s", res.text)
    return float(m.group(1)) if m else None


def llm_extract(subject, body):
    """Ask OpenAI for a structured list of apparel items. Retries on 429 (the
    free tier is only ~10 req/min). Returns [] on persistent failure."""
    if not OPENAI_API_KEY:
        return []
    content = f"Subject: {subject}\n\nEmail body:\n\n{body[:6000]}"
    for attempt in range(LLM_MAX_RETRIES + 1):
        try:
            res = requests.post(
                f"{OPENAI_BASE}/chat/completions",
                headers={
                    "Authorization": f"Bearer {OPENAI_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": OPENAI_MODEL,
                    "max_tokens": LLM_MAX_TOKENS,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": content},
                    ],
                },
                timeout=60,
            )
            if res.status_code == 429 and attempt < LLM_MAX_RETRIES:
                wait = _retry_after_seconds(res) or (2 ** attempt)
                time.sleep(min(wait + 0.5, 30))
                continue
            if not res.ok:
                print(f"  ! OpenAI {res.status_code}: {res.text[:160]}", flush=True)
                return []
            text = res.json()["choices"][0]["message"]["content"]
            candidate = _slice_json_array(text) or text
            parsed = json.loads(candidate)
            return parsed if isinstance(parsed, list) else []
        except Exception as e:
            print("  ! LLM extract failed:", e, flush=True)
            return []
    return []


# ---- Offline regex parser (no API) ------------------------------------------
_COLORS = (
    "black", "white", "grey", "gray", "charcoal", "navy", "blue", "indigo",
    "red", "burgundy", "green", "olive", "forest", "brown", "tan", "beige",
    "cream", "ivory", "bone", "stone", "sand", "camel", "taupe", "khaki",
    "pink", "blush", "purple", "lilac", "orange", "rust", "cognac", "toffee",
    "yellow", "mustard", "gold", "silver", "teal", "maroon",
)
_CAT_KEYWORDS = [
    ("shoes", ("shoe", "boot", "sneaker", "loafer", "derby", "heel", "sandal", "trainer", "oxford", "mule")),
    ("outerwear", ("jacket", "coat", "blazer", "parka", "trench", "overcoat", "puffer", "windbreaker")),
    ("dress", ("dress", "gown")),
    ("bottom", ("jean", "pant", "chino", "trouser", "short", "skirt", "legging", "slack")),
    ("top", ("shirt", "tee", "t-shirt", "top", "blouse", "sweater", "jumper", "knit", "cardigan", "hoodie", "sweatshirt", "polo", "turtleneck", "vest")),
    ("accessory", ("belt", "hat", "cap", "beanie", "scarf", "glove", "watch", "sunglasses", "tie", "sock", "jewelry", "necklace", "bracelet", "earring")),
    ("bag", ("bag", "tote", "backpack", "purse", "clutch", "satchel", "wallet")),
]
_PRICE = re.compile(r"\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)")
_SKIP_LINE = re.compile(
    r"\b(subtotal|total|shipping|delivery|tax|vat|discount|promo|coupon|"
    r"order\s*(no|number|ref|#|date)|confirmation|tracking|estimated|qty|quantity)\b",
    re.I,
)
_QTY_PREFIX = re.compile(r"^\s*\d+\s*[x×]\s*", re.I)
_SIZE = re.compile(r"\b(?:size[:\s]*)?(XXS|XS|S|M|L|XL|XXL|XXXL|\d{1,2}(?:\.5)?)\b", re.I)


def _guess_brand(subject, body):
    # The receipt body usually opens with the brand name.
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        low = line.lower()
        if (len(line) <= 40 and not _PRICE.search(line)
                and re.match(r"^[A-Za-z0-9&'.\- ]+$", line)
                and not any(w in low for w in ("order", "receipt", "thank", "hi ", "hello", "confirm"))):
            return line.title() if line.isupper() else line
        break
    # Fallback: leading words of the subject, trimmed of noise.
    s = re.sub(r"^(your|the)\s+", "", subject.strip(), flags=re.I)
    s = re.split(r"\s*(?:—|-|:|#|\border\b|\breceipt\b|\bconfirm)", s, maxsplit=1, flags=re.I)[0]
    return s.strip() or "Unknown"


def _guess_category(name):
    low = name.lower()
    for cat, words in _CAT_KEYWORDS:
        if any(w in low for w in words):
            return cat
    return "other"


def regex_extract(subject, body):
    """Parse fashion items from a structured receipt body without any API.
    Looks for lines that contain a price and a product name."""
    brand = _guess_brand(subject, body)
    items = []
    for line in body.splitlines():
        line = line.strip()
        if not line or _SKIP_LINE.search(line):
            continue
        pm = _PRICE.search(line)
        if not pm:
            continue
        price = float(pm.group(1).replace(",", ""))
        left = line[:pm.start()]
        left = _QTY_PREFIX.sub("", left)
        segs = re.split(r"\s[-–—|•·]\s|\s{2,}|\t", left)
        name = segs[0].strip(" -–—|•·:,")
        # Pull a trailing "(Color, Size)" off the name into the detail text.
        extra = ""
        paren = re.search(r"\(([^)]*)\)\s*$", name)
        if paren:
            extra = paren.group(1)
            name = name[:paren.start()].strip(" -–—|•·:,")
        if len(name) < 2 or not re.search(r"[A-Za-z]", name):
            continue
        tail = " ".join(segs[1:]) + " " + extra
        low_all = (name + " " + tail).lower()
        color = next((c for c in _COLORS if re.search(r"\b" + c + r"\b", low_all)), None)
        sm = _SIZE.search(tail)
        size = sm.group(1) if sm else None
        items.append({
            "brand": brand, "item": name, "category": _guess_category(name),
            "color": color, "price": price, "image_url": None, "size": size,
        })
    return items


# Categories/keywords that are NOT fashion - drop these even if the LLM slips.
NON_FASHION = (
    "electronic", "grocery", "groceries", "food", "home", "kitchen", "beauty",
    "cosmetic", "skincare", "makeup", "fragrance", "book", "toy", "supplement",
    "vitamin", "pharmacy", "furniture", "gift card", "giftcard", "appliance",
    "pet", "tool", "stationery", "decor",
)


def is_fashion(raw):
    """Keep only wearable fashion items; reject junk and non-apparel."""
    name = (raw.get("item") or raw.get("name") or "").strip()
    if not name:
        return False
    haystack = (name + " " + (raw.get("category") or "")).lower()
    return not any(bad in haystack for bad in NON_FASHION)


def dedup_key(raw):
    """Identity for de-duplication: same brand+item+color = same product."""
    brand = (raw.get("brand") or "").strip().lower()
    name = (raw.get("item") or raw.get("name") or "").strip().lower()
    color = (raw.get("color") or "").strip().lower()
    name = re.sub(r"\s+", " ", name)
    return (brand, name, color)


def normalize(raw, idx, date):
    """Map an extracted item onto the shape the frontend grid renders."""
    return {
        "id": str(idx),
        "brand": raw.get("brand") or "Unknown",
        "name": raw.get("item") or raw.get("name") or "Item",
        "category": raw.get("category") or "other",
        "color": raw.get("color") or "",
        "price": raw.get("price") or 0,
        "image_url": raw.get("image_url") or "",
        "purchase_date": date[:10] if date else "",
        "size": raw.get("size") or "",
    }


# ---- Email fetching ---------------------------------------------------------
_tls = threading.local()


def _google_service(access_token):
    """One Gmail client per worker thread (httplib2 isn't thread-safe to share).
    Rebuilds if the token changed since last use."""
    if getattr(_tls, "token", None) != access_token:
        _tls.token = access_token
        _tls.service = build(
            "gmail", "v1",
            credentials=Credentials(token=access_token),
            cache_discovery=False,
        )
    return _tls.service


def _header(payload, name):
    for h in payload.get("headers", []) or []:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


PER_PAGE = 50  # Composio's GMAIL_FETCH_EMAILS hard cap per request.


def _composio_page(query, count, page_token):
    args = {"query": query, "max_results": count}
    if page_token:
        # Pass under both likely arg names; the API ignores the one it doesn't use.
        args["page_token"] = page_token
        args["pageToken"] = page_token
    res = requests.post(
        f"{COMPOSIO_BASE}/api/v3/tools/execute/GMAIL_FETCH_EMAILS",
        headers={"x-api-key": COMPOSIO_API_KEY, "Content-Type": "application/json"},
        json={
            "user_id": COMPOSIO_USER_ID,
            "connected_account_id": COMPOSIO_CONNECTED_ACCOUNT_ID,
            "version": GMAIL_TOOL_VERSION,
            "arguments": args,
        },
        timeout=90,
    )
    if not res.ok:
        print(f"  ! Composio {res.status_code}: {res.text[:200]}")
        return [], None
    data = res.json().get("data") or {}
    return (data.get("messages") or [], data.get("nextPageToken"))


def _email_from_message(m):
    gp = m.get("payload", {}) or {}
    # messageText is often raw HTML -> strip it; payload parts are cleanest.
    body = get_body(gp)
    if not body:
        mt = (m.get("messageText") or "").strip()
        body = strip_html(mt) if "<" in mt else mt
    if not body:
        body = (m.get("preview", {}) or {}).get("body", "")
    return {
        "subject": m.get("subject") or _header(gp, "Subject"),
        "date": _header(gp, "Date") or str(m.get("messageTimestamp", "")),
        "body": body,
    }


def fetch_emails_composio(query, max_results):
    """Fetch up to max_results emails, paginating past Composio's 50/page cap."""
    emails = []
    seen_ids = set()
    page_token = None
    while len(emails) < max_results:
        want = min(PER_PAGE, max_results - len(emails))
        messages, page_token = _composio_page(query, want, page_token)
        # Stop if a page returns nothing new (covers a wrong page-token arg name).
        new = [m for m in messages if m.get("messageId") not in seen_ids]
        if not new:
            break
        for m in new:
            seen_ids.add(m.get("messageId"))
            emails.append(_email_from_message(m))
        if not page_token:
            break
    return emails[:max_results]


def fetch_drafts_google(access_token, max_results):
    """Fetch DRAFT emails via the dedicated drafts API (in:drafts doesn't work
    reliably through messages.list)."""
    lister = _google_service(access_token)
    resp = lister.users().drafts().list(
        userId="me", maxResults=min(500, max_results)
    ).execute()
    drafts = resp.get("drafts", [])[:max_results]
    print(f"  drafts.list -> {len(drafts)} drafts", flush=True)

    def _one(d):
        try:
            full = _google_service(access_token).users().drafts().get(
                userId="me", id=d["id"], format="full"
            ).execute()
        except Exception as e:
            print("  ! draft fetch failed:", e, flush=True)
            return None
        gp = (full.get("message", {}) or {}).get("payload", {})
        return {
            "subject": _header(gp, "Subject"),
            "date": _header(gp, "Date"),
            "body": get_body(gp) or (full.get("message", {}) or {}).get("snippet", ""),
        }

    emails = []
    with ThreadPoolExecutor(max_workers=SCAN_CONCURRENCY) as pool:
        for e in pool.map(_one, drafts):
            if e:
                emails.append(e)
    return emails


def fetch_messages_google(access_token, query, max_results):
    """Fetch inbox/all messages matching a Gmail search query."""
    lister = _google_service(access_token)

    # 1) Collect message ids, paginating until we have max_results.
    ids = []
    page = None
    while len(ids) < max_results:
        resp = lister.users().messages().list(
            userId="me", q=query,
            maxResults=min(500, max_results - len(ids)), pageToken=page,
        ).execute()
        ids += [m["id"] for m in resp.get("messages", [])]
        page = resp.get("nextPageToken")
        if not page:
            break
    ids = ids[:max_results]
    print(f"  messages.list ({query!r}) -> {len(ids)} messages", flush=True)

    # 2) Fetch each message body in parallel (own service per worker thread).
    def _one(mid):
        try:
            full = _google_service(access_token).users().messages().get(
                userId="me", id=mid, format="full"
            ).execute()
        except Exception as e:
            print("  ! message fetch failed:", e, flush=True)
            return None
        gp = full.get("payload", {})
        return {
            "subject": _header(gp, "Subject"),
            "date": _header(gp, "Date"),
            "body": get_body(gp) or full.get("snippet", ""),
        }

    emails = []
    with ThreadPoolExecutor(max_workers=SCAN_CONCURRENCY) as pool:
        for e in pool.map(_one, ids):
            if e:
                emails.append(e)
    return emails


def fetch_emails_google(access_token, max_results):
    """Scrape from ANY emails: drafts first (test data) then inbox messages
    matching GMAIL_QUERY, combined up to max_results."""
    emails = []
    try:
        emails += fetch_drafts_google(access_token, max_results)
    except Exception as e:
        print("  ! drafts fetch failed:", e, flush=True)
    remaining = max_results - len(emails)
    if remaining > 0 and not DRAFTS_ONLY:
        try:
            emails += fetch_messages_google(access_token, GMAIL_QUERY, remaining)
        except Exception as e:
            print("  ! messages fetch failed:", e, flush=True)
    return emails[:max_results]


# ---- Route ------------------------------------------------------------------
@app.route("/scan", methods=["GET", "POST", "OPTIONS"])
def scan():
    if request.method == "OPTIONS":
        return corsify(Response())

    data = request.get_json(silent=True) or {}
    access_token = data.get("access_token")

    use_composio = bool(COMPOSIO_API_KEY and COMPOSIO_CONNECTED_ACCOUNT_ID)
    if not use_composio and not access_token:
        return corsify(jsonify({"error": "No Composio connection and no access token provided"}))

    try:
        # Google sign-in is the primary path (Composio keeps revoking). Composio
        # is only a fallback when there's no browser token.
        if access_token:
            source = "google"
            emails = fetch_emails_google(access_token, SCAN_MAX_EMAILS)
            if not emails and use_composio:
                source = "composio"
                emails = fetch_emails_composio(GMAIL_QUERY, SCAN_MAX_EMAILS)
        else:
            source = "composio"
            emails = fetch_emails_composio(GMAIL_QUERY, SCAN_MAX_EMAILS)

        if emails:
            print(f"[scan] sample subject={emails[0]['subject']!r}\n"
                  f"       body[:300]={emails[0]['body'][:300]!r}", flush=True)

        # Extract items per email. Mode set by EXTRACTOR (llm/regex/auto).
        def _extract(email):
            if EXTRACTOR == "regex":
                return (email, regex_extract(email["subject"], email["body"]), False)
            got = llm_extract(email["subject"], email["body"])
            if not got and EXTRACTOR == "auto":
                got = regex_extract(email["subject"], email["body"])
                return (email, got, False)
            return (email, got, bool(got))

        items = []
        seen = set()
        idx = 0
        used_llm = 0
        dropped = 0
        with ThreadPoolExecutor(max_workers=SCAN_CONCURRENCY) as pool:
            for email, extracted, ok in pool.map(_extract, emails):
                if ok:
                    used_llm += 1
                for raw in extracted:
                    if not is_fashion(raw):      # only clothing/fashion
                        dropped += 1
                        continue
                    key = dedup_key(raw)
                    if key in seen:              # no repeats
                        dropped += 1
                        continue
                    seen.add(key)
                    idx += 1
                    items.append(normalize(raw, idx, email["date"]))

        print(f"[scan] source={source} fetched={len(emails)} "
              f"llm_emails={used_llm} kept={len(items)} dropped={dropped}", flush=True)

        return corsify(jsonify({
            "items": items,
            "meta": {
                "source": source,
                "emails_scanned": len(emails),
                "items_found": len(items),
                "dropped_non_fashion_or_dupe": dropped,
                "llm_used": OPENAI_API_KEY != "" and used_llm > 0,
                "emails_via_llm": used_llm,
            },
        }))

    except Exception as e:
        print("Error:", e, flush=True)
        return corsify(jsonify({"error": str(e)}))


# --- Recommendations (recsys package) ---------------------------------------
# Wires the standalone recsys scorers into the live app. Runs on MOCK DATA: the
# seeded closet (seed/items.json) loaded into closet.db with the mock encoder,
# so it works offline with no API keys. The compatibility ("goes with this")
# scorer is rule-based and gives sensible outfits even with mock embeddings.
_recsys_ready = False
_recsys_lock = threading.Lock()


def _ensure_recsys():
    """Idempotently load the seed closet into closet.db and embed it (mock)."""
    global _recsys_ready
    if _recsys_ready:
        return
    with _recsys_lock:
        if _recsys_ready:
            return
        from recsys import db as rdb, backfill
        from recsys.embed import get_encoder

        conn = rdb.connect()
        rdb.init_db(conn)
        try:
            with open("seed/items.json") as f:
                seed_items = json.load(f)
            for it in seed_items:
                conn.execute(
                    """INSERT INTO items
                         (id,user_id,category,subcategory,colors,pattern,material,brand,size,formality,image_url,sources)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET
                         category=excluded.category, subcategory=excluded.subcategory, colors=excluded.colors,
                         pattern=excluded.pattern, material=excluded.material, brand=excluded.brand, size=excluded.size,
                         formality=excluded.formality, image_url=excluded.image_url""",
                    (it["id"], it.get("user_id", "me"), it.get("category"), it.get("subcategory"),
                     json.dumps(it.get("colors") or []), it.get("pattern"), it.get("material"),
                     it.get("brand"), it.get("size"), it.get("formality"), it.get("image_url"),
                     json.dumps(it.get("sources") or [])),
                )
            conn.commit()
        except FileNotFoundError:
            pass  # no seed file -> rely on whatever is already in closet.db
        backfill.backfill_items(conn, get_encoder(), "me")
        conn.close()
        _recsys_ready = True


@app.route("/recommend", methods=["GET", "OPTIONS"])
def recommend_route():
    """GET /recommend?user_id=me&mode=outfit|similar|personalized&item_id=<id>&k=6"""
    if request.method == "OPTIONS":
        return corsify(Response())
    try:
        _ensure_recsys()
        from recsys.recommend import recommend as recsys_recommend

        user_id = request.args.get("user_id", "me")
        mode = request.args.get("mode", "outfit")
        item_id = request.args.get("item_id") or None
        k = int(request.args.get("k", "6"))
        results = recsys_recommend(user_id, mode, item_id=item_id, k=k)
        return corsify(jsonify({"mode": mode, "results": results}))
    except Exception as e:
        print("[recommend] error:", e, flush=True)
        return corsify(jsonify({"error": str(e), "results": []}))


if __name__ == "__main__":
    # Port 5001, not 5000: macOS AirPlay Receiver squats on 5000.
    app.run(port=5001, debug=True)
