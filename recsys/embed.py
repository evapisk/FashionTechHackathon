"""Image encoder behind a swappable interface.

    Encoder.encode(image) -> list[float]

`image` is either an image URL (str) or raw image bytes. Two implementations:

  - MockEncoder  : deterministic offline vectors. No API key, no network, no
                   torch. Lets the whole pipeline + scorers + endpoints run today
                   for plumbing/tests. NOTE: vectors are pseudo-random per image,
                   so they do NOT capture real visual similarity — swap to a real
                   encoder before trusting similarity quality.
  - JinaCLIPEncoder : hosted, fashion-aware CLIP (jina-clip-v2) over HTTP. Light
                   deps (httpx only). Encodes style, not just generic pixels —
                   the upgrade over the reference repo's ImageNet ResNet-50.

Heavy-dependency note: a fully LOCAL encoder (fashion-CLIP via torch, ~2-3 GB)
is intentionally NOT wired in. To add it, implement this same `encode` interface
in a new class and select it in `get_encoder()`. Nothing else changes.
"""
from __future__ import annotations

import base64
import hashlib
from typing import Protocol, Union

import httpx
import numpy as np

from . import config

ImageInput = Union[str, bytes]


def _l2_normalize(vec: np.ndarray) -> list[float]:
    norm = float(np.linalg.norm(vec))
    if norm == 0.0:
        return vec.astype(np.float32).tolist()
    return (vec / norm).astype(np.float32).tolist()


class Encoder(Protocol):
    name: str
    dim: int

    def encode(self, image: ImageInput) -> list[float]:
        ...


class MockEncoder:
    """Deterministic pseudo-embeddings derived from the image's bytes/URL."""

    name = "mock"

    def __init__(self, dim: int = config.EMBED_DIM) -> None:
        self.dim = dim

    def encode(self, image: ImageInput) -> list[float]:
        material = image.encode("utf-8") if isinstance(image, str) else image
        seed = int.from_bytes(hashlib.sha256(material).digest()[:8], "big")
        rng = np.random.default_rng(seed)
        return _l2_normalize(rng.standard_normal(self.dim))


class JinaCLIPEncoder:
    """Hosted multimodal embeddings via the Jina embeddings API."""

    name = "jina"
    _URL = "https://api.jina.ai/v1/embeddings"

    def __init__(self, dim: int = config.EMBED_DIM) -> None:
        if not config.JINA_API_KEY:
            raise RuntimeError("ENCODER=jina but JINA_API_KEY is not set (see .env.example).")
        self.dim = dim
        self.model = config.JINA_MODEL

    def encode(self, image: ImageInput) -> list[float]:
        # Jina accepts an image URL directly, or base64 bytes.
        if isinstance(image, str):
            image_value = image
        else:
            image_value = base64.b64encode(image).decode("ascii")

        payload = {
            "model": self.model,
            "dimensions": self.dim,  # Matryoshka truncation to EMBED_DIM
            "normalized": True,
            "input": [{"image": image_value}],
        }
        headers = {"Authorization": f"Bearer {config.JINA_API_KEY}"}
        resp = httpx.post(self._URL, json=payload, headers=headers, timeout=60.0)
        resp.raise_for_status()
        data = resp.json()
        vec = data["data"][0]["embedding"]
        if len(vec) != self.dim:
            raise ValueError(f"Jina returned dim {len(vec)}, expected {self.dim}.")
        return _l2_normalize(np.asarray(vec, dtype=np.float32))


def get_encoder() -> Encoder:
    """Select the encoder from config.ENCODER."""
    if config.ENCODER == "jina":
        return JinaCLIPEncoder()
    return MockEncoder()
