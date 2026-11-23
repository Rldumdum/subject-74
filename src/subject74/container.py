"""Composition root: builds adapters from settings and wires services together."""

from __future__ import annotations

import asyncio
import logging
import os

from yanna.adapters.blobstore import LocalBlobStore
from yanna.adapters.embeddings import Embedder, FastEmbedEmbedder, FastEmbedReranker, HashEmbedder, Reranker
from yanna.adapters.llm import ChatLLM, ClaudeLLM
from yanna.chat import ChatService
from yanna.config import Settings
from yanna.db import Database
from yanna.ingestion.ocr import OcrEngine
from yanna.ingestion.parsers import ParseOptions
from yanna.ingestion.pipeline import IngestionPipeline
from yanna.jobs import Worker
from yanna.retrieval import Retriever
from yanna.sources import SourceService

log = logging.getLogger(__name__)


class Container:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        embedder: Embedder,
        llm: ChatLLM,
        reranker: Reranker | None = None,
        voice_llm: ChatLLM | None = None,
    ):
        self.settings = settings
        self.db = db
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
            db, self.retriever, llm, settings.history_messages, settings.monthly_token_budget, voice_llm
        )
        self._transcriber = None
        self.worker = Worker(
            db, {"ingest_source": self.pipeline.ingest_source, "index_turn": self.pipeline.index_turn}
        )

    @property
    def transcriber(self):
        """Groq Whisper with local fallback, or local Whisper only (loaded on first use; the
        model is downloaded once into data/models)."""
        if self._transcriber is None:
            from yanna.voice.whisper import make_transcriber

            self._transcriber = make_transcriber(self.settings)
        return self._transcriber

    @classmethod
    async def build(cls, settings: Settings, *, check_embedding: bool = True) -> Container:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        embedder, reranker = await asyncio.to_thread(_load_models, settings)
        db = Database(
            settings.mongodb_uri, settings.mongodb_db, embed_dim=settings.embed_dim, embed_signature=embedder.signature
        )
        await db.connect(check_embedding=check_embedding)
        llm, voice_llm = _build_llms(settings)
        return cls(settings, db, embedder, llm, reranker, voice_llm)

    async def close(self) -> None:
        await self.db.close()


def _build_llms(settings: Settings) -> tuple[ChatLLM, ChatLLM]:
    if settings.llm_provider == "claude-code":
        from yanna.adapters.claude_code import ClaudeCodeLLM

        workdir = settings.data_dir / "claude-code-cwd"
        llm = ClaudeCodeLLM(settings.llm_model, settings.llm_effort, workdir, settings.claude_cli_path)
        voice = ClaudeCodeLLM(settings.voice_llm_model, settings.voice_llm_effort, workdir, settings.claude_cli_path)
        log.info("LLM: Claude Code CLI (%s; voice %s), using its existing login", settings.llm_model, settings.voice_llm_model)
        return llm, voice
    if not (settings.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY")):
        log.warning("No ANTHROPIC_API_KEY configured: ingestion and search work, chat answers will fail.")
    llm = ClaudeLLM(settings.llm_model, settings.llm_effort, settings.llm_max_tokens, settings.anthropic_api_key)
    voice = ClaudeLLM(settings.voice_llm_model, settings.voice_llm_effort, 2000, settings.anthropic_api_key)
    return llm, voice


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
