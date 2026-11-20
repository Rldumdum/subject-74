import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Values come from env vars (JARVIS_*) or .env."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="JARVIS_", extra="ignore")

    data_dir: Path = Path("data")

    # Database. Leave database_url empty to run an embedded Postgres + pgvector (pgserver)
    # under data_dir/pg. database_url is the owner/admin URL used for migrations;
    # app_database_url is the restricted runtime role that row-level security applies to.
    database_url: str | None = None
    app_database_url: str | None = None
    app_db_role: str = "jarvis_app"

    # Embeddings / reranking (local ONNX models via fastembed). The vector column size is
    # fixed by the first migration, so changing embed_model to one with a different
    # dimension needs a re-embed.
    embed_model: str = "BAAI/bge-small-en-v1.5"
    embed_dim: int = 384
    rerank_model: str | None = "Xenova/ms-marco-MiniLM-L-6-v2"

    # LLM. "claude-code" runs the local Claude Code CLI with your existing login (no API key);
    # "anthropic" calls the Messages API with ANTHROPIC_API_KEY (native citations, lower latency).
    llm_provider: Literal["claude-code", "anthropic"] = "claude-code"
    claude_cli_path: str | None = None  # default: the CLI bundled with claude-agent-sdk
    anthropic_api_key: str | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    llm_model: str = "claude-opus-5-5"
    llm_effort: str = "medium"  # low | medium | high | xhigh | max
    llm_max_tokens: int = 16000

    # Retrieval
    retrieval_candidates: int = 40
    retrieval_top_k: int = 8
    # Chunks the cross-encoder scores below this are not sent to the LLM (ms-marco logits:
    # relevant passages score > 0, unrelated ones around -10). None disables the floor.
    rerank_min_score: float | None = -6.0
    history_messages: int = 20

    # Ingestion
    chunk_target_chars: int = 1400
    max_upload_mb: int = 500  # uploads stream to disk, so this is a policy limit, not a memory one
    # OCR (local RapidOCR): scanned pages, figures inside documents, and uploaded images.
    ocr_enabled: bool = True
    ocr_min_score: float = 0.5  # drop recognised lines below this confidence
    ocr_dpi: int = 200  # page render resolution for OCR
    figure_min_px: int = 200  # ignore smaller images (logos, icons)
    figure_min_area: float = 0.02  # ... and images covering less of the page than this

    # Web
    cors_origins: list[str] = ["http://localhost:3500", "http://127.0.0.1:3500"]
    secret_key: str | None = None  # signs file links; generated into data_dir/.secret if unset
    file_link_ttl_seconds: int = 900

    # Ops
    run_worker_in_api: bool = True
    monthly_token_budget: int = 0  # per tenant, input+output tokens; 0 = unlimited
    host: str = "127.0.0.1"
    port: int = 8100

    @property
    def blob_dir(self) -> Path:
        return self.data_dir / "blobs"

    @property
    def model_cache_dir(self) -> Path:
        return self.data_dir / "models"

    def signing_key(self) -> bytes:
        if self.secret_key:
            return self.secret_key.encode()
        path = self.data_dir / ".secret"
        if not path.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(secrets.token_urlsafe(48), encoding="utf-8")
        return path.read_text(encoding="utf-8").strip().encode()


@lru_cache
def get_settings() -> Settings:
    return Settings()
