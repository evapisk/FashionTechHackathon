"""Three SEPARATE, composable scorers. Each is independent and tunable.

    score(...) -> list[(item_id, score)]   # score in [0, 1], higher = better

  - similarity     "more like this"  (cosine on image embeddings)
  - compatibility  "goes with this"  (rule-based over item attributes)
  - personalized   taste-vector proximity (mean / k-means of owned embeddings)

They are deliberately NOT merged: similarity and compatibility are different
signals (two black tees are similar but not an outfit; blazer + trousers are an
outfit but not similar). The orchestrator (recommend.py) blends them per mode.
"""
