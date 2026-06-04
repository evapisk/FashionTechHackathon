"""Orchestrator: blend the composable scorers into one ranked list.

    recommend(user_id, mode, item_id=None, k=10) -> list[dict]

mode in {similar, outfit, personalized}. Each scorer runs independently; their
scores are min-max normalized, weighted per config.MODE_WEIGHTS, and summed. The
blend is data-driven, so adding a new mode is just a new entry in MODE_WEIGHTS.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from . import config, db
from .scorers import compatibility, personalized, similarity


def _minmax(scored: list[tuple[str, float]]) -> dict[str, float]:
    """Normalize a scorer's outputs to [0, 1] so weights are comparable."""
    if not scored:
        return {}
    vals = [s for _, s in scored]
    lo, hi = min(vals), max(vals)
    if hi == lo:
        return {i: 1.0 for i, _ in scored}
    return {i: (s - lo) / (hi - lo) for i, s in scored}


def _run_scorer(
    name: str,
    conn: sqlite3.Connection,
    user_id: str,
    item_id: str | None,
    k: int,
    pool: str,
) -> list[tuple[str, float]]:
    # Over-fetch per scorer so the weighted blend has room to reorder.
    fetch = max(k * 3, k)
    if name == "similarity":
        if not item_id:
            raise ValueError("mode 'similar' requires item_id")
        return similarity.score(conn, user_id, item_id=item_id, k=fetch, pool=pool)
    if name == "compatibility":
        if not item_id:
            raise ValueError("mode 'outfit' requires item_id")
        return compatibility.score(conn, user_id, item_id=item_id, k=fetch)
    if name == "personalized":
        return personalized.score(conn, user_id, k=fetch, pool=pool)
    raise ValueError(f"unknown scorer: {name}")


# Which entity pool a mode's results resolve against.
_MODE_POOL = {"similar": None, "outfit": "items", "personalized": None}


def _resolve_row(conn: sqlite3.Connection, pool: str, entity_id: str) -> dict[str, Any] | None:
    if pool == "candidates":
        return db.get_candidate(conn, entity_id)
    return db.get_item(conn, entity_id)


def recommend(
    user_id: str,
    mode: str,
    item_id: str | None = None,
    k: int = 10,
    pool: str = "items",
    conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    if mode not in config.MODE_WEIGHTS:
        raise ValueError(f"mode must be one of {config.VALID_MODES}, got {mode!r}")

    own_conn = conn is None
    conn = conn or db.connect()
    try:
        weights = config.MODE_WEIGHTS[mode]
        result_pool = _MODE_POOL.get(mode) or pool

        combined: dict[str, float] = {}
        breakdown: dict[str, dict[str, float]] = {}
        for name, weight in weights.items():
            raw = _run_scorer(name, conn, user_id, item_id, k, pool)
            norm = _minmax(raw)
            for entity_id, value in norm.items():
                combined[entity_id] = combined.get(entity_id, 0.0) + weight * value
                breakdown.setdefault(entity_id, {})[name] = value

        ranked = sorted(combined.items(), key=lambda t: t[1], reverse=True)[:k]

        out: list[dict[str, Any]] = []
        for entity_id, score in ranked:
            row = _resolve_row(conn, result_pool, entity_id)
            if row is None:
                continue
            row["score"] = round(score, 6)
            row["scores"] = {n: round(v, 6) for n, v in breakdown.get(entity_id, {}).items()}
            out.append(row)
        return out
    finally:
        if own_conn:
            conn.close()
