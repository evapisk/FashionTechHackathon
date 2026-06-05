import os
import re
import json
import html
import base64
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
SCAN_MAX_EMAILS = int(os.getenv("SCAN_MAX_EMAILS", "25"))
# Concurrent LLM extraction calls. Each email is one request; running them in
# parallel turns a ~25x sequential wait into a few fast waves.
SCAN_CONCURRENCY = int(os.getenv("SCAN_CONCURRENCY", "8"))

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


# ---- Route ------------------------------------------------------------------
@app.route("/scan", methods=["GET", "POST", "OPTIONS"])
def scan():
    if request.method == "OPTIONS":
        return corsify(Response())

    data = request.get_json(silent=True) or {}
    access_token = data.get("access_token")
    if not access_token:
        return corsify(jsonify({"error": "No access token provided"}))

    try:
        creds = Credentials(token=access_token)
        service = build("gmail", "v1", credentials=creds)

        results = service.users().messages().list(
            userId="me",
            q=("(subject:(order OR receipt OR confirmation OR shipped OR purchase) "
               "OR category:purchases) newer_than:2y"),
            maxResults=SCAN_MAX_EMAILS,
        ).execute()

        messages = results.get("messages", [])

        # 1) Fetch every full message in a single batched HTTP request (instead
        #    of one round trip per email).
        fetched = {}

        def _collect(request_id, response, exception):
            if exception is None:
                fetched[request_id] = response

        batch = service.new_batch_http_request(callback=_collect)
        for n, msg in enumerate(messages):
            batch.add(
                service.users().messages().get(
                    userId="me", id=msg["id"], format="full"
                ),
                request_id=str(n),
            )
        if messages:
            batch.execute()

        # 2) Prepare (subject, date, body) for each email, in original order.
        emails = []
        for n in range(len(messages)):
            full = fetched.get(str(n))
            if not full:
                continue
            payload = full.get("payload", {})
            headers = {h["name"]: h["value"] for h in payload.get("headers", [])}
            emails.append({
                "subject": headers.get("Subject", ""),
                "date": headers.get("Date", ""),
                "body": get_body(payload) or full.get("snippet", ""),
            })

        # 3) Run the LLM extractions concurrently.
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

        return corsify(jsonify({
            "items": items,
            "meta": {
                "emails_scanned": len(messages),
                "items_found": len(items),
                "dropped_non_fashion_or_dupe": dropped,
                "llm_used": OPENAI_API_KEY != "" and used_llm > 0,
                "emails_via_llm": used_llm,
            },
        }))

    except Exception as e:
        print("Error:", e)
        return corsify(jsonify({"error": str(e)}))


if __name__ == "__main__":
    # Port 5001, not 5000: macOS AirPlay Receiver squats on 5000.
    app.run(port=5001, debug=True)
