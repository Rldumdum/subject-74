"""Composition root: builds adapters from settings and wires services together."""

from __future__ import annotations

import asyncio
import logging
import os

from jarvis.adapters.blobstore import LocalBlobStore
from jarvis.adapters.embeddings import Embedder, FastEmbedEmbedder, FastEmbedReranker, HashEmbedder, Reranker
from jarvis.adapters.llm import ChatLLM, ClaudeLLM
from jarvis.chat import ChatService
from jarvis.config import Settings
from jarvis.db import Database, migrate, resolve_database_urls
from jarvis.ingestion.ocr import OcrEngine
from jarvis.ingestion.parsers import ParseOptions
from jarvis.ingestion.pipeline import IngestionPipeline
from jarvis.jobs import Worker
from jarvis.retrieval import Retriever
from jarvis.sources import SourceService

log = logging.getLogger(__name__)


class Container:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        admin_url: str,
        embedder: Embedder,
        llm: ChatLLM,
        reranker: Reranker | None = None,
    ):
        self.settings = settings
        self.db = db
        self.admin_url = admin_url
        self.blobs = LocalBlobStore(settings.blob_dir)
        self.embedder = embedder
        self.llm = llm
        self.retriever = Retriever(
            db,
            embedder,
            reranker,
            candidates=settings.retrieval_candidates,
            top_k=settings.retrieval_top_k,
            rerank_min_score=settings.rerank_min_score,
        )
        self.sources = SourceService(db, self.blobs)
        self.pipeline = IngestionPipeline(
            db,
            self.blobs,
            embedder,
            settings.chunk_target_chars,
            ParseOptions(
                ocr=OcrEngine(settings.ocr_min_score) if settings.ocr_enabled else None,
                render_dpi=settings.ocr_dpi,
                figure_min_px=settings.figure_min_px,
                figure_min_area=settings.figure_min_area,
            ),
        )
        self.chat = ChatService(
            db, self.retriever, llm, settings.history_messages, settings.monthly_token_budget
        )
        self.worker = Worker(
            db, {"ingest_source": self.pipeline.ingest_source, "index_turn": self.pipeline.index_turn}
        )

    @classmethod
    async def build(cls, settings: Settings) -> Container:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        admin_url, app_url = await asyncio.to_thread(resolve_database_urls, settings)
        await migrate(admin_url, settings)
        db = Database(app_url)
        await db.connect()
        embedder, reranker = await asyncio.to_thread(_load_models, settings)
        llm: ChatLLM
        if settings.llm_provider == "claude-code":
            from jarvis.adapters.claude_code import ClaudeCodeLLM

            llm = ClaudeCodeLLM(
                settings.llm_model, settings.llm_effort, settings.data_dir / "claude-code-cwd", settings.claude_cli_path
            )
            log.info("LLM: Claude Code CLI (%s), using its existing login", settings.llm_model)
        else:
            if not (settings.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY")):
                log.warning("No ANTHROPIC_API_KEY configured: ingestion and search work, chat answers will fail.")
            llm = ClaudeLLM(settings.llm_model, settings.llm_effort, settings.llm_max_tokens, settings.anthropic_api_key)
        return cls(settings, db, admin_url, embedder, llm, reranker)

    async def close(self) -> None:
        await self.db.close()


def _load_models(settings: Settings) -> tuple[Embedder, Reranker | None]:
    if settings.embed_model == "hash":
        return HashEmbedder(settings.embed_dim), None
    log.info("loading embedding model %s (first run downloads it)", settings.embed_model)
    embedder = FastEmbedEmbedder(settings.embed_model, settings.embed_dim, settings.model_cache_dir)
    reranker = None
    if settings.rerank_model:
        log.info("loading reranker %s", settings.rerank_model)
        reranker = FastEmbedReranker(settings.rerank_model, settings.model_cache_dir)
    return embedder, reranker
