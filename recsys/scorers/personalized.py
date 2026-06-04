"""PERSONALIZED scorer — proximity to the user's taste.

Builds a "taste vector" from the user's owned-item embeddings (mean, or k-means
centroids for multi-modal taste) and ranks a pool by cosine proximity to it.
Reuses the same cosine kNN as similarity — the taste centroid is just the query.
"""
from __future__ import annotations

import sqlite3

import numpy as np

from .. import db


def _normalize(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def _kmeans(X: np.ndarray, k: int, iters: int = 25, seed: int = 0) -> np.ndarray:
    """Tiny cosine k-means (no sklearn). X rows are assumed L2-normalized."""
    rng = np.random.default_rng(seed)
    centroids = X[rng.choice(len(X), size=k, replace=False)].copy()
    for _ in range(iters):
        labels = (X @ centroids.T).argmax(axis=1)
        moved = False
        for j in range(k):
            members = X[labels == j]
            if len(members) == 0:
                continue
            new = _normalize(members.mean(axis=0))
            if not np.allclose(new, centroids[j]):
                centroids[j] = new
                moved = True
        if not moved:
            break
    return centroids


def build_taste_vectors(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    method: str = "mean",
    n_clusters: int = 3,
) -> list[np.ndarray]:
    """One centroid (mean) or several (k-means) describing the user's taste."""
    vecs = [v for _, v in db.get_user_item_vectors(conn, user_id)]
    if not vecs:
        return []
    X = np.stack(vecs)
    if method == "kmeans" and len(X) >= n_clusters * 2:
        return [c for c in _kmeans(X, n_clusters)]
    return [_normalize(X.mean(axis=0))]


def score(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    k: int = 10,
    pool: str = "items",
    method: str = "mean",
) -> list[tuple[str, float]]:
    """Rank `pool` by proximity to the user's taste vector(s)."""
    centroids = build_taste_vectors(conn, user_id, method=method)
    if not centroids:
        return []
    agg: dict[str, float] = {}
    for centroid in centroids:
        for cand_id, sim in db.knn(conn, pool, centroid, k):
            agg[cand_id] = max(agg.get(cand_id, -1.0), sim)
    ranked = sorted(agg.items(), key=lambda t: t[1], reverse=True)
    return ranked[:k]
