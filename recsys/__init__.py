"""Recommendation analysis service for the wardrobe app.

Reads the user's digitized closet (the `items` table in the shared SQLite db)
and returns ranked recommendations. Vector storage + cosine kNN run inside the
same SQLite file via sqlite-vec. Image embeddings come from a swappable encoder
(hosted multimodal API by default; see embed.py).

Two intentionally SEPARATE, composable signals (do not merge):
  - similarity     "more like this"  -> cosine distance on image embeddings
  - compatibility  "goes with this"  -> rule-based over item attributes
"""
