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
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "anthropic/claude-sonnet-4").strip()
OPENROUTER_BASE = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").strip()
LLM_MAX_TOKENS = int(os.getenv("OPENROUTER_MAX_TOKENS", "1024"))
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
- If the email contains NO apparel/footwear/accessory products (e.g. it is a
  shipping update, electronics receipt, groceries, a newsletter), return [].
- One array element per distinct product. Do not invent products or fields.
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
    if not OPENROUTER_API_KEY:
        return []
    content = f"Subject: {subject}\n\nEmail body:\n\n{body[:6000]}"
    try:
        res = requests.post(
            f"{OPENROUTER_BASE}/chat/completions",
            headers={
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": OPENROUTER_MODEL,
                "max_tokens": LLM_MAX_TOKENS,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": content},
                ],
            },
            timeout=60,
        )
        if not res.ok:
            print(f"  ! OpenRouter {res.status_code}: {res.text[:200]}")
            return []
        text = res.json()["choices"][0]["message"]["content"]
        candidate = _slice_json_array(text) or text
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, list) else []
    except Exception as e:
        print("  ! LLM extract failed:", e)
        return []


def regex_fallback(subject, text):
    """Crude single-item parse used when the LLM is unavailable."""
    item = {"brand": None, "item": subject or "Order item",
            "category": None, "color": None, "price": None, "image_url": None}
    m = re.search(r"\$\s*([0-9]+(?:\.[0-9]{2})?)", text)
    if m:
        item["price"] = float(m.group(1))
    return [item]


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
        idx = 0
        used_llm = 0
        with ThreadPoolExecutor(max_workers=SCAN_CONCURRENCY) as pool:
            for email, extracted, ok in pool.map(_extract, emails):
                if ok:
                    used_llm += 1
                else:
                    extracted = regex_fallback(email["subject"], email["body"])
                for raw in extracted:
                    idx += 1
                    items.append(normalize(raw, idx, email["date"]))

        return corsify(jsonify({
            "items": items,
            "meta": {
                "emails_scanned": len(messages),
                "items_found": len(items),
                "llm_used": OPENROUTER_API_KEY != "" and used_llm > 0,
                "emails_via_llm": used_llm,
            },
        }))

    except Exception as e:
        print("Error:", e)
        return corsify(jsonify({"error": str(e)}))


if __name__ == "__main__":
    # Port 5001, not 5000: macOS AirPlay Receiver squats on 5000.
    app.run(port=5001, debug=True)
