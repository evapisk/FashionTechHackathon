from flask import Flask, request, jsonify, Response
from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
import re
import base64

app = Flask(__name__)

def corsify(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    return response

def parse_email(subject, snippet, body):
    item = {
        "id": None,
        "brand": "Unknown",
        "name": subject or "Order Item",
        "category": "Other",
        "color": "",
        "size": "",
        "price": 0,
        "purchase_date": "",
        "image_url": ""
    }
    text = body or snippet or ""
    price_match = re.search(r'\$\s*([0-9]+(?:\.[0-9]{2})?)', text)
    if price_match:
        item["price"] = float(price_match.group(1))
    size_match = re.search(r'\bSize[:\s]+([A-Z]{1,3}|\d{1,2})\b', text, re.IGNORECASE)
    if size_match:
        item["size"] = size_match.group(1)
    return item

@app.route("/scan", methods=["GET", "POST", "OPTIONS"])
def scan():
    if request.method == "OPTIONS":
        return corsify(Response())

    data = request.get_json()
    access_token = data.get("access_token")

    if not access_token:
        return corsify(jsonify({"error": "No access token provided"}))

    try:
        creds = Credentials(token=access_token)
        service = build("gmail", "v1", credentials=creds)

        results = service.users().messages().list(
            userId="me",
            q="subject:(order confirmation OR order received OR your order OR order shipped) newer_than:365d",
            maxResults=50
        ).execute()

        messages = results.get("messages", [])
        items = []

        for i, msg in enumerate(messages):
            full = service.users().messages().get(
                userId="me",
                id=msg["id"],
                format="full"
            ).execute()

            headers = {h["name"]: h["value"] for h in full["payload"]["headers"]}
            subject = headers.get("Subject", "")
            date = headers.get("Date", "")

            body = ""
            payload = full.get("payload", {})
            if "parts" in payload:
                for part in payload["parts"]:
                    if part["mimeType"] == "text/plain":
                        data_encoded = part["body"].get("data", "")
                        if data_encoded:
                            body = base64.urlsafe_b64decode(data_encoded).decode("utf-8", errors="ignore")
                            break
            elif payload["body"].get("data"):
                body = base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="ignore")

            snippet = full.get("snippet", "")
            item = parse_email(subject, snippet, body)
            item["id"] = str(i + 1)
            item["purchase_date"] = date[:10] if date else ""
            item["name"] = subject
            items.append(item)

        return corsify(jsonify({"items": items}))

    except Exception as e:
        print("Error:", e)
        return corsify(jsonify({"error": str(e)}))

if __name__ == "__main__":
    # Port 5001, not 5000: macOS AirPlay Receiver squats on 5000.
    app.run(port=5001, debug=True)