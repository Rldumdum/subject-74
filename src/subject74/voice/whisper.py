"""Speech-to-text with Whisper: hosted on Groq's free tier, or local (faster-whisper / CTranslate2).

Used two ways: the web UI's push-to-talk uploads a recording to /api/transcribe, and the
LiveKit voice agent wraps it as a LiveKit STT (VAD-segmented utterances, see agent.py).

With GROQ_API_KEY set, audio goes to Groq's whisper-large-v3-turbo (a much larger model than the
local one, and sub-second). When Groq is rate-limited, unreachable or rejects the key, the same
call falls back to local Whisper, so dictation keeps working offline or past the free quota.
"""

from __future__ import annotations

import io
import logging
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import httpx
import numpy as np

if TYPE_CHECKING:
    from subject74.config import Settings

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000  # what Whisper expects


def decode_audio(data: bytes) -> np.ndarray:
    """Decode any PyAV-readable recording to 16 kHz mono float32.

    (faster_whisper.audio.decode_audio passes an option that PyAV >= 15 no longer accepts.)"""
    import av

    chunks: list[np.ndarray] = []
    with av.open(io.BytesIO(data), mode="r") as container:
        if not container.streams.audio:
            raise ValueError("no audio stream")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):  # flush
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def is_speech(no_speech_prob: float | None, avg_logprob: float | None, compression_ratio: float | None = None) -> bool:
    """Whisper's own silence/hallucination rule (openai-whisper's defaults): a segment the model
    thinks is probably not speech *and* isn't confident about is noise, and highly repetitive
    text is a decoding loop. This is what turns a cough or keyboard into "Thank you."."""
    if no_speech_prob is not None and avg_logprob is not None and no_speech_prob > 0.6 and avg_logprob < -1.0:
        return False
    return not (compression_ratio is not None and compression_ratio > 2.4)


@dataclass
class Transcript:
    text: str
    language: str
    language_probability: float
    duration: float  # seconds of audio
    elapsed: float  # seconds spent transcribing
    engine: str = "local"  # which backend produced it: "groq" | "local"


class Transcriber(Protocol):
    model_name: str
    provider: str

    def warm_up(self) -> None: ...
    def transcribe_file(self, data: bytes, language: str | None = None) -> Transcript: ...
    def transcribe_pcm(
        self, audio: np.ndarray, language: str | None = None, prompt: str | None = None
    ) -> Transcript: ...


class WhisperTranscriber:
    provider = "faster-whisper"

    def __init__(
        self,
        model: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        cache_dir: Path | None = None,
        language: str | None = None,
    ):
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self.cache_dir = cache_dir
        self.language = language
        self._model = None
        self._load_lock = threading.Lock()
        self._run_lock = threading.Lock()  # one decode at a time; CTranslate2 already uses all cores

    def _get(self):
        with self._load_lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                log.info("loading Whisper %s on %s (%s); first run downloads it", self.model_name, self.device, self.compute_type)
                self._model = WhisperModel(
                    self.model_name,
                    device=self.device,
                    compute_type=self.compute_type,
                    download_root=str(self.cache_dir / "whisper") if self.cache_dir else None,
                )
            return self._model

    def warm_up(self) -> None:
        self.transcribe_pcm(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))

    def transcribe_file(self, data: bytes, language: str | None = None) -> Transcript:
        """Any container/codec PyAV can decode (webm/opus from MediaRecorder, ogg, mp3, wav, m4a)."""
        return self.transcribe_pcm(decode_audio(data), language)

    def transcribe_pcm(self, audio: np.ndarray, language: str | None = None, prompt: str | None = None) -> Transcript:
        """16 kHz mono float32 in [-1, 1]."""
        model = self._get()
        start = time.perf_counter()
        with self._run_lock:
            segments, info = model.transcribe(
                audio,
                language=language or self.language,
                beam_size=1,  # greedy: ~2x faster, near-identical accuracy for dictation
                vad_filter=True,  # skip silence so it doesn't hallucinate on it
                condition_on_previous_text=False,
                initial_prompt=prompt,
            )
            text = " ".join(
                s.text.strip() for s in segments if is_speech(s.no_speech_prob, s.avg_logprob, s.compression_ratio)
            ).strip()
        return Transcript(
            text=text,
            language=info.language,
            language_probability=float(info.language_probability),
            duration=float(info.duration),
            elapsed=time.perf_counter() - start,
        )


# ---- Groq (hosted Whisper, free tier) --------------------------------------------------

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"

# verbose_json reports the language by name; LiveKit and the API use ISO codes.
_LANG_CODES = {
    "english": "en", "tagalog": "tl", "filipino": "tl", "spanish": "es", "japanese": "ja", "chinese": "zh",
    "korean": "ko", "indonesian": "id", "malay": "ms", "vietnamese": "vi", "thai": "th", "french": "fr",
    "german": "de", "italian": "it", "portuguese": "pt", "russian": "ru", "arabic": "ar", "hindi": "hi",
    "dutch": "nl",
}  # fmt: skip


def language_code(name: str | None) -> str:
    if not name:
        return ""
    n = name.strip().lower()
    return n if len(n) <= 3 else _LANG_CODES.get(n, n)


def audio_filename(data: bytes) -> str | None:
    """Groq picks the decoder from the file extension, so name the upload after its real container."""
    head = data[:16]
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "audio.webm"
    if head.startswith(b"OggS"):
        return "audio.ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio.wav"
    if head.startswith(b"fLaC"):
        return "audio.flac"
    if head[4:8] == b"ftyp":
        return "audio.m4a"
    if head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio.mp3"
    return None


def to_wav(audio: np.ndarray) -> bytes:
    """16 kHz mono float32 -> 16-bit PCM WAV (32 KB per second of speech)."""
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


class SttUnavailable(Exception):
    """The hosted backend can't serve this request; retry_after says how long to stop trying it."""

    def __init__(self, message: str, retry_after: float):
        super().__init__(message)
        self.retry_after = retry_after


class GroqTranscriber:
    provider = "groq"

    def __init__(
        self,
        api_key: str,
        model: str = "whisper-large-v3-turbo",
        language: str | None = None,
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.model_name = model
        self.language = language
        self._client = httpx.Client(
            timeout=timeout, transport=transport, headers={"Authorization": f"Bearer {api_key}"}
        )

    def warm_up(self) -> None:  # nothing to load, and don't spend quota on silence
        pass

    def transcribe_file(self, data: bytes, language: str | None = None) -> Transcript:
        name = audio_filename(data)
        if name is None:  # unknown container: decode locally and send WAV
            return self.transcribe_pcm(decode_audio(data), language)
        return self._send(data, name, language)

    def transcribe_pcm(self, audio: np.ndarray, language: str | None = None, prompt: str | None = None) -> Transcript:
        return self._send(to_wav(audio), "audio.wav", language, prompt, duration=len(audio) / SAMPLE_RATE)

    def _send(
        self, data: bytes, filename: str, language: str | None, prompt: str | None = None, duration: float = 0.0
    ) -> Transcript:
        form = {"model": self.model_name, "response_format": "verbose_json", "temperature": "0"}
        if language or self.language:
            form["language"] = language or self.language
        if prompt:
            form["prompt"] = prompt
        start = time.perf_counter()
        try:
            r = self._client.post(GROQ_URL, data=form, files={"file": (filename, data)})
        except httpx.HTTPError as e:
            raise SttUnavailable(f"Groq unreachable ({type(e).__name__})", 30) from e
        if r.status_code == 429:
            raise SttUnavailable("Groq rate limit reached", _retry_after(r, 60))
        if r.status_code in (401, 403):
            raise SttUnavailable(f"Groq rejected the API key ({r.status_code})", 3600)
        if r.status_code >= 500:
            raise SttUnavailable(f"Groq error {r.status_code}", 30)
        if r.status_code >= 400:  # e.g. audio Groq can't decode: let the local model try this one
            raise SttUnavailable(f"Groq {r.status_code}: {r.text[:200]}", 0)
        j = r.json()
        segments = j.get("segments")
        if segments is None:
            text = (j.get("text") or "").strip()
        else:
            text = " ".join(
                (s.get("text") or "").strip()
                for s in segments
                if is_speech(s.get("no_speech_prob"), s.get("avg_logprob"), s.get("compression_ratio"))
            ).strip()
        return Transcript(
            text=text,
            language=language_code(j.get("language")),
            language_probability=1.0,
            duration=float(j.get("duration") or duration),
            elapsed=time.perf_counter() - start,
            engine="groq",
        )


def _retry_after(r: httpx.Response, default: float) -> float:
    try:
        return max(1.0, float(r.headers.get("retry-after", default)))
    except ValueError:
        return default


class FallbackTranscriber:
    """Hosted first; local Whisper while the hosted one is unavailable (loaded only if ever needed)."""

    def __init__(self, primary: GroqTranscriber, fallback: Callable[[], Transcriber]):
        self.primary = primary
        self._make_fallback = fallback
        self._fallback: Transcriber | None = None
        self._lock = threading.Lock()
        self._paused_until = 0.0
        self.model_name = primary.model_name
        self.provider = primary.provider

    @property
    def fallback(self) -> Transcriber:
        with self._lock:
            if self._fallback is None:
                self._fallback = self._make_fallback()
            return self._fallback

    def warm_up(self) -> None:
        self.primary.warm_up()

    def transcribe_file(self, data: bytes, language: str | None = None) -> Transcript:
        return self._run("transcribe_file", data, language)

    def transcribe_pcm(self, audio: np.ndarray, language: str | None = None, prompt: str | None = None) -> Transcript:
        return self._run("transcribe_pcm", audio, language, prompt)

    def _run(self, method: str, *args) -> Transcript:
        if time.monotonic() >= self._paused_until:
            try:
                return getattr(self.primary, method)(*args)
            except SttUnavailable as e:
                self._paused_until = time.monotonic() + e.retry_after
                pause = f" for {e.retry_after:.0f}s" if e.retry_after else ""
                log.warning("%s; using local Whisper%s", e, pause)
        return getattr(self.fallback, method)(*args)


def make_transcriber(settings: Settings) -> Transcriber:
    """SUBJECT74_STT_PROVIDER: auto (Groq when GROQ_API_KEY is set, else local) | groq | local."""

    def local() -> WhisperTranscriber:
        return WhisperTranscriber(
            settings.whisper_model,
            settings.whisper_device,
            settings.whisper_compute_type,
            settings.model_cache_dir,
            settings.whisper_language,
        )

    provider = settings.stt_provider
    if provider == "auto":
        provider = "groq" if settings.groq_api_key else "local"
    if provider == "groq":
        if not settings.groq_api_key:
            raise RuntimeError("SUBJECT74_STT_PROVIDER=groq needs GROQ_API_KEY")
        groq = GroqTranscriber(settings.groq_api_key, settings.groq_whisper_model, settings.whisper_language)
        return FallbackTranscriber(groq, local)
    return local()
