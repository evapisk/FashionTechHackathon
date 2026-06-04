"""COMPATIBILITY scorer — "goes with this" (NOT "looks like this").

A different signal from similarity: it answers "does this complete an outfit",
using attributes already on `items` — category slot logic, color harmony, and
formality match. All rules live in ONE tunable dict (`COMPAT_CONFIG`) and the
score is a weighted sum of independent sub-scores, so a learned model can later
replace any sub-score (or the whole thing) without touching callers.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from .. import db

# --------------------------------------------------------------------------
# Tunable rule config. Swap individual sub-scorers for learned models later.
# --------------------------------------------------------------------------
COMPAT_CONFIG: dict[str, Any] = {
    # Map a free-text category onto a coarse wardrobe slot.
    "category_to_slot": {
        "top": "top", "shirt": "top", "t-shirt": "top", "sweater": "top", "blouse": "top",
        "bottom": "bottom", "pants": "bottom", "trousers": "bottom", "jeans": "bottom",
        "skirt": "bottom", "shorts": "bottom",
        "dress": "full", "jumpsuit": "full",
        "outerwear": "outerwear", "jacket": "outerwear", "coat": "outerwear", "hoodie": "outerwear",
        "shoes": "shoes", "sneakers": "shoes", "boots": "shoes",
        "accessory": "accessory", "bag": "accessory", "hat": "accessory", "belt": "accessory",
    },
    "default_slot": "other",
    # Which slots form an outfit together. Symmetric pairings.
    "complementary_slots": {
        "top": {"bottom", "shoes", "outerwear", "accessory"},
        "bottom": {"top", "shoes", "outerwear", "accessory"},
        "full": {"shoes", "outerwear", "accessory"},        # a dress needs no top/bottom
        "outerwear": {"top", "bottom", "full", "shoes", "accessory"},
        "shoes": {"top", "bottom", "full", "outerwear", "accessory"},
        "accessory": {"top", "bottom", "full", "outerwear", "shoes"},
        "other": set(),
    },
    "same_slot_score": 0.0,        # two tops are not an outfit
    "noncomplementary_score": 0.25,
    # Color families (substring match against the free-text color).
    "neutral_families": {"black", "white", "grey", "gray", "beige", "tan", "camel",
                          "khaki", "cream", "ivory", "bone", "toffee", "cognac", "brown", "navy"},
    "color_families": {
        "black": ["black", "charcoal"],
        "white": ["white", "ivory", "cream", "bone"],
        "grey": ["grey", "gray", "heather"],
        "blue": ["blue", "navy", "indigo", "denim"],
        "green": ["green", "olive", "forest", "sage"],
        "red": ["red", "burgundy", "maroon", "wine"],
        "pink": ["pink", "rose", "blush"],
        "brown": ["brown", "tan", "camel", "khaki", "beige", "toffee", "cognac"],
        "yellow": ["yellow", "mustard", "gold"],
        "purple": ["purple", "lilac", "lavender"],
        "orange": ["orange", "rust"],
    },
    "color_scores": {"neutral": 0.9, "same_family": 0.7, "different": 0.45},
    # Ordinal formality scale; closeness scored by distance.
    "formality_order": ["casual", "smart casual", "business", "formal"],
    "formality_default_index": 1,
    # Weights for the weighted sum (need not sum to 1; output is renormalized).
    "weights": {"slot": 0.5, "color": 0.3, "formality": 0.2},
}


def _slot(category: str | None) -> str:
    if not category:
        return COMPAT_CONFIG["default_slot"]
    return COMPAT_CONFIG["category_to_slot"].get(category.strip().lower(), COMPAT_CONFIG["default_slot"])


def _slot_score(query_slot: str, cand_slot: str) -> float:
    if query_slot == cand_slot and query_slot != "accessory":
        return COMPAT_CONFIG["same_slot_score"]
    if cand_slot in COMPAT_CONFIG["complementary_slots"].get(query_slot, set()):
        return 1.0
    return COMPAT_CONFIG["noncomplementary_score"]


def _family(color: str) -> str | None:
    c = (color or "").strip().lower()
    if not c:
        return None
    for family, keywords in COMPAT_CONFIG["color_families"].items():
        if any(kw in c for kw in keywords):
            return family
    return None


def _is_neutral(color: str) -> bool:
    c = (color or "").strip().lower()
    return any(n in c for n in COMPAT_CONFIG["neutral_families"])


def _color_score(query_colors: list[str], cand_colors: list[str]) -> float:
    if not query_colors or not cand_colors:
        return COMPAT_CONFIG["color_scores"]["different"]
    best = 0.0
    for qc in query_colors:
        for cc in cand_colors:
            if _is_neutral(qc) or _is_neutral(cc):
                s = COMPAT_CONFIG["color_scores"]["neutral"]
            elif _family(qc) and _family(qc) == _family(cc):
                s = COMPAT_CONFIG["color_scores"]["same_family"]
            else:
                s = COMPAT_CONFIG["color_scores"]["different"]
            best = max(best, s)
    return best


def _formality_index(formality: str | None) -> int:
    order = COMPAT_CONFIG["formality_order"]
    if formality and formality.strip().lower() in order:
        return order.index(formality.strip().lower())
    return COMPAT_CONFIG["formality_default_index"]


def _formality_score(query_formality: str | None, cand_formality: str | None) -> float:
    order = COMPAT_CONFIG["formality_order"]
    span = max(1, len(order) - 1)
    diff = abs(_formality_index(query_formality) - _formality_index(cand_formality))
    return 1.0 - diff / span


def pair_score(query: dict[str, Any], candidate: dict[str, Any]) -> float:
    """Compatibility of two items in [0, 1]. Pure function over attributes."""
    w = COMPAT_CONFIG["weights"]
    total_w = sum(w.values())
    s = (
        w["slot"] * _slot_score(_slot(query.get("category")), _slot(candidate.get("category")))
        + w["color"] * _color_score(query.get("colors", []), candidate.get("colors", []))
        + w["formality"] * _formality_score(query.get("formality"), candidate.get("formality"))
    )
    return s / total_w


def score(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    item_id: str,
    k: int = 10,
) -> list[tuple[str, float]]:
    """Rank the user's OTHER owned items by how well they complete an outfit with the query."""
    query = db.get_item(conn, item_id)
    if query is None:
        return []
    scored: list[tuple[str, float]] = []
    for cand in db.list_items(conn, user_id):
        if cand["id"] == item_id:
            continue
        scored.append((cand["id"], pair_score(query, cand)))
    scored.sort(key=lambda t: t[1], reverse=True)
    return scored[:k]
