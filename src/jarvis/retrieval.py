"""Hybrid retrieval: pgvector + Postgres full-text, fused with reciprocal rank fusion, then reranked."""

from __future__ import annotations

import re
from uuid import UUID

from jarvis.adapters.embeddings import Embedder, Reranker
from jarvis.db import Database
from jarvis.domain import Retrieved

_STOPWORDS = frozenset(
    """a an and are as at be but by can could did do does for from had has have how i if in into is it its
    me my of on or our please should so than that the their them then there these they this to was we were
    what when where which who whom why will with would you your about tell know""".split()
)

_SEARCH = """
with vec as (
  select id, row_number() over (order by dist) as r from (
    select id, embedding <=> $1 as dist from chunks
    where tenant_id = $2
      and ($3::text[] is null or source_kind = any($3))
      and ($4::uuid is null or source_id <> $4)
    order by embedding <=> $1
    limit $5
  ) v
),
kw as (
  select id, row_number() over (order by rank desc) as r from (
    select id, ts_rank_cd(fts, to_tsquery('simple', $6)) as rank from chunks
    where $6::text is not null
      and fts @@ to_tsquery('simple', $6)
      and tenant_id = $2
      and ($3::text[] is null or source_kind = any($3))
      and ($4::uuid is null or source_id <> $4)
    order by rank desc
    limit $5
  ) k
),
fused as (
  select id, sum(1.0 / (60 + r)) as score from (select * from vec union all select * from kw) u group by id
)
select c.id, c.source_id, c.source_kind, c.context, c.body, c.blocks, c.meta, s.title, f.score
from fused f
join chunks c on c.id = f.id
join sources s on s.id = c.source_id
order by f.score desc
limit $5
"""


_QUESTION_START = (
    r"(?:what|what's|whats|how|when|where|who|whom|which|why|is|are|was|were|does|do|did|can|could|"
    r"should|will|would|tell|list|give|show|find|remind)\b"
)
_SPLIT = re.compile(rf"(?<=[?!])\s+|;\s*|,?\s+(?:and|also|plus|then)\s+(?={_QUESTION_START})", re.IGNORECASE)


def split_question(text: str, max_parts: int = 4) -> list[str]:
    """Split a multi-part question into sub-questions ("X, and what's Y?" -> ["X", "what's Y?"]).

    A cross-encoder scores the whole query against each passage, so a passage that answers only
    one part of a compound question scores badly and gets cut. Retrieving per part fixes that.
    """
    parts = [p.strip(" ,") for p in _SPLIT.split(text.strip()) if p and len(p.split()) >= 3]
    return parts[:max_parts] if len(parts) > 1 else [text]


def keyword_query(text: str) -> str | None:
    """OR-query of meaningful words; `\\w+` tokens only, so it's safe for to_tsquery."""
    seen: dict[str, None] = {}
    for tok in re.findall(r"\w+", text.lower()):
        if len(tok) > 1 and tok not in _STOPWORDS:
            seen.setdefault(tok)
    return " | ".join(list(seen)[:24]) or None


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
        found: dict[UUID, Retrieved] = {}
        async with self.db.tenant(tenant_id) as conn:
            for q in queries:
                qvec = await self.embedder.embed_query(q)
                rows = await conn.fetch(
                    _SEARCH, qvec, tenant_id, kinds, exclude_source_id, self.candidates, keyword_query(q)
                )
                for r in rows:
                    hit = found.get(r["id"])
                    if hit is None:
                        found[r["id"]] = _to_hit(r)
                    else:
                        hit.score = max(hit.score, float(r["score"]))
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


def _to_hit(r) -> Retrieved:
    return Retrieved(
        chunk_id=r["id"],
        source_id=r["source_id"],
        source_kind=r["source_kind"],
        source_title=r["title"],
        context=r["context"],
        body=r["body"],
        blocks=r["blocks"],
        meta=r["meta"],
        score=float(r["score"]),
    )
