"""PHASE 2 (SCAFFOLD / STUB): similarity sanity-check on a real dataset.

Idea: load ~200 images from the Kaggle "Fashion Product Images (Small)" dataset
into a throwaway test inventory, embed them, then for a few query images print
their top-5 nearest neighbours. With a real encoder (ENCODER=jina) the neighbours
should be visually/semantically alike (same articleType / colour). With the mock
encoder they will be random — that's expected; this stub just wires the harness.

MANUAL STEP (not automated here):
  1. Download the dataset:
       https://www.kaggle.com/datasets/paramaggarwal/fashion-product-images-small
  2. Unzip so you have <dir>/images/*.jpg and <dir>/styles.csv
  3. Point EVAL_IMAGES_DIR at <dir> (or pass --dir) and run:
       python -m recsys.eval.kaggle_eval --dir /path/to/fashion-product-images-small --limit 200

This is intentionally a stub: it runs end-to-end but is not a real metric. A next
step would be labelled precision@k using styles.csv (same articleType = relevant).
"""
from __future__ import annotations

import argparse
import os
import sqlite3
from pathlib import Path

from .. import db
from ..embed import get_encoder
from ..scorers import similarity

EVAL_USER = "eval_kaggle"


def _load_inventory(conn: sqlite3.Connection, images_dir: Path, limit: int) -> list[str]:
    """Insert up to `limit` images as test items; return their ids. TODO: join
    styles.csv to populate real category/color for a labelled metric."""
    image_paths = sorted(p for p in images_dir.glob("*.jpg"))[:limit]
    encoder = get_encoder()
    ids: list[str] = []
    conn.execute("DELETE FROM items WHERE user_id = ?", (EVAL_USER,))
    for p in image_paths:
        item_id = f"kaggle_{p.stem}"
        conn.execute(
            "INSERT OR REPLACE INTO items (id, user_id, category, image_url) VALUES (?, ?, ?, ?)",
            (item_id, EVAL_USER, None, str(p)),
        )
        # Embed the actual image bytes (not the path) for a meaningful check.
        vec = encoder.encode(p.read_bytes())
        db.upsert_item_embedding(conn, item_id, vec)
        ids.append(item_id)
    conn.commit()
    return ids


def main() -> None:
    parser = argparse.ArgumentParser(description="Similarity sanity check (stub).")
    parser.add_argument("--dir", default=os.environ.get("EVAL_IMAGES_DIR", "data/fashion-product-images-small"))
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--queries", type=int, default=5)
    args = parser.parse_args()

    images_dir = Path(args.dir) / "images"
    if not images_dir.exists():
        raise SystemExit(
            f"Images dir not found: {images_dir}\nDownload the Kaggle dataset first "
            "(see module docstring)."
        )

    conn = db.connect()
    db.init_db(conn)
    print(f"Loading up to {args.limit} images from {images_dir} …")
    ids = _load_inventory(conn, images_dir, args.limit)
    print(f"Embedded {len(ids)} test images with encoder '{get_encoder().name}'.\n")

    for qid in ids[: args.queries]:
        neighbours = similarity.score(conn, EVAL_USER, item_id=qid, k=5)
        print(f"query {qid}:")
        for nid, sim in neighbours:
            print(f"    {sim:0.3f}  {nid}")
        print()
    conn.close()
    print("NOTE: with ENCODER=mock these neighbours are random by design. Set "
          "ENCODER=jina (+ JINA_API_KEY) for a meaningful visual-similarity check.")


if __name__ == "__main__":
    main()
