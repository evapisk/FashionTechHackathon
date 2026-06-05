import os
import re
import json
import html
import base64
import threading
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
SCAN_MAX_EMAILS = int(os.getenv("SCAN_MAX_EMAILS", "100"))
# Concurrent LLM extraction calls. Each email is one request; running them in
# parallel turns a long sequential wait into a few fast waves.
SCAN_CONCURRENCY = int(os.getenv("SCAN_CONCURRENCY", "12"))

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


def llm_extract(subject, body):
    """Ask OpenRouter for a structured list of apparel items. Returns [] on any
    failure so the caller can fall back."""
    if not OPENAI_API_KEY:
        return []
    content = f"Subject: {subject}\n\nEmail body:\n\n{body[:6000]}"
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
        if not res.ok:
            print(f"  ! OpenAI {res.status_code}: {res.text[:200]}")
            return []
        text = res.json()["choices"][0]["message"]["content"]
        candidate = _slice_json_array(text) or text
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, list) else []
    except Exception as e:
        print("  ! LLM extract failed:", e)
        return []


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
    if remaining > 0:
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

        # Run the LLM extractions concurrently.
        def _extract(email):
            got = llm_extract(email["subject"], email["body"])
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


if __name__ == "__main__":
    # Port 5001, not 5000: macOS AirPlay Receiver squats on 5000.
    app.run(port=5001, debug=True)
