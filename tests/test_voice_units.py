"""Voice + embedding units that need no database."""

import time
import uuid
from pathlib import Path

import numpy as np
import pytest

from yanna.accounts import issue_voice_grant, verify_voice_grant
from yanna.adapters.embeddings import prefixes_for
from yanna.domain import User

KEY = b"k" * 32


def user() -> User:
    return User(id=uuid.uuid4(), tenant_id=uuid.uuid4(), email="a@example.com", role="admin")


def test_voice_grant_roundtrip_tamper_and_expiry():
    u = user()
    grant = issue_voice_grant(KEY, u, 60)
    assert grant.startswith("yv_")
    claims = verify_voice_grant(KEY, grant)
    assert claims["u"] == str(u.id) and claims["t"] == str(u.tenant_id)

    assert verify_voice_grant(b"x" * 32, grant) is None  # other server's key
    payload, sig = grant.split(".")
    assert verify_voice_grant(KEY, payload[:-2] + "AA." + sig) is None  # edited claims
    assert verify_voice_grant(KEY, "yv_garbage") is None
    assert verify_voice_grant(KEY, issue_voice_grant(KEY, u, -1)) is None  # expired


def test_speakable_strips_citations_and_markdown():
    from yanna.voice.agent import speakable

    assert speakable("The bolt takes **25 Nm** [1][2].") == "The bolt takes 25 Nm."
    assert speakable(" [3]") == ""
    assert speakable("# Title\n- item `code`") == "Title\nitem code"


def test_livekit_frames_become_16k_mono_float():
    from livekit import rtc

    from yanna.voice.agent import to_whisper_pcm

    rate, seconds = 48_000, 0.5
    t = np.arange(int(rate * seconds)) / rate
    tone = (np.sin(2 * np.pi * 440 * t) * 16000).astype(np.int16)
    stereo = np.repeat(tone[:, None], 2, axis=1).reshape(-1)
    frame = rtc.AudioFrame(stereo.tobytes(), rate, 2, len(tone))
    pcm = to_whisper_pcm(frame)
    assert pcm.dtype == np.float32 and len(pcm) == 8000
    assert 0.45 < float(np.abs(pcm).max()) < 0.5


def test_embedding_prefixes_per_model_family():
    bge_q, bge_p = prefixes_for("BAAI/bge-small-en-v1.5")
    assert bge_q.startswith("Represent this sentence") and bge_p == ""
    assert prefixes_for("intfloat/multilingual-e5-large") == ("query: ", "passage: ")
    assert prefixes_for("nomic-ai/nomic-embed-text-v1.5") == ("search_query: ", "search_document: ")
    assert prefixes_for("BAAI/bge-m3") == ("", "")
    assert prefixes_for("sentence-transformers/all-MiniLM-L6-v2") == ("", "")


class _FakeLocal:
    model_name, provider = "small", "faster-whisper"

    def __init__(self):
        self.calls = 0

    def warm_up(self):
        pass

    def transcribe_file(self, data, language=None):
        from yanna.voice.whisper import Transcript

        self.calls += 1
        return Transcript("local text", "en", 0.9, 1.0, 0.1)

    def transcribe_pcm(self, audio, language=None, prompt=None):
        return self.transcribe_file(b"", language)


def _groq(handler):
    import httpx

    from yanna.voice.whisper import GroqTranscriber

    return GroqTranscriber("gsk_test", transport=httpx.MockTransport(handler))


def test_groq_request_and_response_mapping():
    import httpx

    from yanna.voice.whisper import to_wav

    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["authorization"]
        seen["url"] = str(req.url)
        seen["body"] = req.read()
        return httpx.Response(200, json={"text": " Hello Yanna. ", "language": "English", "duration": 1.5})

    g = _groq(handler)
    webm = b"\x1a\x45\xdf\xa3" + b"\0" * 64
    t = g.transcribe_file(webm)
    assert (t.text, t.language, t.duration, t.engine) == ("Hello Yanna.", "en", 1.5, "groq")
    assert seen["auth"] == "Bearer gsk_test" and seen["url"].endswith("/openai/v1/audio/transcriptions")
    assert b'filename="audio.webm"' in seen["body"] and b"whisper-large-v3-turbo" in seen["body"]
    assert b"verbose_json" in seen["body"]

    t = g.transcribe_pcm(np.zeros(16_000, dtype=np.float32), "tl")
    assert b'filename="audio.wav"' in seen["body"] and b'name="language"\r\n\r\ntl' in seen["body"]
    wav = to_wav(np.zeros(16_000, dtype=np.float32))
    assert wav[:4] == b"RIFF" and len(wav) == 44 + 32_000


def test_groq_rate_limit_falls_back_to_local_and_pauses():
    import httpx

    from yanna.voice.whisper import FallbackTranscriber

    hits = {"n": 0}

    def handler(req):
        hits["n"] += 1
        return httpx.Response(429, headers={"retry-after": "120"}, json={"error": {"message": "rate limit"}})

    local = _FakeLocal()
    f = FallbackTranscriber(_groq(handler), lambda: local)
    for _ in range(3):
        t = f.transcribe_file(b"OggS" + b"\0" * 32)
        assert (t.text, t.engine) == ("local text", "local")
    assert hits["n"] == 1  # paused for retry-after instead of hammering Groq
    assert local.calls == 3


def test_groq_network_error_and_bad_key_fall_back():
    import httpx

    from yanna.voice.whisper import FallbackTranscriber

    def offline(req):
        raise httpx.ConnectError("no route")

    local = _FakeLocal()
    assert FallbackTranscriber(_groq(offline), lambda: local).transcribe_file(b"OggS").engine == "local"
    bad_key = FallbackTranscriber(_groq(lambda r: httpx.Response(401, json={})), lambda: local)
    assert bad_key.transcribe_file(b"OggS").engine == "local"


def test_make_transcriber_picks_backend():
    from yanna.config import Settings
    from yanna.voice.whisper import FallbackTranscriber, WhisperTranscriber, make_transcriber

    assert isinstance(make_transcriber(Settings(_env_file=None, stt_provider="local")), WhisperTranscriber)
    auto_no_key = Settings(_env_file=None)
    if not auto_no_key.groq_api_key:  # GROQ_API_KEY may be set in the environment
        assert isinstance(make_transcriber(auto_no_key), WhisperTranscriber)
    with_key = Settings(_env_file=None, GROQ_API_KEY="gsk_x")
    m = make_transcriber(with_key)
    assert isinstance(m, FallbackTranscriber) and m.provider == "groq"


MODELS = Path("data/models")


@pytest.mark.skipif(not (MODELS / "whisper").exists(), reason="Whisper model not downloaded (run `yanna transcribe`)")
def test_whisper_transcribes_a_synthetic_recording(tmp_path):
    """Windows SAPI says a sentence; Whisper (as used by /api/transcribe) must get the key words."""
    import subprocess
    import sys

    if sys.platform != "win32":
        pytest.skip("uses Windows speech synthesis")
    wav = tmp_path / "q.wav"
    ps = (
        "Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.SetOutputToWaveFile('{wav}'); $s.Speak('What is the torque for the flange bolt?'); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, timeout=60)
    from yanna.config import Settings
    from yanna.voice.whisper import WhisperTranscriber

    s = Settings(_env_file=None)
    start = time.perf_counter()
    t = WhisperTranscriber(s.whisper_model, "cpu", "int8", MODELS).transcribe_file(wav.read_bytes())
    assert t.language == "en"
    assert "torque" in t.text.lower() and "flange" in t.text.lower(), t.text
    assert time.perf_counter() - start < 120
