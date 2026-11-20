"""Embedding + reranking ports and their adapters."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from pathlib import Path
from typing import Protocol

import numpy as np


class Embedder(Protocol):
    name: str
    dim: int

    async def embed_passages(self, texts: list[str]) -> list[np.ndarray]: ...
    async def embed_query(self, text: str) -> np.ndarray: ...


class Reranker(Protocol):
    async def rerank(self, query: str, docs: list[str]) -> list[float]: ...


class FastEmbedEmbedder:
    """Local ONNX embeddings; nothing leaves the machine."""

    def __init__(self, model: str, dim: int, cache_dir: Path):
        from fastembed import TextEmbedding

        self.name = model
        self.dim = dim
        self._model = TextEmbedding(model, cache_dir=str(cache_dir))

    async def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        if not texts:
            return []
        vecs = await asyncio.to_thread(lambda: list(self._model.passage_embed(texts, batch_size=32)))
        self._check(vecs[0])
        return vecs

    async def embed_query(self, text: str) -> np.ndarray:
        vec = await asyncio.to_thread(lambda: next(iter(self._model.query_embed([text]))))
        self._check(vec)
        return vec

    def _check(self, vec: np.ndarray) -> None:
        if len(vec) != self.dim:
            raise RuntimeError(
                f"{self.name} returns {len(vec)}-d vectors but the database expects {self.dim}; "
                "set JARVIS_EMBED_DIM to match before the first migration"
            )


class FastEmbedReranker:
    def __init__(self, model: str, cache_dir: Path):
        from fastembed.rerank.cross_encoder import TextCrossEncoder

        self._model = TextCrossEncoder(model, cache_dir=str(cache_dir))

    async def rerank(self, query: str, docs: list[str]) -> list[float]:
        if not docs:
            return []
        return await asyncio.to_thread(lambda: [float(s) for s in self._model.rerank(query, docs)])


class HashEmbedder:
    """Deterministic bag-of-words hashing embedder for tests and offline dev (JARVIS_EMBED_MODEL=hash)."""

    name = "hash"

    def __init__(self, dim: int):
        self.dim = dim

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        for tok in re.findall(r"\w+", text.lower()):
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            v[h % self.dim] += 1.0
        norm = math.sqrt(float((v * v).sum())) or 1.0
        v /= norm
        if not v.any():
            v[0] = 1.0  # pgvector cosine distance is undefined for zero vectors
        return v

    async def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str) -> np.ndarray:
        return self._vec(text)
