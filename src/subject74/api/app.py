"""HTTP API + chat UI."""

# No `from __future__ import annotations` here: FastAPI must see the real Annotated
# dependency types that are defined inside create_app().
import asyncio
import hashlib
import hmac
import json
import logging
import mimetypes
import time
from contextlib import asynccontextmanager
from typing import Annotated, Any
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from subject74.accounts import authenticate, issue_voice_grant
from subject74.chat import BudgetExceeded, ConversationNotFound
from subject74.config import Settings, get_settings
from subject74.container import Container
from subject74.domain import User
from subject74.sources import FileTooLarge, UnsupportedFile

log = logging.getLogger(__name__)


class NoteIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=2_000_000)


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    facts: list[str] = Field(default_factory=list, max_length=60)


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    k: int = Field(default=8, ge=1, le=50)
    kinds: list[str] | None = None


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)
    conversation_id: UUID | None = None
    voice: bool = False  # spoken turn: short spoken-style answer from the faster voice model


class VoiceSessionIn(BaseModel):
    conversation_id: UUID | None = None  # continue this conversation by voice


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)


MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "markdown": "text/markdown; charset=utf-8",
    "text": "text/plain; charset=utf-8",
}


def _sign(key: bytes, tenant_id: UUID, object_id: UUID, exp: int, scope: str = "file") -> str:
    msg = f"{scope}:{tenant_id}:{object_id}:{exp}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _check_sig(key: bytes, tenant_id: UUID, object_id: UUID, exp: int, sig: str, scope: str) -> None:
    if exp < time.time() or not hmac.compare_digest(_sign(key, tenant_id, object_id, exp, scope), sig):
        raise HTTPException(403, "Link expired or invalid")


_LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _client_livekit_url(url: str, request: Request) -> str:
    """A loopback LiveKit URL is useless to a phone on the LAN: give it the host it reached the API on instead."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    asked = request.url.hostname or ""
    if parts.hostname not in _LOOPBACK or not asked or asked in _LOOPBACK:
        return url
    netloc = f"{asked}:{parts.port}" if parts.port else asked
    return urlunsplit(parts._replace(netloc=netloc))


def create_app(container: Container | None = None, settings: Settings | None = None) -> FastAPI:
    """Pass a prebuilt container (tests) or let the lifespan build one from settings."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owned = container is None
        c = container or await Container.build(settings or get_settings())
        app.state.container = c
        stop = asyncio.Event()
        worker_task = None
        if owned and c.settings.run_worker_in_api:
            worker_task = asyncio.create_task(c.worker.run_forever(stop))
        if owned:
            c.mcp.start()  # MCP servers (mcp.json) run in the background as long as the API
        try:
            yield
        finally:
            stop.set()
            if worker_task:
                await worker_task
            if owned:
                await c.close()

    app = FastAPI(title="Subject 74", version="0.2.0", lifespan=lifespan)
    if container is not None:
        app.state.container = container
    app.add_middleware(
        CORSMiddleware,
        allow_origins=(container.settings if container else (settings or get_settings())).cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    def get_container(request: Request) -> Container:
        return request.app.state.container

    async def current_user(
        request: Request, authorization: Annotated[str | None, Header()] = None
    ) -> User:
        key = (authorization or "").removeprefix("Bearer ").strip()
        c = get_container(request)
        user = await authenticate(c.db, key, c.settings.signing_key())
        if user is None:
            raise HTTPException(401, "Invalid or missing API key", headers={"WWW-Authenticate": "Bearer"})
        return user

    CurrentUser = Annotated[User, Depends(current_user)]
    C = Annotated[Container, Depends(get_container)]

    @app.get("/", include_in_schema=False)
    async def index(c: C) -> dict[str, Any]:
        return {"name": "Subject 74 API", "ui": c.settings.cors_origins[0] if c.settings.cors_origins else None, "docs": "/docs"}

    @app.get("/api/health")
    async def health(c: C) -> dict[str, Any]:
        await c.db.ping()
        s = c.settings
        return {
            "ok": True,
            "llm": c.llm.model,
            "embedder": c.embedder.name,
            "database": f"mongodb/{c.db.name}",
            "voice": {
                "dictation": f"{c.transcriber.provider}/{c.transcriber.model_name}",
                "stt": "deepgram" if s.voice_stt == "deepgram" else f"{c.transcriber.provider}/{c.transcriber.model_name}",
                "tts": s.deepgram_tts_model if s.deepgram_api_key else None,
                "livekit_url": s.livekit_url,
            },
            "mcp": c.mcp.status(),
        }

    @app.get("/api/me")
    async def me(user: CurrentUser, c: C) -> dict[str, Any]:
        tools = [t.name for t in c.host_tools_for(user)]
        return {"id": user.id, "email": user.email, "tenant_id": user.tenant_id, "role": user.role, "host_tools": tools}

    @app.get("/api/profile")
    async def get_profile(user: CurrentUser, c: C) -> dict[str, Any]:
        """What Subject 74 has learned about you (updated in the background after conversations)."""
        return await c.profiles.get(c.db.tenant(user.tenant_id), user.id)

    @app.put("/api/profile")
    async def put_profile(body: ProfileIn, user: CurrentUser, c: C) -> dict[str, Any]:
        """Correct or remove what Subject 74 remembers; she builds on your edits from then on."""
        return await c.profiles.set(c.db.tenant(user.tenant_id), user.id, body.name, body.facts)

    # ---- sources -------------------------------------------------------------------

    @app.post("/api/sources", status_code=202)
    async def upload(file: UploadFile, user: CurrentUser, c: C, title: str | None = None) -> dict[str, Any]:
        # Streamed to disk in 1 MB pieces while hashing, so a 500 MB PDF doesn't sit in memory.
        try:
            return await c.sources.add_stream(
                user, file.filename or "upload", file.read, c.settings.max_upload_mb * 1024 * 1024, title
            )
        except FileTooLarge as e:
            raise HTTPException(413, str(e)) from e
        except UnsupportedFile as e:
            raise HTTPException(415, str(e)) from e

    @app.post("/api/notes", status_code=202)
    async def add_note(body: NoteIn, user: CurrentUser, c: C) -> dict[str, Any]:
        return await c.sources.add_note(user, body.title, body.text)

    @app.get("/api/sources")
    async def list_sources(user: CurrentUser, c: C, kind: str | None = None) -> list[dict[str, Any]]:
        return await c.sources.list(user, kind)

    @app.get("/api/sources/{source_id}")
    async def get_source(source_id: UUID, user: CurrentUser, c: C) -> dict[str, Any]:
        src = await c.sources.get(user, source_id)
        if src is None:
            raise HTTPException(404, "Source not found")
        return src

    @app.get("/api/stats")
    async def stats(user: CurrentUser, c: C) -> dict[str, int]:
        return await c.sources.stats(user)

    @app.get("/api/sources/{source_id}/link")
    async def file_link(source_id: UUID, user: CurrentUser, c: C) -> dict[str, str]:
        """Short-lived signed URL for the original file (iframes and new tabs can't send headers)."""
        if await c.sources.file_info(user.tenant_id, source_id) is None:
            raise HTTPException(404, "No stored file for this source")
        exp = int(time.time()) + c.settings.file_link_ttl_seconds
        sig = _sign(c.settings.signing_key(), user.tenant_id, source_id, exp)
        return {"url": f"/api/files/{user.tenant_id}/{source_id}?exp={exp}&sig={sig}"}

    @app.get("/api/files/{tenant_id}/{source_id}", include_in_schema=False)
    async def file_download(tenant_id: UUID, source_id: UUID, exp: int, sig: str, c: C) -> FileResponse:
        _check_sig(c.settings.signing_key(), tenant_id, source_id, exp, sig, "file")
        info = await c.sources.file_info(tenant_id, source_id)
        if info is None:
            raise HTTPException(404, "File not found")
        name = info["filename"] or f"{info['title']}.md"
        media = MEDIA_TYPES.get(info["kind"]) or mimetypes.guess_type(name)[0] or "application/octet-stream"
        return FileResponse(
            c.blobs.path(info["blob_key"]),
            media_type=media,
            headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}", "Cache-Control": "private, max-age=300"},
        )

    @app.delete("/api/sources/{source_id}", status_code=204)
    async def delete_source(source_id: UUID, user: CurrentUser, c: C) -> None:
        if not await c.sources.delete(user, source_id):
            raise HTTPException(404, "Source not found")

    @app.post("/api/sources/{source_id}/reindex", status_code=202)
    async def reindex_source(source_id: UUID, user: CurrentUser, c: C) -> dict[str, Any]:
        src = await c.sources.reindex(user, source_id)
        if src is None:
            raise HTTPException(404, "Source not found or has no stored file")
        return src

    @app.get("/api/sources/{source_id}/assets")
    async def list_assets(source_id: UUID, user: CurrentUser, c: C) -> list[dict[str, Any]]:
        """Images captured from a document (scanned pages, figures), with signed URLs."""
        exp = int(time.time()) + c.settings.file_link_ttl_seconds
        key = c.settings.signing_key()
        return [
            {
                **a,
                "url": f"/api/assets/{user.tenant_id}/{a['id']}?exp={exp}&sig={_sign(key, user.tenant_id, a['id'], exp, 'asset')}",
            }
            for a in await c.sources.assets(user, source_id)
        ]

    @app.get("/api/assets/{tenant_id}/{asset_id}", include_in_schema=False)
    async def asset_download(tenant_id: UUID, asset_id: UUID, exp: int, sig: str, c: C) -> FileResponse:
        _check_sig(c.settings.signing_key(), tenant_id, asset_id, exp, sig, "asset")
        key = await c.sources.asset_file(tenant_id, asset_id)
        if key is None:
            raise HTTPException(404, "Image not found")
        return FileResponse(c.blobs.path(key), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})

    # ---- artifacts (files Subject 74 made in a chat) -------------------------------------

    @app.get("/api/artifacts/{artifact_id}")
    async def get_artifact(artifact_id: UUID, user: CurrentUser, c: C) -> dict[str, Any]:
        """Metadata + content (text kinds), and a short-lived signed URL to open/download the file."""
        art = await c.artifacts.get(user, artifact_id)
        if art is None:
            raise HTTPException(404, "Artifact not found")
        exp = int(time.time()) + c.settings.file_link_ttl_seconds
        sig = _sign(c.settings.signing_key(), user.tenant_id, artifact_id, exp, "artifact")
        return {**art, "url": f"/api/artifact-files/{user.tenant_id}/{artifact_id}?exp={exp}&sig={sig}"}

    @app.get("/api/artifact-files/{tenant_id}/{artifact_id}", include_in_schema=False)
    async def artifact_file(
        tenant_id: UUID, artifact_id: UUID, exp: int, sig: str, c: C, download: bool = False
    ) -> Response:
        _check_sig(c.settings.signing_key(), tenant_id, artifact_id, exp, sig, "artifact")
        found = await c.artifacts.file(tenant_id, artifact_id)
        if found is None:
            raise HTTPException(404, "Artifact not found")
        body, name, media = found
        # Only PDFs display inline: HTML/SVG from the model must not run on the API's origin.
        inline = media == "application/pdf" and not download
        headers = {
            "Content-Disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        }
        if isinstance(body, bytes):
            return Response(body, media_type=media, headers=headers)
        return FileResponse(body, media_type=media, headers=headers)

    # ---- search & chat ----------------------------------------------------------------

    @app.post("/api/search")
    async def search(body: SearchIn, user: CurrentUser, c: C) -> list[dict[str, Any]]:
        hits = await c.retriever.search(user.tenant_id, body.query, kinds=body.kinds, top_k=body.k)
        from subject74.domain import page_indexes, page_ref

        return [
            {
                "chunk_id": h.chunk_id,
                "source_id": h.source_id,
                "kind": h.source_kind,
                "title": h.source_title,
                "context": h.context,
                "pages": list(dict.fromkeys(p for b in h.blocks if (p := page_ref(b)))),
                "page_indexes": page_indexes(h.blocks),
                "snippet": h.body[:400],
                "score": h.score,
            }
            for h in hits
        ]

    @app.post("/api/chat")
    async def chat(body: ChatIn, user: CurrentUser, c: C) -> EventSourceResponse:
        stream = c.chat.stream(user, body.message, body.conversation_id, voice=body.voice)
        try:
            first = await anext(stream)  # surfaces budget / ownership errors as HTTP status codes
        except BudgetExceeded as e:
            raise HTTPException(429, str(e)) from e
        except ConversationNotFound as e:
            raise HTTPException(404, "Conversation not found") from e

        async def events():
            yield _sse(first)
            async for ev in stream:
                yield _sse(ev)

        return EventSourceResponse(events())

    # ---- voice ------------------------------------------------------------------------

    @app.post("/api/transcribe")
    async def transcribe(audio: UploadFile, user: CurrentUser, c: C, language: str | None = None) -> dict[str, Any]:
        """Push-to-talk: a short recording (webm/ogg/wav/mp3/m4a) -> text, with Whisper (Groq or local)."""
        limit = c.settings.max_audio_mb * 1024 * 1024
        data = await audio.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, f"Recording exceeds {c.settings.max_audio_mb} MB")
        if not data:
            raise HTTPException(400, "Empty recording")
        try:
            t = await asyncio.to_thread(c.transcriber.transcribe_file, data, language)
        except Exception as e:  # undecodable audio
            log.warning("transcription failed: %s", e)
            raise HTTPException(422, "Could not decode that recording") from e
        return {"text": t.text, "language": t.language, "duration": round(t.duration, 2), "elapsed": round(t.elapsed, 2), "engine": t.engine}

    @app.post("/api/voice/session")
    async def voice_session(body: VoiceSessionIn, request: Request, user: CurrentUser, c: C) -> dict[str, Any]:
        """LiveKit room token for a live voice conversation; the Subject 74 agent is dispatched into the room."""
        import secrets
        from datetime import timedelta

        from livekit import api as lk

        s = c.settings
        if body.conversation_id and await c.chat.messages(user, body.conversation_id) is None:
            raise HTTPException(404, "Conversation not found")
        ttl = s.voice_session_hours * 3600
        room = f"subject74-{user.id.hex[:8]}-{secrets.token_hex(4)}"
        grant = issue_voice_grant(s.signing_key(), user, ttl)
        token = (
            lk.AccessToken(s.livekit_api_key, s.livekit_api_secret)
            .with_identity(f"user-{user.id.hex[:12]}")
            .with_name(user.email)
            .with_ttl(timedelta(seconds=ttl))
            .with_grants(lk.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True, can_publish_data=True))
            .with_metadata(json.dumps({"grant": grant, "conversation_id": str(body.conversation_id) if body.conversation_id else None}))
            .with_room_config(lk.RoomConfiguration(agents=[lk.RoomAgentDispatch(agent_name=s.livekit_agent_name)]))
            .to_jwt()
        )
        return {"url": _client_livekit_url(s.livekit_url, request), "token": token, "room": room, "tts": bool(s.deepgram_api_key)}

    @app.get("/api/conversations")
    async def conversations(user: CurrentUser, c: C) -> list[dict[str, Any]]:
        return await c.chat.conversations(user)

    @app.get("/api/conversations/{conversation_id}/messages")
    async def messages(conversation_id: UUID, user: CurrentUser, c: C) -> list[dict[str, Any]]:
        msgs = await c.chat.messages(user, conversation_id)
        if msgs is None:
            raise HTTPException(404, "Conversation not found")
        return msgs

    @app.patch("/api/conversations/{conversation_id}")
    async def rename_conversation(conversation_id: UUID, body: RenameIn, user: CurrentUser, c: C) -> dict[str, str]:
        if not await c.chat.rename_conversation(user, conversation_id, body.title):
            raise HTTPException(404, "Conversation not found")
        return {"title": body.title.strip()[:120]}

    @app.delete("/api/conversations/{conversation_id}", status_code=204)
    async def delete_conversation(conversation_id: UUID, user: CurrentUser, c: C) -> None:
        if not await c.chat.delete_conversation(user, conversation_id):
            raise HTTPException(404, "Conversation not found")

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    return app


def _sse(ev: dict[str, Any]) -> dict[str, str]:
    return {"event": ev["event"], "data": json.dumps(ev["data"], default=str)}
