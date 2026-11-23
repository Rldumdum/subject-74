"""Voice + embedding units that need no database."""

import time
import uuid
from pathlib import Path

import numpy as np
import pytest

from subject74.accounts import issue_voice_grant, verify_voice_grant
from subject74.adapters.embeddings import prefixes_for
from subject74.domain import User

KEY = b"k" * 32


def user() -> User:
    return User(id=uuid.uuid4(), tenant_id=uuid.uuid4(), email="a@example.com", role="admin")


def test_voice_grant_roundtrip_tamper_and_expiry():
    u = user()
    grant = issue_voice_grant(KEY, u, 60)
    assert grant.startswith("s74v_")
    claims = verify_voice_grant(KEY, grant)
    assert claims["u"] == str(u.id) and claims["t"] == str(u.tenant_id)

    assert verify_voice_grant(b"x" * 32, grant) is None  # other server's key
    payload, sig = grant.split(".")
    assert verify_voice_grant(KEY, payload[:-2] + "AA." + sig) is None  # edited claims
    assert verify_voice_grant(KEY, "s74v_garbage") is None
    assert verify_voice_grant(KEY, issue_voice_grant(KEY, u, -1)) is None  # expired


def test_speakable_strips_citations_and_markdown():
    from subject74.voice.agent import speakable

    assert speakable("The bolt takes **25 Nm** [1][2].") == "The bolt takes 25 Nm."
    assert speakable(" [3]") == ""
    assert speakable("# Title\n- item `code`") == "Title\nitem code"


def test_livekit_frames_become_16k_mono_float():
    from livekit import rtc

    from subject74.voice.agent import to_whisper_pcm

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
        from subject74.voice.whisper import Transcript

        self.calls += 1
        return Transcript("local text", "en", 0.9, 1.0, 0.1)

    def transcribe_pcm(self, audio, language=None, prompt=None):
        return self.transcribe_file(b"", language)


def _groq(handler):
    import httpx

    from subject74.voice.whisper import GroqTranscriber

    return GroqTranscriber("gsk_test", transport=httpx.MockTransport(handler))


def test_groq_request_and_response_mapping():
    import httpx

    from subject74.voice.whisper import to_wav

    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["authorization"]
        seen["url"] = str(req.url)
        seen["body"] = req.read()
        return httpx.Response(200, json={"text": " Hello Subject 74. ", "language": "English", "duration": 1.5})

    g = _groq(handler)
    webm = b"\x1a\x45\xdf\xa3" + b"\0" * 64
    t = g.transcribe_file(webm)
    assert (t.text, t.language, t.duration, t.engine) == ("Hello Subject 74.", "en", 1.5, "groq")
    assert seen["auth"] == "Bearer gsk_test" and seen["url"].endswith("/openai/v1/audio/transcriptions")
    assert b'filename="audio.webm"' in seen["body"] and b"whisper-large-v3-turbo" in seen["body"]
    assert b"verbose_json" in seen["body"]

    t = g.transcribe_pcm(np.zeros(16_000, dtype=np.float32), "tl")
    assert b'filename="audio.wav"' in seen["body"] and b'name="language"\r\n\r\ntl' in seen["body"]
    wav = to_wav(np.zeros(16_000, dtype=np.float32))
    assert wav[:4] == b"RIFF" and len(wav) == 44 + 32_000


def test_groq_rate_limit_falls_back_to_local_and_pauses():
    import httpx

    from subject74.voice.whisper import FallbackTranscriber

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

    from subject74.voice.whisper import FallbackTranscriber

    def offline(req):
        raise httpx.ConnectError("no route")

    local = _FakeLocal()
    assert FallbackTranscriber(_groq(offline), lambda: local).transcribe_file(b"OggS").engine == "local"
    bad_key = FallbackTranscriber(_groq(lambda r: httpx.Response(401, json={})), lambda: local)
    assert bad_key.transcribe_file(b"OggS").engine == "local"


def test_noise_segments_and_phantom_phrases_are_dropped():
    import httpx

    from subject74.voice.agent import is_phantom
    from subject74.voice.whisper import is_speech

    assert is_speech(0.1, -0.3) and not is_speech(0.8, -1.4) and is_speech(0.8, -0.2)
    assert not is_speech(0.0, -0.1, compression_ratio=3.1)  # "the the the the ..." loop

    segs = [
        {"text": " What's the torque?", "no_speech_prob": 0.02, "avg_logprob": -0.2, "compression_ratio": 1.1},
        {"text": " Thank you.", "no_speech_prob": 0.85, "avg_logprob": -1.3, "compression_ratio": 0.8},
    ]
    g = _groq(lambda r: httpx.Response(200, json={"text": "x", "language": "english", "duration": 3, "segments": segs}))
    assert g.transcribe_file(b"OggS").text == "What's the torque?"

    assert is_phantom("Thank you.", 1.2) and is_phantom(" you", 0.6) and is_phantom("...", 0.5)
    assert not is_phantom("Thank you.", 4.0)  # long enough to be real
    assert not is_phantom("Yes.", 0.8) and not is_phantom("What is a femur?", 1.5)


def test_goodbye_ends_the_call_but_mentions_of_bye_do_not():
    from subject74.voice.agent import is_goodbye

    for said in ["Goodbye!", "Bye Subject 74", "Okay, bye bye.", "That's all for now, thanks", "See you tomorrow!",
                 "Sige na, bye", "Paalam", "Good night Subject 74", "Please end the call", "hang up",
                 "I'm done for today"]:  # fmt: skip
        assert is_goodbye(said), said
    for said in ["What is a bye-law?", "How do I say goodbye politely in a business email to my client?",
                 "Who said bye to the team in the meeting notes from Monday last week?",
                 "What's the torque?", "Hello Subject 74"]:  # fmt: skip
        assert not is_goodbye(said), said


def _fast(monkeypatch, words_per_s: float = 1000.0):
    """Shrink the small-talk timings so the tests run in a fraction of a second."""
    from subject74.voice import agent

    monkeypatch.setattr(agent, "FIRST_LINE_S", 0.15)
    monkeypatch.setattr(agent, "PAUSE_S", 0.1)
    monkeypatch.setattr(agent, "SLOW_PAUSE_S", 0.1)
    monkeypatch.setattr(agent, "speech_seconds", lambda text: len(text.split()) / words_per_s)


class _FakeTalk:
    def __init__(self, lines, delay=0.0):
        self._lines, self._delay, self.asked = lines, delay, []

    async def lines(self, question):
        import asyncio

        self.asked.append(question)
        await asyncio.sleep(self._delay)
        return list(self._lines)


def _client(stream, small_talk=None, events=None):
    import httpx

    from subject74.voice.agent import Subject74Client

    async def on_event(e, d):
        if events is not None:
            events.append(e)

    client = Subject74Client("http://api", "s74v_x", None, on_event, small_talk)
    client.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=_Stream(stream))))
    return client


def _sse(event: str, data: str) -> bytes:
    return f"event: {event}\ndata: {data}\n\n".encode()


async def test_quick_answers_come_without_small_talk(monkeypatch):
    """An answer that starts before the first line is due is just the answer: no talk, no bridge."""
    _fast(monkeypatch)

    async def stream():
        yield _sse("meta", '{"conversation_id": "c1", "title": "t"}')
        yield _sse("status", '{"stage": "thinking"}')
        yield _sse("delta", '{"text": "Your module says X [1]."}')
        yield _sse("done", '{"citations": []}')

    events: list[str] = []
    talk = _FakeTalk(["Ooh, modules, my favourite."])
    client = _client(stream(), talk, events)
    spoken = [p async for p in client.ask("what does my module say?") if isinstance(p, str)]
    assert spoken == ["Your module says X."]  # citations aren't read aloud
    assert talk.asked == ["what does my module say?"] and "done" in events
    await client.aclose()


async def test_small_talk_fills_the_wait_then_bridges_into_the_answer(monkeypatch):
    """While she searches she chats (the written lines, in order, each flushed on its own); when
    the answer comes she leads in with "found it" in the same breath as its first sentence."""
    import asyncio

    from livekit.agents.types import FlushSentinel

    from subject74.voice.agent import FOUND, SEARCH_LINES

    _fast(monkeypatch)

    async def stream():
        yield _sse("meta", '{"conversation_id": "c1", "title": "t"}')
        yield _sse("status", '{"stage": "thinking"}')
        await asyncio.sleep(0.3)  # the written lines are ready by now
        yield _sse("status", '{"stage": "searching"}')
        await asyncio.sleep(0.6)
        yield _sse("status", '{"stage": "searching"}')  # a second search: no second "notes" line
        yield _sse("delta", '{"text": "Bones support the body."}')
        yield _sse("done", '{"citations": []}')

    talk = _FakeTalk(["Oh, the skeleton, nice.", "Lots of moving parts there.", "Let me line it up."], delay=0.05)
    client = _client(stream(), talk)
    out = [p async for p in client.ask("what do bones do?")]
    spoken = [p.strip() for p in out if isinstance(p, str)]

    assert spoken[0] == "Oh, the skeleton, nice."  # small talk first (search started later)
    assert sum(s in SEARCH_LINES for s in spoken) == 0  # she was already talking: no "checking your notes"
    assert spoken[1] == "Lots of moving parts there."
    answer_at = spoken.index("Bones support the body.")
    assert spoken[answer_at - 1] in FOUND  # the bridge...
    assert not isinstance(out[out.index(spoken[answer_at - 1] + " ") + 1], FlushSentinel)  # ...in the same breath
    for i, p in enumerate(out[: out.index(spoken[answer_at - 1] + " ")]):
        if isinstance(p, str):
            assert isinstance(out[i + 1], FlushSentinel)  # every waiting line is spoken right away
    await client.aclose()


async def test_lines_wait_for_the_previous_one_to_be_said(monkeypatch):
    """No backlog: a line goes out only once the one before should have finished playing, so a
    late answer never queues behind a pile of small talk."""
    import asyncio

    _fast(monkeypatch, words_per_s=10.0)  # a 4-word line takes 0.4 s to say

    async def stream():
        yield _sse("meta", '{"conversation_id": "c1", "title": "t"}')
        yield _sse("status", '{"stage": "thinking"}')
        await asyncio.sleep(0.9)
        yield _sse("delta", '{"text": "Here it is."}')
        yield _sse("done", '{"citations": []}')

    client = _client(stream(), _FakeTalk(["One two three four.", "Five six seven eight.", "Nine ten eleven twelve."]))
    loop = asyncio.get_running_loop()
    start, times = loop.time(), []
    async for p in client.ask("tell me"):
        if isinstance(p, str):
            times.append((p.strip(), loop.time() - start))
    lines = [t for s, t in times if s in ("One two three four.", "Five six seven eight.", "Nine ten eleven twelve.")]
    # 0.15 s in, then each 0.4 s line + 0.1 s pause: 0.15, 0.65 (the third would be due at 1.15, after the answer)
    assert len(lines) == 2 and lines[1] - lines[0] >= 0.45
    await client.aclose()


async def test_canned_lines_and_tool_lines_without_written_small_talk(monkeypatch):
    """No small-talk model (or it's slow): a canned opener, then "keep going" lines; a tool line
    when she starts using a tool; nothing more once the answer is flowing."""
    import asyncio

    from subject74.voice.agent import KEEP_GOING, OPENERS, READY, TOOL_FILLERS

    _fast(monkeypatch)

    async def stream():
        yield _sse("meta", '{"conversation_id": "c1", "title": "t"}')
        yield _sse("status", '{"stage": "thinking"}')
        await asyncio.sleep(0.4)  # opener at 0.15 s, a "keep going" line after it
        yield _sse("status", '{"stage": "tool", "tool": "open_in_browser", "label": "Opening the browser"}')
        await asyncio.sleep(0.1)
        yield _sse("status", '{"stage": "thinking"}')
        yield _sse("delta", '{"text": "Opened YouTube for you."}')
        await asyncio.sleep(0.5)  # mid-answer pause: no more talk
        yield _sse("delta", '{"text": " Enjoy!"}')
        yield _sse("done", '{"citations": []}')

    client = _client(stream(), None)
    spoken = [p.strip() async for p in client.ask("open youtube") if isinstance(p, str)]
    assert spoken[0] in OPENERS
    assert spoken[1] == KEEP_GOING[0]  # "still digging" before "nearly done"
    tool_at = next(i for i, s in enumerate(spoken) if s in TOOL_FILLERS["browser"])
    assert all(s in KEEP_GOING for s in spoken[1:tool_at])
    assert spoken[tool_at + 1] in READY  # no search: a plain "Okay." lead-in
    assert spoken[tool_at + 2 :] == ["Opened YouTube for you.", "Enjoy!"]
    await client.aclose()


async def test_goodbye_turns_and_answers_that_open_with_a_lead_in_are_not_padded(monkeypatch):
    import asyncio

    from subject74.voice.agent import FOUND, READY

    _fast(monkeypatch)

    async def stream(text):
        yield _sse("meta", '{"conversation_id": "c1", "title": "t"}')
        await asyncio.sleep(0.3)
        yield _sse("delta", '{"text": "%s"}' % text)
        yield _sse("done", '{"citations": []}')

    talk = _FakeTalk(["Aw, leaving already."])
    client = _client(stream("Bye, take care!"), talk)
    assert [p async for p in client.ask("bye!", chatty=False) if isinstance(p, str)] == ["Bye, take care!"]
    assert talk.asked == []  # nothing sent to the small-talk model
    await client.aclose()

    client = _client(stream("Okay, so it's Tuesday."), _FakeTalk(["Let me look at the calendar."]))
    spoken = [p.strip() async for p in client.ask("what day is it?") if isinstance(p, str)]
    assert spoken[-1] == "Okay, so it's Tuesday." and spoken[-2] not in FOUND + READY
    await client.aclose()


def test_small_talk_drops_questions_hesitations_and_rambling():
    from subject74.voice.agent import clean_small_talk

    raw = [
        "Ooh, the skeleton, nice", "Do you like biology?", "Uhm, let me see.", "Hmm, okay.", "Bones are cool, right.",
        "**Lots** of moving parts there.", "This one is a really long sentence that just keeps going and going on and on forever.",
        42, "   ", "Let me line it up.", "Almost.", "Nearly.", "Extra line.",
    ]  # fmt: skip
    assert clean_small_talk(raw) == [
        "Ooh, the skeleton, nice.", "Lots of moving parts there.", "Let me line it up.", "Almost.", "Nearly.",
    ]  # fmt: skip
    assert clean_small_talk(None) == [] and clean_small_talk({"lines": 1}) == []


async def test_small_talk_calls_groq_and_falls_back_quietly():
    import json

    import httpx

    from subject74.voice.agent import SmallTalk

    seen = {}

    def ok(request):
        seen.update(json.loads(request.content))
        content = json.dumps({"lines": ["Oh, bones, nice.", "Want me to?"]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    talk = SmallTalk("gsk_x", "qwen/qwen3.8-27b")
    talk.http = httpx.AsyncClient(transport=httpx.MockTransport(ok))
    assert await talk.lines("what do bones do?") == ["Oh, bones, nice."]
    assert seen["model"] == "qwen/qwen3.8-27b" and seen["reasoning_effort"] == "none"
    assert seen["messages"][1] == {"role": "user", "content": "what do bones do?"}

    for bad in (httpx.Response(429, json={}), httpx.Response(200, text="not json")):
        calls = []
        talk.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r, bad=bad: calls.append(1) or bad))
        assert await talk.lines("x") == [] and len(calls) == 2  # retried once, then canned lines

    attempts = []

    def blip_then_ok(request):
        attempts.append(1)
        return httpx.Response(503, json={}) if len(attempts) == 1 else ok(request)

    talk.http = httpx.AsyncClient(transport=httpx.MockTransport(blip_then_ok))
    assert await talk.lines("x") == ["Oh, bones, nice."] and len(attempts) == 2
    await talk.aclose()


async def test_answers_are_spoken_sentence_by_sentence():
    from livekit.agents.types import FlushSentinel

    from subject74.voice.agent import speak_by_sentence

    async def pieces():
        for p in ["Hmm. ", FlushSentinel(), "Your note lists five main", " functions of bones.", " It also says", " adults have 206 bones. Ok. Want", " more?"]:
            yield p

    out = [p async for p in speak_by_sentence(pieces())]
    segments, cur = [], ""
    for p in out:
        if isinstance(p, FlushSentinel):
            segments.append(cur)
            cur = ""
        else:
            cur += p
    segments.append(cur)
    assert [s.strip() for s in segments] == [
        "Hmm.",
        "Your note lists five main functions of bones.",
        "It also says adults have 206 bones.",
        "Ok. Want more?",  # too short to be its own request
    ]


class _Stream(__import__("httpx").AsyncByteStream):
    def __init__(self, gen):
        self.gen = gen

    async def __aiter__(self):
        async for chunk in self.gen:
            yield chunk


def test_make_transcriber_picks_backend():
    from subject74.config import Settings
    from subject74.voice.whisper import FallbackTranscriber, WhisperTranscriber, make_transcriber

    assert isinstance(make_transcriber(Settings(_env_file=None, stt_provider="local")), WhisperTranscriber)
    auto_no_key = Settings(_env_file=None)
    if not auto_no_key.groq_api_key:  # GROQ_API_KEY may be set in the environment
        assert isinstance(make_transcriber(auto_no_key), WhisperTranscriber)
    with_key = Settings(_env_file=None, GROQ_API_KEY="gsk_x")
    m = make_transcriber(with_key)
    assert isinstance(m, FallbackTranscriber) and m.provider == "groq"


MODELS = Path("data/models")


@pytest.mark.skipif(not (MODELS / "whisper").exists(), reason="Whisper model not downloaded (run `subject74 transcribe`)")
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
    from subject74.config import Settings
    from subject74.voice.whisper import WhisperTranscriber

    s = Settings(_env_file=None)
    start = time.perf_counter()
    t = WhisperTranscriber(s.whisper_model, "cpu", "int8", MODELS).transcribe_file(wav.read_bytes())
    assert t.language == "en"
    assert "torque" in t.text.lower() and "flange" in t.text.lower(), t.text
    assert time.perf_counter() - start < 120
