"""Shopify `/products.json` adapter — the wide-net first source.

Most Shopify storefronts expose `https://<store>/products.json?limit=250&page=N`
as public JSON (the same data the storefront renders). We page through it and map
each product to a CandidateProduct. No HTML parsing, no JS rendering.

Be a good citizen: respect each store's robots.txt / ToS and keep request rates
low. This adapter paginates politely and caps total products by default.
"""
from __future__ import annotations

import sqlite3
from typing import Iterator
from urllib.parse import urlparse

import httpx

from .base import CandidateProduct, SourceAdapter, upsert_candidates


def _normalize_store(store_url: str) -> str:
    """Accept 'brand.com' or 'https://brand.com/' -> 'https://brand.com'."""
    s = store_url.strip()
    if not s.startswith(("http://", "https://")):
        s = "https://" + s
    return s.rstrip("/")


def _host(store_url: str) -> str:
    return urlparse(store_url).netloc or store_url


class ShopifyAdapter(SourceAdapter):
    name = "shopify"

    def __init__(self, timeout: float = 20.0, user_agent: str = "wardrobe-recsys/0.1") -> None:
        self.timeout = timeout
        self.user_agent = user_agent

    def fetch(
        self,
        *,
        store_url: str,
        max_products: int = 250,
        page_size: int = 250,
        max_pages: int = 10,
    ) -> Iterator[CandidateProduct]:
        store = _normalize_store(store_url)
        host = _host(store)
        headers = {"User-Agent": self.user_agent}
        yielded = 0
        with httpx.Client(timeout=self.timeout, headers=headers, follow_redirects=True) as client:
            for page in range(1, max_pages + 1):
                if yielded >= max_products:
                    break
                resp = client.get(f"{store}/products.json", params={"limit": page_size, "page": page})
                if resp.status_code != 200:
                    break  # not a Shopify store, rate-limited, or end of catalog
                products = resp.json().get("products", [])
                if not products:
                    break
                for product in products:
                    yield self._map(store, host, product)
                    yielded += 1
                    if yielded >= max_products:
                        break

    def _map(self, store: str, host: str, product: dict) -> CandidateProduct:
        # Shopify's products.json shape is stable; fields below are reliable.
        variants = product.get("variants") or []
        images = product.get("images") or []
        options = product.get("options") or []

        price = None
        currency = None
        if variants:
            try:
                price = float(variants[0].get("price"))
            except (TypeError, ValueError):
                price = None

        # Color often lives in an option named "Color".
        color = None
        for opt in options:
            if str(opt.get("name", "")).strip().lower() in {"color", "colour"}:
                values = opt.get("values") or []
                color = values[0] if values else None
                break

        handle = product.get("handle")
        return CandidateProduct(
            source=self.name,
            external_id=f"{host}:{product.get('id')}",
            title=product.get("title") or "Untitled",
            brand=product.get("vendor") or host,
            category=product.get("product_type") or None,
            color=color,
            price=price,
            currency=currency,  # products.json doesn't include currency; left to enrich later
            image_url=images[0].get("src") if images else None,
            product_url=f"{store}/products/{handle}" if handle else store,
            tags=_split_tags(product.get("tags")),
        )


def _split_tags(tags) -> list[str]:
    if isinstance(tags, list):
        return [str(t).strip() for t in tags if str(t).strip()]
    if isinstance(tags, str):
        return [t.strip() for t in tags.split(",") if t.strip()]
    return []


def scrape_stores(
    conn: sqlite3.Connection,
    store_urls: list[str],
    *,
    max_products_per_store: int = 100,
) -> dict[str, int]:
    """Wide net: scrape many small-brand stores into candidate_products.

    Returns {store_url: products_written}. Failures per store are isolated so one
    bad store doesn't abort the sweep.
    """
    adapter = ShopifyAdapter()
    results: dict[str, int] = {}
    for url in store_urls:
        try:
            written = upsert_candidates(
                conn, adapter.fetch(store_url=url, max_products=max_products_per_store)
            )
            results[url] = written
        except Exception as exc:  # noqa: BLE001 - keep the sweep going
            results[url] = -1
            print(f"  ! {url}: scrape failed ({exc})")
    return results
