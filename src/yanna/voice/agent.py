"""LiveKit voice agent: hear (Whisper or Deepgram) -> Yanna's RAG chat -> speak (Deepgram Aura).

The agent is a thin voice front-end. Every turn goes through Yanna's own HTTP API
(`POST /api/chat` with voice=true), so spoken turns get the same retrieval, citations and
memory as typed ones and show up in the web UI's conversation list. The agent authenticates
with a short-lived signed grant that `POST /api/voice/session` puts in the user's LiveKit
participant metadata; it never sees the user's API key.

Run with `yanna voice-agent` (and `yanna livekit` for a local LiveKit server).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import numpy as np
from livekit import rtc
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, JobProcess, llm, stt
from livekit.agents.job import JobExecutorType
from livekit.agents.language import LanguageCode
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions, NotGivenOr
from livekit.agents.utils import is_given
from livekit.plugins import deepgram, silero

from yanna.config import Settings, get_settings
from yanna.voice.whisper import SAMPLE_RATE, Transcriber, make_transcriber

log = logging.getLogger("yanna.voice")

DATA_TOPIC = "yanna"  # room data messages to the web UI: conversation id, citations, errors
_CITATION = re.compile(r"\s*\[\d+\]")
_MARKDOWN = re.compile(r"(\*\*|__|`|^#+\s*|^\s*[-*]\s+)", re.MULTILINE)


def speakable(text: str) -> str:
    """Strip citation markers and markdown so TTS doesn't read "bracket one" or asterisks."""
    return _MARKDOWN.sub("", _CITATION.sub("", text))


# ---- speech-to-text ------------------------------------------------------------------


class WhisperSTT(stt.STT):
    """Whisper (Groq or local) as a LiveKit STT. Non-streaming: wrap in stt.StreamAdapter with a
    VAD, which hands it one utterance at a time."""

    def __init__(self, transcriber: Transcriber):
        super().__init__(capabilities=stt.STTCapabilities(streaming=False, interim_results=False))
        self._t = transcriber

    @property
    def model(self) -> str:
        return f"whisper-{self._t.model_name}"

    @property
    def provider(self) -> str:
        return self._t.provider

    async def _recognize_impl(
        self,
        buffer,
        *,
        language: NotGivenOr[str] = NOT_GIVEN,
        conn_options: APIConnectOptions = DEFAULT_API_CONNECT_OPTIONS,
    ) -> stt.SpeechEvent:
        audio = to_whisper_pcm(rtc.combine_audio_frames(buffer))
        t = await asyncio.to_thread(self._t.transcribe_pcm, audio, language if is_given(language) else None)
        log.info("heard (%s %s, %.1fs audio in %.2fs): %s", t.engine, t.language, t.duration, t.elapsed, t.text)
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language=LanguageCode(t.language or "en"), text=t.text, confidence=t.language_probability)],
        )


def to_whisper_pcm(frame: rtc.AudioFrame) -> np.ndarray:
    """LiveKit int16 interleaved PCM at any rate -> 16 kHz mono float32."""
    pcm = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
    if frame.num_channels > 1:
        pcm = pcm.reshape(-1, frame.num_channels).mean(axis=1)
    if frame.sample_rate != SAMPLE_RATE and len(pcm):
        n = int(len(pcm) * SAMPLE_RATE / frame.sample_rate)
        pcm = np.interp(np.linspace(0, len(pcm) - 1, n), np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


# ---- the "LLM": Yanna's chat API -----------------------------------------------------


class YannaClient:
    def __init__(self, api_url: str, grant: str, conversation_id: str | None, on_event):
        self.api_url = api_url.rstrip("/")
        self.grant = grant
        self.conversation_id = conversation_id
        self.on_event = on_event
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10))

    async def ask(self, message: str) -> AsyncIterator[str]:
        body: dict[str, Any] = {"message": message, "voice": True}
        if self.conversation_id:
            body["conversation_id"] = self.conversation_id
        async with self.http.stream(
            "POST", f"{self.api_url}/api/chat", json=body, headers={"Authorization": f"Bearer {self.grant}"}
        ) as r:
            if r.status_code != 200:
                detail = (await r.aread()).decode(errors="replace")[:300]
                log.warning("chat API %s: %s", r.status_code, detail)
                await self.on_event("error", {"status": r.status_code, "detail": detail})
                yield "Sorry, I couldn't reach your knowledge base just now."
                return
            async for event, data in _sse(r):
                if event == "meta":
                    self.conversation_id = data["conversation_id"]
                    await self.on_event("meta", data)
                elif event == "delta":
                    text = speakable(data["text"])
                    if text:
                        yield text
                elif event in ("sources", "done"):
                    await self.on_event(event, data)
                elif event == "error":
                    await self.on_event("error", data)
                    yield data.get("message", "Sorry, something went wrong.")

    async def aclose(self) -> None:
        await self.http.aclose()


async def _sse(response: httpx.Response) -> AsyncIterator[tuple[str, dict]]:
    event, data = None, []
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
        elif not line.strip() and event:
            try:
                yield event, json.loads("\n".join(data))
            except json.JSONDecodeError:
                pass
            event, data = None, []


class _ViaYannaAPI(llm.LLM):
    """AgentSession only replies when it has an LLM; answers actually come from YannaVoice.llm_node."""

    def chat(self, **kwargs):  # pragma: no cover - never called
        raise RuntimeError("YannaVoice.llm_node answers every turn")


class YannaVoice(Agent):
    def __init__(self, client: YannaClient):
        super().__init__(instructions="Answers come from Yanna's chat API (retrieval, citations, memory).")
        self.client = client

    async def llm_node(self, chat_ctx: llm.ChatContext, tools, model_settings) -> AsyncIterator[str]:
        last = next(
            (m for m in reversed(chat_ctx.items) if getattr(m, "type", None) == "message" and m.role == "user"), None
        )
        text = (last.text_content or "").strip() if last else ""
        if not text:
            return
        async for piece in self.client.ask(text):
            yield piece


# ---- server ---------------------------------------------------------------------------

_transcriber: Transcriber | None = None


def transcriber(settings: Settings) -> Transcriber:
    global _transcriber
    if _transcriber is None:
        _transcriber = make_transcriber(settings)
    return _transcriber


def prewarm(proc: JobProcess) -> None:
    settings = get_settings()
    proc.userdata["vad"] = silero.VAD.load(min_silence_duration=0.6)
    if settings.voice_stt == "whisper":
        transcriber(settings).warm_up()


def build_server(settings: Settings | None = None) -> AgentServer:
    settings = settings or get_settings()
    server = AgentServer(
        # Threads share one Whisper model and one Silero VAD instead of loading them per job.
        job_executor_type=JobExecutorType.THREAD,
        num_idle_processes=1,
        load_threshold=0.95,  # Whisper bursts the CPU; don't mark the worker unavailable for it
        ws_url=settings.livekit_url,
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
        port=settings.voice_agent_port,
        setup_fnc=prewarm,
        initialize_process_timeout=180,  # first run loads (or downloads) Whisper + Silero
    )

    @server.rtc_session(agent_name=settings.livekit_agent_name)
    async def entrypoint(ctx: JobContext) -> None:
        await ctx.connect()
        participant = await ctx.wait_for_participant()
        try:
            meta = json.loads(participant.metadata or "{}")
        except json.JSONDecodeError:
            meta = {}
        if not meta.get("grant"):
            log.warning("participant %s has no Yanna grant; leaving", participant.identity)
            ctx.shutdown("no grant")
            return

        async def send(event: str, data: dict) -> None:
            try:
                payload = json.dumps({"event": event, "data": data}, default=str).encode()
                await ctx.room.local_participant.publish_data(payload, reliable=True, topic=DATA_TOPIC)
            except Exception:
                log.debug("could not publish %s", event, exc_info=True)

        client = YannaClient(settings.api_url, meta["grant"], meta.get("conversation_id"), send)
        ctx.add_shutdown_callback(client.aclose)

        vad = ctx.proc.userdata.get("vad") or silero.VAD.load(min_silence_duration=0.6)
        if settings.voice_stt == "deepgram":
            if not settings.deepgram_api_key:
                raise RuntimeError("YANNA_VOICE_STT=deepgram needs DEEPGRAM_API_KEY")
            hearing: stt.STT = deepgram.STT(model=settings.deepgram_stt_model, api_key=settings.deepgram_api_key, language="multi")
        else:
            hearing = stt.StreamAdapter(stt=WhisperSTT(transcriber(settings)), vad=vad)
        voice = (
            deepgram.TTS(model=settings.deepgram_tts_model, api_key=settings.deepgram_api_key)
            if settings.deepgram_api_key
            else None
        )
        if voice is None:
            log.warning("DEEPGRAM_API_KEY not set: Yanna will answer in text only (no speech)")

        session = AgentSession(
            stt=hearing,
            vad=vad,
            llm=_ViaYannaAPI(),
            tts=voice,
            # A turn is a real chat request that gets saved; never start one speculatively.
            turn_handling={"preemptive_generation": {"enabled": False}},
        )
        await session.start(agent=YannaVoice(client), room=ctx.room)
        await send("ready", {"stt": hearing.model, "tts": settings.deepgram_tts_model if voice else None})
        if voice is not None:
            session.say("Hi, it's Yanna. What can I look up for you?", add_to_chat_ctx=False)

    return server


def run(settings: Settings | None = None) -> None:
    """Run the agent worker until Ctrl+C."""
    from livekit.agents.cli import proto
    from livekit.agents.cli.cli import _run_worker

    settings = settings or get_settings()
    _run_worker(
        build_server(settings),
        proto.CliArgs(
            log_level="INFO",
            url=settings.livekit_url,
            api_key=settings.livekit_api_key,
            api_secret=settings.livekit_api_secret,
            log_format="colored",
        ),
    )
