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
    signature: str  # identifies the passage-vector space (model + passage prefix); stored in the DB

    async def embed_passages(self, texts: list[str]) -> list[np.ndarray]: ...
    async def embed_query(self, text: str) -> np.ndarray: ...


class Reranker(Protocol):
    async def rerank(self, query: str, docs: list[str]) -> list[float]: ...


_BGE_QUERY = "Represent this sentence for searching relevant passages: "

# (model-name prefix, query prefix, passage prefix). Asymmetric retrieval models are trained
# with these instructions; leaving them out measurably hurts recall. fastembed's
# query_embed()/passage_embed() do NOT add them for these models, so we do.
_PREFIXES: list[tuple[str, str, str]] = [
    ("baai/bge-m3", "", ""),
    ("baai/bge-", _BGE_QUERY, ""),  # bge-*-en-v1.5
    ("snowflake/snowflake-arctic-embed", _BGE_QUERY, ""),
    ("mixedbread-ai/mxbai-embed", _BGE_QUERY, ""),
    ("intfloat/", "query: ", "passage: "),  # e5 / multilingual-e5
    ("nomic-ai/nomic-embed-text", "search_query: ", "search_document: "),
]


def prefixes_for(model: str) -> tuple[str, str]:
    m = model.lower()
    for name, q, p in _PREFIXES:
        if m.startswith(name):
            return q, p
    return "", ""


class FastEmbedEmbedder:
    """Local ONNX embeddings; nothing leaves the machine. Vectors are L2-normalised."""

    def __init__(self, model: str, dim: int, cache_dir: Path):
        from fastembed import TextEmbedding

        self.name = model
        self.dim = dim
        self.query_prefix, self.passage_prefix = prefixes_for(model)
        self.signature = f"{model}|passage:{self.passage_prefix!r}"
        self._model = TextEmbedding(model, cache_dir=str(cache_dir))
        self._max_tokens = _max_tokens(self._model)

    async def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        if not texts:
            return []
        texts = [self.passage_prefix + t for t in texts]
        vecs = await asyncio.to_thread(lambda: list(self._model.embed(texts, batch_size=32)))
        self._check(vecs[0])
        return vecs

    async def embed_query(self, text: str) -> np.ndarray:
        vec = await asyncio.to_thread(lambda: next(iter(self._model.embed([self.query_prefix + text]))))
        self._check(vec)
        return vec

    def truncated(self, texts: list[str]) -> int:
        """How many passages exceed the model's context and get cut (their tail isn't searchable)."""
        tok = getattr(getattr(self._model, "model", None), "tokenizer", None)
        if tok is None or not self._max_tokens:
            return 0
        return sum(1 for e in tok.encode_batch([self.passage_prefix + t for t in texts]) if sum(e.attention_mask) >= self._max_tokens)

    def _check(self, vec: np.ndarray) -> None:
        if len(vec) != self.dim:
            raise RuntimeError(
                f"{self.name} returns {len(vec)}-d vectors but the database expects {self.dim}; "
                "set SUBJECT74_EMBED_DIM to match (then run `subject74 reembed`)"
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
    """Deterministic bag-of-words hashing embedder for tests and offline dev (SUBJECT74_EMBED_MODEL=hash)."""

    name = "hash"

    def __init__(self, dim: int):
        self.dim = dim
        self.signature = "hash"

    def _vec(self, text: str) -> np.ndarray:
        v = np.zeros(self.dim, dtype=np.float32)
        for tok in re.findall(r"\w+", text.lower()):
            h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
            v[h % self.dim] += 1.0
        norm = math.sqrt(float((v * v).sum())) or 1.0
        v /= norm
        if not v.any():
            v[0] = 1.0  # cosine similarity is undefined for zero vectors
        return v

    async def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str) -> np.ndarray:
        return self._vec(text)


def _max_tokens(model) -> int:
    tok = getattr(getattr(model, "model", None), "tokenizer", None)
    trunc = getattr(tok, "truncation", None) if tok is not None else None
    return int(trunc["max_length"]) if trunc else 0
