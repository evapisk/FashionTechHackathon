"""SIMILARITY scorer — "more like this".

Cosine kNN on image embeddings (the reference repo's concept, via sqlite-vec
instead of Annoy/sklearn). Use case: shopping / gap-filling. Searches either the
user's own closet (`pool="items"`) or the scraped catalog (`pool="candidates"`).
"""
from __future__ import annotations

import sqlite3

from .. import db


def score(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    item_id: str,
    k: int = 10,
    pool: str = "items",
) -> list[tuple[str, float]]:
    """Rank items in `pool` by visual similarity to the query item's embedding."""
    query_vec = db.get_embedding(conn, "item_embeddings", "item_id", item_id)
    if query_vec is None:
        # Query item has no embedding yet — nothing to compare against.
        return []
    # Exclude the query item itself when searching its own pool.
    exclude = {item_id} if pool == "items" else set()
    return db.knn(conn, pool, query_vec, k, exclude_ids=exclude)
