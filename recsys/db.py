"""SQLite data layer for the recommendation service.

Vectors live in the SAME closet.db as the rest of the app. Since SQLite has no
pgvector, the "embedding vector(N) + hnsw index" from the spec is adapted to
sqlite-vec `vec0` virtual tables (companion to `items`/`candidate_products`),
which give cosine kNN over the embeddings. Same concept — image embedding ->
approximate nearest-neighbour cosine search — different engine.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable, Sequence

import numpy as np
import sqlite_vec

from . import config


def connect() -> sqlite3.Connection:
    """Open closet.db with sqlite-vec loaded and dict-like rows."""
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Idempotent migration. Safe to run alongside the node:sqlite ingestion.

    Creates (if missing): the base `items` table, the scraped `candidate_products`
    catalog, and two `vec0` embedding tables dimensioned to config.EMBED_DIM.
    """
    dim = config.EMBED_DIM

    # Base closet table — normally created by the ingestion side; declared here
    # too so the service can run standalone (eval / test inventory).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS items (
            id          TEXT PRIMARY KEY,
            user_id     TEXT NOT NULL,
            category    TEXT,
            subcategory TEXT,
            colors      TEXT,
            pattern     TEXT,
            material    TEXT,
            brand       TEXT,
            size        TEXT,
            formality   TEXT,
            image_url   TEXT,
            sources     TEXT,
            created_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )

    # Scraped external catalog — the "wide net" of small-brand products we can
    # recommend FROM (source-agnostic; shopify is the first adapter).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS candidate_products (
            id          TEXT PRIMARY KEY,
            source      TEXT NOT NULL,
            external_id TEXT,
            brand       TEXT,
            title       TEXT,
            category    TEXT,
            color       TEXT,
            price       REAL,
            currency    TEXT,
            image_url   TEXT,
            product_url TEXT,
            tags        TEXT,
            created_at  TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE (source, external_id)
        )
        """
    )

    # Embedding stores (cosine). vec0 needs a literal dimension at create time.
    conn.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS item_embeddings USING vec0(
            item_id TEXT PRIMARY KEY,
            embedding float[{dim}] distance_metric=cosine
        )
        """
    )
    conn.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS candidate_embeddings USING vec0(
            candidate_id TEXT PRIMARY KEY,
            embedding float[{dim}] distance_metric=cosine
        )
        """
    )
    conn.commit()


# --- (de)serialization ------------------------------------------------------

def to_blob(vec: Sequence[float]) -> bytes:
    return sqlite_vec.serialize_float32(list(vec))


def from_json(text: str) -> list[float]:
    return list(json.loads(text))


# --- embedding upserts ------------------------------------------------------

def upsert_item_embedding(conn: sqlite3.Connection, item_id: str, vec: Sequence[float]) -> None:
    conn.execute("DELETE FROM item_embeddings WHERE item_id = ?", (item_id,))
    conn.execute(
        "INSERT INTO item_embeddings (item_id, embedding) VALUES (?, ?)",
        (item_id, to_blob(vec)),
    )
    conn.commit()


def upsert_candidate_embedding(conn: sqlite3.Connection, candidate_id: str, vec: Sequence[float]) -> None:
    conn.execute("DELETE FROM candidate_embeddings WHERE candidate_id = ?", (candidate_id,))
    conn.execute(
        "INSERT INTO candidate_embeddings (candidate_id, embedding) VALUES (?, ?)",
        (candidate_id, to_blob(vec)),
    )
    conn.commit()


# --- reads ------------------------------------------------------------------

def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    # colors is stored as a JSON array of strings.
    raw_colors = item.get("colors")
    try:
        item["colors"] = json.loads(raw_colors) if raw_colors else []
    except (TypeError, json.JSONDecodeError):
        item["colors"] = []
    return item


def get_item(conn: sqlite3.Connection, item_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    return _row_to_item(row) if row else None


def list_items(conn: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM items WHERE user_id = ?", (user_id,)).fetchall()
    return [_row_to_item(r) for r in rows]


def get_candidate(conn: sqlite3.Connection, candidate_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM candidate_products WHERE id = ?", (candidate_id,)).fetchone()
    return dict(row) if row else None


def items_missing_embeddings(conn: sqlite3.Connection, user_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT i.* FROM items i
        LEFT JOIN item_embeddings e ON e.item_id = i.id
        WHERE i.user_id = ? AND i.image_url IS NOT NULL AND i.image_url <> ''
              AND e.item_id IS NULL
        """,
        (user_id,),
    ).fetchall()
    return [_row_to_item(r) for r in rows]


def candidates_missing_embeddings(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.* FROM candidate_products c
        LEFT JOIN candidate_embeddings e ON e.candidate_id = c.id
        WHERE c.image_url IS NOT NULL AND c.image_url <> '' AND e.candidate_id IS NULL
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_user_item_vectors(conn: sqlite3.Connection, user_id: str) -> list[tuple[str, np.ndarray]]:
    """Owned-item embeddings for the user, for building a taste vector."""
    rows = conn.execute(
        """
        SELECT e.item_id AS id, vec_to_json(e.embedding) AS v
        FROM item_embeddings e
        JOIN items i ON i.id = e.item_id
        WHERE i.user_id = ?
        """,
        (user_id,),
    ).fetchall()
    return [(r["id"], np.asarray(from_json(r["v"]), dtype=np.float32)) for r in rows]


def get_embedding(conn: sqlite3.Connection, table: str, key_col: str, key: str) -> np.ndarray | None:
    row = conn.execute(
        f"SELECT vec_to_json(embedding) AS v FROM {table} WHERE {key_col} = ?", (key,)
    ).fetchone()
    return np.asarray(from_json(row["v"]), dtype=np.float32) if row else None


# --- cosine kNN -------------------------------------------------------------

_POOLS = {
    # pool name -> (vec table, key column)
    "items": ("item_embeddings", "item_id"),
    "candidates": ("candidate_embeddings", "candidate_id"),
}


def knn(
    conn: sqlite3.Connection,
    pool: str,
    query_vec: Sequence[float],
    k: int,
    exclude_ids: Iterable[str] = (),
) -> list[tuple[str, float]]:
    """Cosine kNN against a pool. Returns (id, similarity) where similarity = 1 - distance."""
    table, key_col = _POOLS[pool]
    exclude = set(exclude_ids)
    # Over-fetch so post-filtering excluded ids still leaves k results.
    fetch = k + len(exclude) + 1
    rows = conn.execute(
        f"""
        SELECT {key_col} AS id, distance
        FROM {table}
        WHERE embedding MATCH ? AND k = ?
        ORDER BY distance
        """,
        (to_blob(query_vec), fetch),
    ).fetchall()
    out: list[tuple[str, float]] = []
    for r in rows:
        if r["id"] in exclude:
            continue
        out.append((r["id"], 1.0 - float(r["distance"])))
        if len(out) >= k:
            break
    return out
