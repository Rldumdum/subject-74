import secrets
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Values come from env vars (SUBJECT74_*) or .env."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="SUBJECT74_", extra="ignore")

    data_dir: Path = Path("data")

    # MongoDB (Atlas). Chunks, conversations and memories live here; Atlas Vector Search does
    # the ANN search. Original files stay in data_dir/blobs (the free M0 tier has 512 MB).
    mongodb_uri: str = "mongodb://localhost:27017"
    mongodb_db: str = "subject74"

    # Embeddings / reranking (local ONNX models via fastembed). The Atlas vector index is
    # created with embed_dim; switching to a model with another dimension or prefix scheme
    # needs `subject74 reembed`. Query/passage prefixes are applied per model family
    # (see adapters/embeddings.py) - fastembed does not add them itself.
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
    # Voice turns favour latency: a faster model and lower effort, spoken-style answers.
    voice_llm_model: str = "claude-haiku-5-5"
    voice_llm_effort: str = "low"

    # Speech-to-text. "auto" uses Whisper on Groq's free tier when GROQ_API_KEY is set (falling
    # back to local Whisper while rate-limited or offline); otherwise local Whisper only.
    stt_provider: Literal["auto", "groq", "local"] = "auto"
    groq_api_key: str | None = Field(default=None, validation_alias="GROQ_API_KEY")
    groq_whisper_model: str = "whisper-large-v3-turbo"
    # Local Whisper (faster-whisper). "small" is multilingual (English, Filipino, ...); use
    # "base" for speed or "medium"/"large-v3-turbo" for accuracy.
    whisper_model: str = "small"
    whisper_device: str = "cpu"  # cpu | cuda | auto
    whisper_compute_type: str = "int8"  # int8 on CPU; float16 / int8_float16 on CUDA
    whisper_language: str | None = None  # None = auto-detect
    max_audio_mb: int = 25

    # Tools that act on this machine with its owner's logins: open pages in the browser, GitHub via
    # the gh CLI, and the MCP servers in mcp_config (e.g. Playwright). Only these accounts (emails)
    # get them; everyone else gets the safe tools (profile, artifacts, PDFs) only.
    host_tools_users: list[str] = []
    mcp_config: Path = Path("mcp.json")
    github_cli: str = "gh"

    # LiveKit voice agent. Defaults match `subject74 livekit` (local livekit-server --dev).
    livekit_url: str = "ws://127.0.0.1:7880"
    livekit_api_key: str = "devkey"
    livekit_api_secret: str = "secret"
    livekit_agent_name: str = "subject74"
    voice_stt: Literal["whisper", "deepgram"] = "whisper"
    deepgram_api_key: str | None = Field(default=None, validation_alias="DEEPGRAM_API_KEY")
    deepgram_tts_model: str = "aura-2-thalia-en"
    deepgram_stt_model: str = "nova-3"
    # While an answer is on its way, a fast model on Groq (GROQ_API_KEY) writes casual small talk
    # about the question so the call never goes quiet; the question text is sent to Groq for it.
    # Empty = canned lines only.
    voice_smalltalk_model: str = "qwen/qwen3.8-27b"
    voice_session_hours: int = 12
    voice_agent_port: int = 8181  # the agent worker's health/debug HTTP server

    # Retrieval
    retrieval_candidates: int = 40
    retrieval_top_k: int = 8
    # Chunks the cross-encoder scores below this are not sent to the LLM (ms-marco logits:
    # relevant passages score > 0, unrelated ones around -10). None disables the floor.
    rerank_min_score: float | None = -6.0
    history_messages: int = 20
    # Seconds of quiet after a conversation before Subject 74 updates what she knows about the user.
    profile_update_delay_s: int = 90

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
    api_url: str = "http://127.0.0.1:8100"  # how the voice agent reaches this API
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
