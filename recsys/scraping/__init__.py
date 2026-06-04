"""Wide-net product scraping framework.

Goal: cast a WIDE, shallow net over many small/indie brands (not a deep crawl of
a few big ones). Each source is a pluggable `SourceAdapter` that yields
`CandidateProduct`s into the source-agnostic `candidate_products` catalog, which
the recommender can then rank against (shopping / gap-filling).

First adapter: Shopify `/products.json` — most indie brands run Shopify and
expose this public JSON endpoint, so "add a brand" == "add a store URL", with no
fragile HTML parsing.
"""
