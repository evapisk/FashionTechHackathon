"""FastAPI surface for the recommendation service.

Separate from the existing Flask `server.py` (which does Gmail scanning) so the
ML/recsys deps stay isolated. Run:

    uvicorn recsys.app:app --reload --port 8000

Endpoints:
    GET  /health
    POST /embed             image URL or file upload -> embedding vector
    POST /embed/backfill    bulk-embed items (+ candidates) missing vectors
    GET  /recommend         ranked recommendations for a mode
    POST /scrape/shopify    wide-net scrape of small-brand stores -> candidates
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile

from . import backfill, config, db
from .embed import get_encoder
from .recommend import recommend
from .scraping.brands import SMALL_BRAND_STORES
from .scraping.shopify import scrape_stores


@asynccontextmanager
async def lifespan(_app: FastAPI):
    conn = db.connect()
    db.init_db(conn)  # idempotent migration on startup
    conn.close()
    yield


app = FastAPI(title="Wardrobe Recommendation Service", version="0.1.0", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "encoder": config.ENCODER, "dim": config.EMBED_DIM, "modes": list(config.VALID_MODES)}


@app.post("/embed")
async def embed(
    image_url: str | None = Form(default=None),
    file: UploadFile | None = File(default=None),
) -> dict[str, Any]:
    """Encode one image (URL or upload) -> vector. Called by ingestion to backfill."""
    encoder = get_encoder()
    if file is not None:
        vec = encoder.encode(await file.read())
    elif image_url:
        vec = encoder.encode(image_url)
    else:
        raise HTTPException(status_code=400, detail="provide image_url or a file upload")
    return {"encoder": encoder.name, "dim": len(vec), "embedding": vec}


@app.post("/embed/backfill")
def embed_backfill(user_id: str = Query(default="me")) -> dict[str, Any]:
    encoder = get_encoder()
    conn = db.connect()
    db.init_db(conn)
    try:
        n_items = backfill.backfill_items(conn, encoder, user_id)
        n_cands = backfill.backfill_candidates(conn, encoder)
    finally:
        conn.close()
    return {"encoder": encoder.name, "items_embedded": n_items, "candidates_embedded": n_cands}


@app.get("/recommend")
def get_recommend(
    user_id: str = Query(default="me"),
    mode: str = Query(description="similar | outfit | personalized"),
    item_id: str | None = Query(default=None),
    k: int = Query(default=10, ge=1, le=100),
    pool: str = Query(default="items", description="items | candidates"),
) -> dict[str, Any]:
    try:
        results = recommend(user_id, mode, item_id=item_id, k=k, pool=pool)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"mode": mode, "pool": pool, "count": len(results), "results": results}


@app.post("/scrape/shopify")
def scrape_shopify(
    store_urls: list[str] | None = None,
    max_products_per_store: int = Query(default=100, ge=1, le=250),
) -> dict[str, Any]:
    """Wide-net scrape. Defaults to the curated small-brand seed list."""
    stores = store_urls or SMALL_BRAND_STORES
    conn = db.connect()
    db.init_db(conn)
    try:
        results = scrape_stores(conn, stores, max_products_per_store=max_products_per_store)
    finally:
        conn.close()
    total = sum(v for v in results.values() if v > 0)
    return {"stores": results, "total_written": total}
