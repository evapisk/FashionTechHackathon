"""Core scraping abstractions: the product record, the adapter interface, and
the upsert into the shared candidate catalog.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class CandidateProduct:
    """A scraped external product, normalized across sources."""

    source: str                 # adapter name, e.g. "shopify"
    external_id: str            # stable id within the source (e.g. "store.com:12345")
    title: str
    brand: str | None = None
    category: str | None = None
    color: str | None = None
    price: float | None = None
    currency: str | None = None
    image_url: str | None = None
    product_url: str | None = None
    tags: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        """Deterministic primary key so re-scrapes upsert instead of duplicating."""
        h = hashlib.sha1(f"{self.source}:{self.external_id}".encode()).hexdigest()
        return f"{self.source}_{h[:16]}"


class SourceAdapter(ABC):
    """Implement one per source. Keep it lazy (yield) so wide scrapes stream."""

    name: str

    @abstractmethod
    def fetch(self, **kwargs) -> Iterator[CandidateProduct]:
        ...


def upsert_candidates(conn: sqlite3.Connection, products: Iterator[CandidateProduct]) -> int:
    """Insert/replace candidate products. Returns the number written."""
    count = 0
    for p in products:
        conn.execute(
            """
            INSERT INTO candidate_products
                (id, source, external_id, brand, title, category, color, price,
                 currency, image_url, product_url, tags)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                brand=excluded.brand, title=excluded.title, category=excluded.category,
                color=excluded.color, price=excluded.price, currency=excluded.currency,
                image_url=excluded.image_url, product_url=excluded.product_url, tags=excluded.tags
            """,
            (
                p.id, p.source, p.external_id, p.brand, p.title, p.category, p.color,
                p.price, p.currency, p.image_url, p.product_url, json.dumps(p.tags),
            ),
        )
        count += 1
    conn.commit()
    return count
