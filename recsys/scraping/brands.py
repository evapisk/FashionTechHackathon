"""Seed list of small / independent brand storefronts for the wide net.

This is the knob that makes the net WIDE: add a domain, get a brand. Keep it to
smaller/indie labels rather than mega-retailers (that's the product intent).

NOTE: these are EXAMPLE domains to get you started — before scraping any of them,
verify (a) it actually serves /products.json (i.e. it's on Shopify) and (b) its
robots.txt / Terms of Service permit it. Treat this list as untrusted input.
"""

# Curated starter set — verify each before relying on it (see note above).
SMALL_BRAND_STORES: list[str] = [
    # TODO: verify each is Shopify + ToS-friendly before enabling.
    "https://www.colorfulstandard.com",
    "https://kotn.com",
    "https://www.organicbasics.com",
    "https://asket.com",
    "https://wearpact.com",
]
