# Recommendation Service (`recsys/`)

Reads the digitized closet (`items` in the shared `closet.db`) and returns ranked
recommendations. Concept borrowed from `mj703/Fashion-Recommendation-System`
(image embedding → approximate nearest-neighbour cosine search) but **not its
stack**: no Annoy/sklearn/Streamlit/TensorFlow. Vectors + cosine kNN run inside
our existing SQLite via **sqlite-vec**; embeddings come from a **swappable hosted
encoder**.

## The core design: two separate signals (never merged)

| Scorer | Question | How |
|---|---|---|
| **similarity** | "more like this" | cosine distance on image embeddings (shopping / gap-filling) |
| **compatibility** | "goes with this" | rule-based over `items` attributes (outfits) |
| **personalized** | "fits my taste" | cosine proximity to a taste vector (mean / k-means of owned embeddings) |

Two black tees are *similar* but not an outfit; a blazer + trousers are an
*outfit* but not similar — so these stay independent and the orchestrator blends
them per mode.

## Layout

```
recsys/
  config.py        DB path, encoder choice, EMBED_DIM, per-mode weights
  db.py            sqlite-vec connection + migration + cosine kNN helpers
  embed.py         Encoder interface; MockEncoder (offline) + JinaCLIPEncoder (hosted)
  scorers/
    similarity.py      cosine kNN vs a query item's embedding
    compatibility.py   slot/color/formality rules in one tunable COMPAT_CONFIG dict
    personalized.py    taste vector (mean or tiny numpy k-means)
  recommend.py     orchestrator: recommend(user_id, mode, item_id=None, k=10)
  backfill.py      bulk-embed items/candidates missing vectors
  scraping/        wide-net product scraper (SourceAdapter + Shopify /products.json)
  eval/            Phase 2 stub: Kaggle similarity sanity check
  app.py           FastAPI: /embed /recommend /scrape/shopify /embed/backfill
```

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # ENCODER=mock works with no keys
```

The migration (vec0 embedding tables + `candidate_products`) runs automatically
on first DB connection — no manual step.

## Run

```bash
# 1. embed the closet (mock encoder = offline, deterministic)
python -m recsys.backfill me

# 2. start the API
uvicorn recsys.app:app --reload --port 8000
```

```bash
# more-like-this for one item (shopping)
curl "localhost:8000/recommend?user_id=me&mode=similar&item_id=<ID>&k=5"
# build an outfit around one item (compatibility)
curl "localhost:8000/recommend?user_id=me&mode=outfit&item_id=<ID>&k=5"
# taste-ranked
curl "localhost:8000/recommend?user_id=me&mode=personalized&k=5"
```

## Encoder: mock vs hosted

- **`ENCODER=mock`** (default): deterministic offline vectors, no key. Lets the
  whole system run for plumbing/UI work. ⚠️ Similarity results are *random* under
  mock — the compatibility scorer is real; similarity needs a real encoder.
- **`ENCODER=jina`**: set `JINA_API_KEY`, uses `jina-clip-v2` (fashion-aware,
  Matryoshka-truncated to `EMBED_DIM=512`). This is the upgrade over the
  reference repo's ImageNet ResNet-50.
- **Local fashion-CLIP (torch)** is intentionally *not* installed (heavy, ~2-3 GB).
  To add it: implement the same `Encoder.encode` interface and select it in
  `embed.get_encoder()` — nothing else changes.

> Changing `EMBED_DIM` means re-running the migration (drop the `*_embeddings`
> tables) and re-embedding, since the vec0 columns are a fixed width.

## Wide-net scraping (small brands)

Casts a **wide, shallow** net over many indie brands rather than deep-crawling a
few big ones. Most small labels run Shopify, which exposes a public
`/products.json` — so "add a brand" = "add a store URL", no HTML parsing.

```bash
curl -X POST "localhost:8000/scrape/shopify"          # uses the seed brand list
python -m recsys.backfill                              # embed the scraped candidates
curl "localhost:8000/recommend?...&pool=candidates"    # recommend FROM the catalog
```

Edit `recsys/scraping/brands.py` to widen the net. **Verify each store is Shopify
and ToS/robots-friendly before scraping** — that list is example input only.
Add a non-Shopify source by subclassing `SourceAdapter` in `recsys/scraping/`.

## Phase 2 eval (stub)

`python -m recsys.eval.kaggle_eval --dir <kaggle-dir> --limit 200` loads images
from the Kaggle *Fashion Product Images (Small)* dataset into a test inventory,
embeds them, and prints top-5 neighbours for a few queries. Meaningful only with
`ENCODER=jina`; see the module docstring for the manual download step.
