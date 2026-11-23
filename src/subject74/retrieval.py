"""Hybrid retrieval: Atlas Vector Search + MongoDB text search, fused with reciprocal rank fusion, then reranked."""

from __future__ import annotations

import asyncio
import re
from typing import Any
from uuid import UUID

from subject74.adapters.embeddings import Embedder, Reranker
from subject74.db import Database
from subject74.domain import Retrieved

_STOPWORDS = frozenset(
    """a an and are as at be but by can could did do does for from had has have how i if in into is it its
    me my of on or our please should so than that the their them then there these they this to was we were
    what when where which who whom why will with would you your about tell know""".split()
)

_QUESTION_START = (
    r"(?:what|what's|whats|how|when|where|who|whom|which|why|is|are|was|were|does|do|did|can|could|"
    r"should|will|would|tell|list|give|show|find|remind)\b"
)
_SPLIT = re.compile(rf"(?<=[?!])\s+|;\s*|,?\s+(?:and|also|plus|then)\s+(?={_QUESTION_START})", re.IGNORECASE)

RRF_K = 60


def split_question(text: str, max_parts: int = 4) -> list[str]:
    """Split a multi-part question into sub-questions ("X, and what's Y?" -> ["X", "what's Y?"]).

    A cross-encoder scores the whole query against each passage, so a passage that answers only
    one part of a compound question scores badly and gets cut. Retrieving per part fixes that.
    """
    parts = [p.strip(" ,") for p in _SPLIT.split(text.strip()) if p and len(p.split()) >= 3]
    return parts[:max_parts] if len(parts) > 1 else [text]


def keyword_terms(text: str) -> list[str]:
    """Meaningful words, OR-ed by $text. Word tokens only: no quotes or negations reach the query."""
    seen: dict[str, None] = {}
    for tok in re.findall(r"\w+", text.lower()):
        if len(tok) > 1 and tok not in _STOPWORDS:
            seen.setdefault(tok)
    return list(seen)[:24]


def rrf(*rankings: list[dict[str, Any]]) -> list[tuple[dict[str, Any], float]]:
    """Reciprocal rank fusion of best-first result lists (documents keyed by _id)."""
    scores: dict[Any, float] = {}
    docs: dict[Any, dict[str, Any]] = {}
    for ranking in rankings:
        for rank, doc in enumerate(ranking, 1):
            scores[doc["_id"]] = scores.get(doc["_id"], 0.0) + 1.0 / (RRF_K + rank)
            docs.setdefault(doc["_id"], doc)
    return sorted(((docs[i], s) for i, s in scores.items()), key=lambda x: x[1], reverse=True)


class Retriever:
    def __init__(
        self,
        db: Database,
        embedder: Embedder,
        reranker: Reranker | None = None,
        candidates: int = 40,
        top_k: int = 8,
        rerank_min_score: float | None = None,
    ):
        self.db = db
        self.embedder = embedder
        self.reranker = reranker
        self.candidates = candidates
        self.top_k = top_k
        self.rerank_min_score = rerank_min_score

    async def candidates_for(
        self,
        tenant_id: UUID,
        query: str,
        *,
        kinds: list[str] | None = None,
        exclude_source_id: UUID | None = None,
    ) -> list[tuple[dict[str, Any], float]]:
        """One hybrid search: vector and keyword legs run concurrently, then RRF."""
        tdb = self.db.tenant(tenant_id)
        qvec = await self.embedder.embed_query(query)
        vec, kw = await asyncio.gather(
            tdb.vector_search(qvec, self.candidates, kinds=kinds, exclude_source_id=exclude_source_id),
            tdb.text_search(keyword_terms(query), self.candidates, kinds=kinds, exclude_source_id=exclude_source_id),
        )
        return rrf(vec, kw)[: self.candidates]

    async def search(
        self,
        tenant_id: UUID,
        query: str,
        *,
        kinds: list[str] | None = None,
        exclude_source_id: UUID | None = None,
        top_k: int | None = None,
    ) -> list[Retrieved]:
        top_k = top_k or self.top_k
        parts = split_question(query)
        queries = [query, *parts] if len(parts) > 1 else [query]

        # Candidates: hybrid search for the full question and for each part, merged.
        results = await asyncio.gather(
            *(self.candidates_for(tenant_id, q, kinds=kinds, exclude_source_id=exclude_source_id) for q in queries)
        )
        source_ids = {d["source_id"] for fused in results for d, _ in fused}
        titles: dict[UUID, str] = {}
        if source_ids:
            async for s in self.db.tenant(tenant_id).sources.find({"_id": {"$in": list(source_ids)}}, {"title": 1}):
                titles[s["_id"]] = s["title"]
        found: dict[UUID, Retrieved] = {}
        for fused in results:
            for doc, score in fused:
                if doc["source_id"] not in titles:
                    continue  # source deleted while we searched
                hit = found.get(doc["_id"])
                if hit is None:
                    found[doc["_id"]] = _to_hit(doc, titles[doc["source_id"]], score)
                else:
                    hit.score = max(hit.score, score)
        hits = list(found.values())
        if not hits:
            return []
        if not self.reranker:
            return sorted(hits, key=lambda h: h.score, reverse=True)[:top_k]

        # Rerank every candidate against each part; a chunk keeps its best score.
        texts = [f"{h.context}\n{h.body}" for h in hits]
        per_part = [await self.reranker.rerank(p, texts) for p in parts]
        floor = self.rerank_min_score
        rankings: list[list[Retrieved]] = []
        for scores in per_part:
            ranked = sorted(zip(scores, range(len(hits)), strict=True), reverse=True)
            rankings.append([hits[i] for s, i in ranked if floor is None or s >= floor])
        for i, h in enumerate(hits):
            h.score = max(scores[i] for scores in per_part)

        # Interleave the parts' rankings so every sub-question gets its best sources in.
        out: list[Retrieved] = []
        seen: set[UUID] = set()
        for rank in range(max((len(r) for r in rankings), default=0)):
            for ranking in rankings:
                if rank < len(ranking) and ranking[rank].chunk_id not in seen:
                    seen.add(ranking[rank].chunk_id)
                    out.append(ranking[rank])
        return out[:top_k]


def _to_hit(d: dict[str, Any], title: str, score: float) -> Retrieved:
    return Retrieved(
        chunk_id=d["_id"],
        source_id=d["source_id"],
        source_kind=d["source_kind"],
        source_title=title,
        context=d.get("context", ""),
        body=d["body"],
        blocks=d["blocks"],
        meta=d.get("meta") or {},
        score=score,
    )
