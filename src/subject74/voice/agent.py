"""LiveKit voice agent: hear (Whisper or Deepgram) -> Subject 74's RAG chat -> speak (Deepgram Aura).

The agent is a thin voice front-end. Every turn goes through Subject 74's own HTTP API
(`POST /api/chat` with voice=true), so spoken turns get the same retrieval, citations and
memory as typed ones and show up in the web UI's conversation list. The agent authenticates
with a short-lived signed grant that `POST /api/voice/session` puts in the user's LiveKit
participant metadata; it never sees the user's API key.

Run with `subject74 voice-agent` (and `subject74 livekit` for a local LiveKit server).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import numpy as np
from livekit import rtc
from livekit.agents import Agent, AgentServer, AgentSession, JobContext, JobProcess, llm, stt
from livekit.agents.job import JobExecutorType
from livekit.agents.language import LanguageCode
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN, APIConnectOptions, FlushSentinel, NotGivenOr
from livekit.agents.utils import is_given
from livekit.plugins import deepgram, silero

from subject74.config import Settings, get_settings
from subject74.voice.whisper import SAMPLE_RATE, Transcriber, make_transcriber

log = logging.getLogger("subject74.voice")

DATA_TOPIC = "subject74"  # room data messages to the web UI: conversation id, citations, errors
_CITATION = re.compile(r"\s*\[\d+\]")
_MARKDOWN = re.compile(r"(\*\*|__|`|^#+\s*|^\s*[-*]\s+)", re.MULTILINE)


def speakable(text: str) -> str:
    """Strip citation markers and markdown so TTS doesn't read "bracket one" or asterisks."""
    return _MARKDOWN.sub("", _CITATION.sub("", text))


# What Whisper famously "hears" in short bursts of noise (it learned them from video subtitles).
# In a live call, a short clip that transcribes to exactly one of these is dropped instead of
# becoming a turn that cancels the answer in progress.
_PHANTOMS = {
    "thank you", "thank you very much", "thanks", "thanks for watching", "thank you for watching",
    "please subscribe", "subscribe", "you", "bye", "bye bye", "the end",
}  # fmt: skip


# ---- no dead air ------------------------------------------------------------------------
# While an answer is on its way, Subject 74 chats casually instead of going quiet: lines a fast
# model writes about the question (SmallTalk), or the canned ones below until those are ready.
# Every line is said in full: when the answer arrives she finishes the line she's on and bridges
# into it ("Okay, found it. ...") instead of jumping in.
OPENERS = (
    "Okay, give me a sec to look into that.", "Oh, nice one, let me pull that up.",
    "Alright, let me dig into that for you.", "Sure, let me check on that real quick.",
)  # fmt: skip
SEARCH_LINES = ("Let me check your notes real quick.", "Okay, flipping through your notes.", "Let me see what your notes say.")
KEEP_GOING = (
    "Still digging, there's a fair bit to go through.", "Almost there, I just want to get this right.",
    "Bear with me, it's coming together.", "Okay, getting close now.", "Nearly done, I promise.",
)  # fmt: skip
TOOL_FILLERS = {
    "browser": ("Okay, opening that now.", "Sure, let me open that up."),
    "github": ("Let me hop on GitHub for that.", "Okay, checking GitHub."),
    "make": ("Okay, I'll put that together.", "Sure, making that for you now."),
    "profile": ("Got it, I'll remember that.", "Okay, noted."),
    "other": ("Okay, on it.", "Sure, doing that now."),
}
# Said right before the answer, in the same breath, when she has been talking while she waited:
FOUND = ("Okay, found it.", "Alright, got it.", "Okay, here's what I found.")
READY = ("Okay.", "Alright.", "Okay, so.")
FIRST_LINE_S = 1.5  # this long without a word after the question: start talking
PAUSE_S = 1.2  # a breath between lines
SLOW_PAUSE_S = 4.0  # once the written small talk runs out, the canned lines come less often
MAX_LINES = 8  # then she just waits
WORDS_PER_S = 3.0  # Deepgram Aura's pace (~3.3 measured), a little slow so lines never pile up


def speech_seconds(text: str) -> float:
    """Roughly how long saying `text` takes (TTS start-up included)."""
    return 0.4 + len(text.split()) / WORDS_PER_S


SMALLTALK_PROMPT = """You are Subject 74, a warm, casual voice assistant on a call with a friend. They \
just said something to you and your reply takes a few seconds (you may be thinking, checking their \
notes or using a tool). Write what you say out loud meanwhile so there's no awkward silence: \
easygoing small talk about what they said, like a friend thinking out loud.

Rules:
- 4 lines, each one short spoken sentence (at most 14 words), each following on from the last.
- Do NOT answer or state any facts about it, and don't say it's done: the real reply comes after you.
- No questions, not even tag questions like ", right?" (they'd answer and interrupt you). No "uhm", \
"hmm" or "great question".
- Plain spoken English: no emoji, markdown or lists.
Return JSON: {"lines": ["...", "...", "...", "..."]}"""
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
_HESITATION = re.compile(r"\b(u+h*m+|h+m+|u+h+|e+r+m*)\b")
_TAG_QUESTION = re.compile(r",\s*(right|huh|yeah|no|eh|isn't it|don't you)\W*$", re.IGNORECASE)  # said as a question
_OPENS_WITH_BRIDGE = re.compile(r"\s*(ok(ay)?|alright|all right|so|right|got it|found it)\b", re.IGNORECASE)


def clean_small_talk(raw: Any) -> list[str]:
    """Keep the lines that are safe to say: short statements, no questions or hesitations."""
    out = []
    for line in raw if isinstance(raw, list) else []:
        if not isinstance(line, str):
            continue
        line = speakable(" ".join(line.split())).strip()
        if not line or line.endswith("?") or _TAG_QUESTION.search(line) or len(line.split()) > 16 or _HESITATION.search(line.lower()):
            continue
        out.append(line if _ENDS_SENTENCE.search(line) else line + ".")
    return out[:5]


class SmallTalk:
    """Casual lines about the question, written by a fast model on Groq (well under a second)."""

    def __init__(self, api_key: str, model: str, timeout: float = 2.5):
        self.api_key = api_key
        self.model = model
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=timeout))

    async def lines(self, question: str) -> list[str]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": SMALLTALK_PROMPT}, {"role": "user", "content": question}],
            "response_format": {"type": "json_object"},
            "temperature": 0.9,
            "max_completion_tokens": 400,
        }
        if "qwen" in self.model:
            body["reasoning_effort"] = "none"
        elif "gpt-oss" in self.model:
            body["reasoning_effort"] = "low"
        loop = asyncio.get_running_loop()
        t = loop.time()
        for attempt in (1, 2):  # one quick retry: Groq's free tier has the odd 429/5xx blip
            try:
                r = await self.http.post(GROQ_CHAT_URL, json=body, headers={"Authorization": f"Bearer {self.api_key}"})
                if r.status_code != 200:
                    raise httpx.HTTPStatusError(f"{r.status_code}: {r.text[:200]}", request=r.request, response=r)
                lines = clean_small_talk(json.loads(r.json()["choices"][0]["message"]["content"]).get("lines"))
                break
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
                if attempt == 2 or loop.time() - t > 1.2:  # too late to be the first line anyway
                    log.info("small talk unavailable (%s: %s); using canned lines", e.__class__.__name__, str(e)[:200])
                    return []
        log.info("small talk (%.2fs): %s", loop.time() - t, lines)
        return lines

    async def aclose(self) -> None:
        await self.http.aclose()


def tool_filler(tool: str) -> str:
    if "browser" in tool or tool.startswith("playwright"):
        kind = "browser"
    elif tool == "github":
        kind = "github"
    elif tool in ("create_artifact", "create_pdf"):
        kind = "make"
    elif tool == "update_user_profile":
        kind = "profile"
    else:
        kind = "other"
    return random.choice(TOOL_FILLERS[kind])

# Saying goodbye ends the call (after Subject 74 says goodbye back).
_GOODBYE = re.compile(
    r"\b(good ?bye|bye(?: bye)?|see (?:you|ya)(?: later| soon| tomorrow)?|talk (?:to you )?(?:later|soon)|"
    r"good ?night|that'?s all(?: for (?:now|today))?|i'?m done(?: for (?:now|today))?|"
    r"paalam|babay|ba-?bye|sige(?: na)? bye|ingat)\b"
)
_END_CALL = re.compile(r"\b(end|hang up|stop|close)(?: the)? (call|conversation)\b|\bhang up\b")


def is_goodbye(text: str) -> bool:
    """A short goodbye ("bye Subject 74!", "that's all for now, thanks", "paalam") or an explicit
    "end the call". Longer sentences that merely contain "bye" (e.g. "what is a bye-law") don't count."""
    t = re.sub(r"[^\w\s'-]", " ", text.lower())
    if _END_CALL.search(t):
        return True
    return len(t.split()) <= 8 and bool(_GOODBYE.search(t)) and "bye-law" not in t and "bylaw" not in t


def is_phantom(text: str, duration: float) -> bool:
    norm = re.sub(r"[^\w\s]", "", text.lower()).strip()
    return not norm or (duration < 3.0 and norm in _PHANTOMS)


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
        text = t.text
        if is_phantom(text, t.duration):
            if text:
                log.info("ignored likely noise (%.1fs audio): %r", t.duration, text)
            text = ""  # an empty transcript doesn't start a turn
        else:
            log.info("heard (%s %s, %.1fs audio in %.2fs): %s", t.engine, t.language, t.duration, t.elapsed, text)
        return stt.SpeechEvent(
            type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            alternatives=[stt.SpeechData(language=LanguageCode(t.language or "en"), text=text, confidence=t.language_probability)],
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


# ---- the "LLM": Subject 74's chat API -----------------------------------------------------


class Subject74Client:
    def __init__(self, api_url: str, grant: str, conversation_id: str | None, on_event, small_talk: SmallTalk | None = None):
        self.api_url = api_url.rstrip("/")
        self.grant = grant
        self.conversation_id = conversation_id
        self.on_event = on_event
        self.small_talk = small_talk
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10))

    async def user_name(self) -> str | None:
        """What the user likes to be called, from the profile Subject 74 keeps (None if unknown)."""
        try:
            r = await self.http.get(f"{self.api_url}/api/profile", headers={"Authorization": f"Bearer {self.grant}"})
            return r.json().get("name") if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    async def ask(self, message: str, *, chatty: bool = True) -> AsyncIterator[str | FlushSentinel]:
        """Speakable text for one turn: the answer, plus casual talk so there's never dead air while
        Subject 74 thinks, searches or uses a tool. chatty=False (e.g. a goodbye): just the answer.

        Each line goes out only once the previous one should have been said (speech_seconds), so
        the answer never queues behind a backlog of small talk: she finishes the current line,
        then bridges into the answer."""
        body: dict[str, Any] = {"message": message, "voice": True}
        if self.conversation_id:
            body["conversation_id"] = self.conversation_id
        queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue()

        async def pump() -> None:
            # Reads the answer stream into the queue, so waiting for it can time out without
            # cancelling the read itself.
            try:
                async with self.http.stream(
                    "POST", f"{self.api_url}/api/chat", json=body, headers={"Authorization": f"Bearer {self.grant}"}
                ) as r:
                    if r.status_code != 200:
                        detail = (await r.aread()).decode(errors="replace")[:300]
                        await queue.put(("http_error", {"status": r.status_code, "detail": detail}))
                        return
                    async for item in _sse(r):
                        await queue.put(item)
            except httpx.HTTPError as e:
                await queue.put(("http_error", {"status": 0, "detail": str(e)}))
            finally:
                await queue.put(None)

        reader = asyncio.create_task(pump())
        written = asyncio.create_task(self.small_talk.lines(message)) if chatty and self.small_talk else None
        loop = asyncio.get_running_loop()
        free_at = loop.time()  # when everything said so far should have finished playing
        next_at = free_at + FIRST_LINE_S  # when to say the next line, if still waiting
        waiting = chatty  # nothing of the answer itself is being said right now
        said = 0  # lines said while waiting
        opened = False  # an opener (canned, or "let me check your notes") has been said
        talk: list[str] | None = None  # the written small talk, once it's arrived
        keep_going = list(reversed(KEEP_GOING))  # in order: "still digging" ... "nearly done"
        pending: list[str] = []  # what she's doing right now ("opening that now"): said at the next gap
        searched = bridged = False

        def say(line: str, pause: float) -> str:
            nonlocal free_at, next_at, said
            free_at = max(loop.time(), free_at) + speech_seconds(line)
            next_at = free_at + pause
            said += 1
            return line + " "

        def next_line() -> str | None:
            nonlocal talk, opened
            if pending:
                return say(pending.pop(0), PAUSE_S)
            if talk is None and written is not None and written.done():
                talk = [] if written.cancelled() or written.exception() else list(written.result())
                if opened and talk:
                    talk.pop(0)  # its first line is an opener too; one is enough
            if talk:
                opened = True
                return say(talk.pop(0), PAUSE_S)
            if not opened:
                opened = True
                return say(random.choice(OPENERS), PAUSE_S)
            if keep_going:
                return say(keep_going.pop(), SLOW_PAUSE_S)
            return None

        try:
            while True:
                if waiting and said < MAX_LINES:
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=max(next_at - loop.time(), 0.02))
                    except TimeoutError:
                        line = next_line()
                        if line is None:
                            waiting = False  # said enough; just wait
                        else:
                            yield line
                            yield FlushSentinel()  # speak it now, not when the answer arrives
                        continue
                else:
                    item = await queue.get()
                if item is None:
                    return
                event, data = item
                if event == "meta":
                    self.conversation_id = data["conversation_id"]
                    await self.on_event("meta", data)
                elif event == "status":
                    await self.on_event("status", data)
                    stage = data.get("stage")
                    if stage == "searching" and not searched:
                        searched = True
                        if not opened:  # "let me check your notes" is how she opens
                            opened = True
                            pending.append(random.choice(SEARCH_LINES))
                    elif stage == "tool":
                        pending.append(tool_filler(str(data.get("tool", ""))))
                    if stage in ("searching", "tool", "thinking") and chatty:
                        if bridged and not waiting:  # "Let me check." mid-answer, then a search: talk again after it
                            next_at = max(free_at, loop.time()) + FIRST_LINE_S
                        waiting = True  # silence ahead again: keep talking through it
                        if pending:  # say what she's doing at the next gap, not after a long pause
                            next_at = min(next_at, max(free_at, loop.time()) + 0.3)
                elif event == "delta":
                    text = speakable(data["text"])
                    if text.strip():
                        if said and not bridged and not _OPENS_WITH_BRIDGE.match(text):
                            # Same TTS segment as the answer's first sentence: one smooth breath.
                            yield random.choice(FOUND if searched else READY) + " "
                        bridged = True
                        waiting = False
                        free_at = max(loop.time(), free_at) + len(text.split()) / WORDS_PER_S
                    if text:
                        yield text
                elif event in ("sources", "done", "artifact"):
                    await self.on_event(event, data)
                elif event == "http_error":
                    log.warning("chat API %s: %s", data["status"], data["detail"])
                    await self.on_event("error", data)
                    yield "Sorry, I couldn't reach your knowledge base just now."
                elif event == "error":
                    await self.on_event("error", data)
                    yield data.get("message", "Sorry, something went wrong.")
        finally:
            reader.cancel()  # the user spoke over the answer: stop reading (the API saves the partial)
            if written is not None:
                written.cancel()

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


_SENTENCE_END = re.compile(r"[.!?…]+[\"')\]]*\s+")
_ENDS_SENTENCE = re.compile(r"[.!?…]+[\"')\]]*$")
MIN_SEGMENT_CHARS = 24  # don't make a separate TTS request for every "Yes."


async def speak_by_sentence(pieces: AsyncIterator[str | FlushSentinel]) -> AsyncIterator[str | FlushSentinel]:
    """Flush the TTS at sentence ends, so speech starts with the first sentence instead of waiting
    for the whole answer (Deepgram only synthesizes on a flush, which otherwise comes at the end)."""
    seg = 0  # characters in the current speech segment
    ended = False  # the segment so far ends with sentence punctuation
    async for piece in pieces:
        if isinstance(piece, FlushSentinel):
            yield piece
            seg, ended = 0, False
            continue
        if ended and piece[:1].isspace() and seg >= MIN_SEGMENT_CHARS:
            yield FlushSentinel()  # "...bones." + " Do you..." arrive as separate pieces
            seg = 0
        while piece:
            m = _SENTENCE_END.search(piece)
            if m and seg + m.end() >= MIN_SEGMENT_CHARS:
                yield piece[: m.end()]
                yield FlushSentinel()
                seg, piece = 0, piece[m.end() :]
                continue
            yield piece
            seg += len(piece)
            break
        ended = bool(_ENDS_SENTENCE.search(piece)) if piece else ended


class _ViaSubject74API(llm.LLM):
    """AgentSession only replies when it has an LLM; answers actually come from Subject74Voice.llm_node."""

    def chat(self, **kwargs):  # pragma: no cover - never called
        raise RuntimeError("Subject74Voice.llm_node answers every turn")


class Subject74Voice(Agent):
    def __init__(self, client: Subject74Client):
        super().__init__(instructions="Answers come from Subject 74's chat API (retrieval, citations, memory).")
        self.client = client
        self.ending = False  # the user said goodbye: hang up once the reply has been spoken

    async def llm_node(self, chat_ctx: llm.ChatContext, tools, model_settings) -> AsyncIterator[str | FlushSentinel]:
        last = next(
            (m for m in reversed(chat_ctx.items) if getattr(m, "type", None) == "message" and m.role == "user"), None
        )
        text = (last.text_content or "").strip() if last else ""
        if not text:
            return
        goodbye = is_goodbye(text)
        if goodbye:
            log.info("goodbye heard (%r): ending the call after the reply", text)
            self.ending = True
        async for piece in speak_by_sentence(self.client.ask(text, chatty=not goodbye)):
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
            log.warning("participant %s has no Subject 74 grant; leaving", participant.identity)
            ctx.shutdown("no grant")
            return

        async def send(event: str, data: dict) -> None:
            try:
                payload = json.dumps({"event": event, "data": data}, default=str).encode()
                await ctx.room.local_participant.publish_data(payload, reliable=True, topic=DATA_TOPIC)
            except Exception:
                log.debug("could not publish %s", event, exc_info=True)

        small_talk = (
            SmallTalk(settings.groq_api_key, settings.voice_smalltalk_model)
            if settings.groq_api_key and settings.voice_smalltalk_model
            else None
        )
        client = Subject74Client(settings.api_url, meta["grant"], meta.get("conversation_id"), send, small_talk)
        ctx.add_shutdown_callback(client.aclose)
        if small_talk is not None:
            ctx.add_shutdown_callback(small_talk.aclose)

        @ctx.room.on("data_received")
        def _from_ui(packet: rtc.DataPacket) -> None:
            # The call lives inside the chat: when the user opens another conversation (or a typed
            # message starts one), spoken turns follow it.
            if packet.topic != DATA_TOPIC or packet.participant is None or packet.participant.identity != participant.identity:
                return
            try:
                msg = json.loads(bytes(packet.data))
            except (ValueError, TypeError):
                return
            if msg.get("event") == "conversation":
                client.conversation_id = (msg.get("data") or {}).get("conversation_id") or None
                log.info("call now continues conversation %s", client.conversation_id or "(new)")

        vad = ctx.proc.userdata.get("vad") or silero.VAD.load(min_silence_duration=0.6)
        if settings.voice_stt == "deepgram":
            if not settings.deepgram_api_key:
                raise RuntimeError("SUBJECT74_VOICE_STT=deepgram needs DEEPGRAM_API_KEY")
            hearing: stt.STT = deepgram.STT(
                model=settings.deepgram_stt_model,
                api_key=settings.deepgram_api_key,
                language="multi",
                endpointing_ms=300,  # the plugin's 25 ms default finalizes at every comma
            )
        else:
            hearing = stt.StreamAdapter(stt=WhisperSTT(transcriber(settings)), vad=vad)
        voice = (
            deepgram.TTS(model=settings.deepgram_tts_model, api_key=settings.deepgram_api_key)
            if settings.deepgram_api_key
            else None
        )
        if voice is None:
            log.warning("DEEPGRAM_API_KEY not set: Subject 74 will answer in text only (no speech)")

        session = AgentSession(
            stt=hearing,
            vad=vad,
            llm=_ViaSubject74API(),
            tts=voice,
            turn_handling={
                # The turn ends on 0.6 s of silence (Silero VAD), whatever the STT. Left to choose,
                # LiveKit uses Deepgram's endpointing, which ends the turn at "Subject 74, | what is...".
                "turn_detection": "vad",
                # A turn is a real chat request that gets saved; never start one speculatively.
                "preemptive_generation": {"enabled": False},
                # Whisper is non-streaming: its transcript lands ~0.3-0.9 s after the VAD says the
                # user stopped. Wait for it so one sentence isn't split into two turns. Deepgram
                # streams while you talk, so the default is enough.
                "endpointing": {"min_delay": 0.5 if settings.voice_stt == "deepgram" else 0.8},
                # A cough, "mm-hm" or a stray word shouldn't cut Subject 74 off mid-answer.
                "interruption": {"min_duration": 0.8, "min_words": 3},
            },
        )
        subject74 = Subject74Voice(client)

        @session.on("user_input_transcribed")
        def _goodbye_anytime(ev) -> None:
            # "Thanks Subject 74... goodbye": the goodbye can land while she's still answering the
            # thanks, too short to interrupt her and never its own turn. Hang up after this reply.
            if ev.is_final and not subject74.ending and is_goodbye(ev.transcript):
                log.info("goodbye heard (%r): ending the call after the current reply", ev.transcript)
                subject74.ending = True

        @session.on("agent_state_changed")
        def _hang_up_after_goodbye(ev) -> None:
            # Goodbye reply spoken (or shown, without TTS) and back to listening: end the call.
            if subject74.ending and ev.new_state == "listening":
                subject74.ending = False
                asyncio.ensure_future(send("end", {"reason": "goodbye"}))
                session.shutdown(drain=True)
                ctx.shutdown("user said goodbye")

        await session.start(agent=subject74, room=ctx.room)
        await send("ready", {"stt": hearing.model, "tts": settings.deepgram_tts_model if voice else None})
        if voice is not None:
            name = await client.user_name()
            session.say(f"Hi {name}! What's on your mind?" if name else "Hi, it's Subject 74. What's on your mind?", add_to_chat_ctx=False)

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
