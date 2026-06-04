"""Central, tunable configuration for the recommendation service.

Everything an operator might want to turn lives here: which DB, which encoder,
the embedding dimension, and the per-mode scorer weights.
"""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


# --- Data layer -------------------------------------------------------------
# Same SQLite file the ingestion pipeline writes to (node:sqlite / closet.db).
DB_PATH: str = os.environ.get("DB_PATH", "closet.db").strip() or "closet.db"

# --- Encoder ----------------------------------------------------------------
# "mock" -> deterministic offline vectors (no key, good for building/tests).
# "jina" -> hosted fashion-aware CLIP (jina-clip-v2) via the Jina embeddings API.
ENCODER: str = os.environ.get("ENCODER", "mock").strip().lower()

# Embedding dimension. MUST match the encoder and the vector(N) columns in the
# migration. Changing it means re-running the migration + re-embedding.
# CLIP-family default is 512; jina-clip-v2 supports Matryoshka truncation to 512.
EMBED_DIM: int = _int("EMBED_DIM", 512)

JINA_API_KEY: str = os.environ.get("JINA_API_KEY", "").strip()
JINA_MODEL: str = os.environ.get("JINA_MODEL", "jina-clip-v2").strip()

# --- Orchestrator weights ---------------------------------------------------
# recommend(mode=...) blends the three scorers with these weights. Each scorer's
# raw scores are min-max normalized before weighting, so weights are comparable.
#
#   similar       = pure visual similarity (shopping / gap-filling)
#   outfit        = pure compatibility ("goes with", NOT "looks like")
#   personalized  = taste-vector proximity, lightly shaped by compatibility
MODE_WEIGHTS: dict[str, dict[str, float]] = {
    "similar": {"similarity": 1.0},
    "outfit": {"compatibility": 1.0},
    "personalized": {"personalized": 1.0},
    # Example of a blended mode (kept here as a template for tuning):
    #   "shop": {"similarity": 0.6, "personalized": 0.4},
}

VALID_MODES = tuple(MODE_WEIGHTS.keys())
