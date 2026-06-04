"""Embedding backfill: encode item / candidate images into the vec0 tables.

The ingestion pipeline can call POST /embed per item; this module does the same
in bulk for everything missing an embedding. Idempotent — only fills gaps.
"""
from __future__ import annotations

import sqlite3

from . import db
from .embed import Encoder, get_encoder


def backfill_items(conn: sqlite3.Connection, encoder: Encoder, user_id: str) -> int:
    pending = db.items_missing_embeddings(conn, user_id)
    for item in pending:
        try:
            vec = encoder.encode(item["image_url"])
            db.upsert_item_embedding(conn, item["id"], vec)
        except Exception as exc:  # noqa: BLE001
            print(f"  ! item {item['id']}: embed failed ({exc})")
    return len(pending)


def backfill_candidates(conn: sqlite3.Connection, encoder: Encoder) -> int:
    pending = db.candidates_missing_embeddings(conn)
    for cand in pending:
        try:
            vec = encoder.encode(cand["image_url"])
            db.upsert_candidate_embedding(conn, cand["id"], vec)
        except Exception as exc:  # noqa: BLE001
            print(f"  ! candidate {cand['id']}: embed failed ({exc})")
    return len(pending)


if __name__ == "__main__":
    import sys

    user = sys.argv[1] if len(sys.argv) > 1 else "me"
    conn = db.connect()
    db.init_db(conn)
    enc = get_encoder()
    print(f"Encoder: {enc.name} (dim={enc.dim}). Backfilling embeddings…")
    n_items = backfill_items(conn, enc, user)
    n_cands = backfill_candidates(conn, enc)
    print(f"Embedded {n_items} item(s) and {n_cands} candidate(s).")
    conn.close()
