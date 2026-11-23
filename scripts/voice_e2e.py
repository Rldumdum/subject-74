"""End-to-end voice check without a microphone: a scripted LiveKit participant speaks a WAV
question to the Subject 74 agent and verifies the whole loop.

    speech (WAV) -> LiveKit -> agent STT (Groq/local Whisper or Deepgram) -> POST /api/chat (RAG over a
    note seeded for this run) -> answer with citations on the data channel -> Deepgram TTS audio back

It creates a throwaway tenant + user directly in the configured database, seeds one note,
and removes that tenant again at the end. Run it against a separate test stack, e.g.:

    SUBJECT74_MONGODB_DB=subject74_test SUBJECT74_PORT=8199 SUBJECT74_LIVEKIT_AGENT_NAME=subject74-e2e uv run subject74 serve
    SUBJECT74_MONGODB_DB=subject74_test SUBJECT74_API_URL=http://127.0.0.1:8199 SUBJECT74_LIVEKIT_AGENT_NAME=subject74-e2e \\
        SUBJECT74_VOICE_AGENT_PORT=8182 uv run subject74 voice-agent
    SUBJECT74_MONGODB_DB=subject74_test uv run python scripts/voice_e2e.py question.wav --api http://127.0.0.1:8199
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
import wave
from pathlib import Path

import httpx
import numpy as np
from livekit import rtc

from subject74.accounts import create_user
from subject74.config import get_settings
from subject74.db import TENANT_COLLECTIONS, Database

NOTE_TITLE = "Skeletal system quick facts"
NOTE_TEXT = (
    "Functions of the skeletal system. The skeletal system has five main functions: body support, "
    "protection of internal organs, body movement through levers for muscles, mineral storage of calcium "
    "and phosphate, and blood cell production in red bone marrow (hematopoiesis). An adult has 206 bones."
)


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        assert w.getsampwidth() == 2, "16-bit PCM WAV expected"
        rate, ch = w.getframerate(), w.getnchannels()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1).astype(np.int16)
    return pcm, rate


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("wav", type=Path, help="16-bit PCM WAV with a spoken question")
    ap.add_argument("--api", default="http://127.0.0.1:8199")
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--expect", default="skeletal", help="word Subject 74 must hear in the question")
    ap.add_argument("--barge-in", action="store_true", help="speak over the greeting instead of waiting for it")
    ap.add_argument("--save-audio", type=Path, help="write what Subject 74 said after the question to this WAV")
    args = ap.parse_args()

    settings = get_settings()
    db = Database(settings.mongodb_uri, settings.mongodb_db, embed_dim=settings.embed_dim, embed_signature="")
    await db.connect(wait_for_index=False, check_embedding=False)
    user, key = await create_user(db, f"voice-e2e-{uuid.uuid4().hex[:6]}", "e2e@example.com")
    print(f"db {settings.mongodb_db!r}, throwaway tenant {user.tenant_id}")
    report: dict = {"user_said": [], "agent_said": [], "events": [], "agent_audio_s": 0.0}
    try:
        await run(args, key, report)
    finally:
        for name in (*TENANT_COLLECTIONS, "jobs", "users"):
            await db.mdb[name].delete_many({"tenant_id": user.tenant_id})
        await db.tenants.delete_many({"_id": user.tenant_id})
        await db.close()
        print("throwaway tenant removed")
        if args.save_audio and report.get("_audio"):
            with wave.open(str(args.save_audio), "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
                w.writeframes(np.concatenate(report["_audio"]).tobytes())
            print("agent audio saved to", args.save_audio)

    print("\n==== result ====")
    print("Subject 74 heard:   ", " | ".join(report["user_said"]) or "(nothing)")
    print("Subject 74 said:    ", " ".join(report["agent_said"]) or "(nothing)")
    print("events:        ", ", ".join(report["events"]))
    print(f"spoken audio:   {report['agent_audio_s']:.1f}s")
    for k in ("first_transcript_s", "first_answer_text_s", "first_audio_s"):
        if k in report:
            print(f"{k:15} {report[k]:.1f}s after end of question")
    heard = " ".join(report["user_said"]).lower()
    # Searching is Subject 74's call (general questions are answered without it), so it isn't required.
    print("searched:      ", "yes" if "sources" in report["events"] else "no (answered from her own knowledge)")
    ok = args.expect.lower() in heard and report["agent_said"] and "done" in report["events"] and report["agent_audio_s"] > 1
    print("PASS" if ok else "FAIL")
    if not ok:
        raise SystemExit(1)


async def run(args, key: str, report: dict) -> None:
    h = {"Authorization": f"Bearer {key}"}
    async with httpx.AsyncClient(base_url=args.api, headers=h, timeout=60) as api:
        src = (await api.post("/api/notes", json={"title": NOTE_TITLE, "text": NOTE_TEXT})).raise_for_status().json()
        sid = src.get("id") or src.get("source_id")
        for _ in range(120):
            s = (await api.get(f"/api/sources/{sid}")).json()
            if s.get("status") in ("ready", "failed"):
                break
            await asyncio.sleep(1)
        print("note:", s.get("status"))
        await asyncio.sleep(3)  # Atlas Vector Search is ~1 s behind writes
        session = (await api.post("/api/voice/session", json={})).raise_for_status().json()
    print("voice session:", session["room"], "tts:", session.get("tts"))

    room = rtc.Room()
    done = asyncio.Event()
    agent_ready = asyncio.Event()
    t_end_of_question: list[float] = []

    def since_question() -> float | None:
        return time.perf_counter() - t_end_of_question[0] if t_end_of_question else None

    def on_text(reader: rtc.TextStreamReader, identity: str) -> None:
        async def read() -> None:
            text = (await reader.read_all()).strip()
            if not text:
                return
            mine = identity == room.local_participant.identity
            seg = (reader.info.attributes or {}).get("lk.segment_id") or reader.info.stream_id
            said = report["user_said" if mine else "agent_said"]
            segs = report.setdefault("_segs", {})
            if seg in segs:  # the same segment again (interim -> final): replace, don't append
                said[segs[seg]] = text
                return
            segs[seg] = len(said)
            said.append(text)
            el = since_question()
            if el is not None:
                report.setdefault("first_transcript_s" if mine else "first_answer_text_s", el)
            print(f"  [{'you' if mine else 'subject74'}] {text}")

        asyncio.ensure_future(read())

    room.register_text_stream_handler("lk.transcription", on_text)

    @room.on("data_received")
    def on_data(pkt: rtc.DataPacket) -> None:
        if pkt.topic != "subject74":
            return
        msg = json.loads(pkt.data)
        ev = msg.get("event")
        report["events"].append(ev)
        if ev == "ready":
            agent_ready.set()
        if ev == "sources":
            print("  [sources]", [s.get("title") for s in msg["data"].get("sources", msg["data"]) if isinstance(s, dict)])
        if ev in ("done", "error"):
            print(f"  [{ev}]", json.dumps(msg.get("data"))[:200])
        if ev == "end":  # she said goodbye back and hung up
            print("  [end] call ended by Subject 74")
            asyncio.get_event_loop().call_later(1.5, done.set)

    @room.on("track_subscribed")
    def on_track(track: rtc.Track, pub, participant: rtc.RemoteParticipant) -> None:
        if track.kind != rtc.TrackKind.KIND_AUDIO:
            return

        async def listen() -> None:
            quiet_since = None
            async for e in rtc.AudioStream(track, sample_rate=16000, num_channels=1):
                pcm = np.frombuffer(e.frame.data, dtype=np.int16)
                if args.save_audio and since_question() is not None:
                    report.setdefault("_audio", []).append(pcm.copy())
                if pcm.size and np.sqrt(np.mean(pcm.astype(np.float32) ** 2)) > 300:
                    el = since_question()
                    if el is not None:
                        report.setdefault("first_audio_s", el)
                        report["agent_audio_s"] += pcm.size / 16000
                    quiet_since = None
                elif report["agent_audio_s"] > 1:
                    quiet_since = quiet_since or time.perf_counter()
                    if time.perf_counter() - quiet_since > 2.5 and "done" in report["events"]:
                        done.set()

        asyncio.ensure_future(listen())

    await room.connect(session["url"], session["token"])
    pcm, rate = read_wav(args.wav)
    source = rtc.AudioSource(rate, 1)
    track = rtc.LocalAudioTrack.create_audio_track("mic", source)
    await room.local_participant.publish_track(track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

    try:
        await asyncio.wait_for(agent_ready.wait(), 60)
    except TimeoutError:
        print("agent never sent 'ready' (is the voice agent running with the same agent name?)")

    def agent_state() -> str | None:
        for p in room.remote_participants.values():
            if p.kind == rtc.ParticipantKind.PARTICIPANT_KIND_AGENT:
                return p.attributes.get("lk.agent.state")
        return None

    if not args.barge_in:  # like a person: let her finish the greeting first
        deadline = time.perf_counter() + 15
        spoke = False
        while time.perf_counter() < deadline:
            st = agent_state()
            spoke = spoke or st == "speaking"
            if spoke and st == "listening":
                break
            await asyncio.sleep(0.1)
        print(f"greeting {'finished' if spoke else 'not heard'}; agent is {agent_state()}")
    step = rate // 100  # 10 ms frames

    async def push(samples: np.ndarray) -> None:
        for i in range(0, len(samples), step):
            chunk = samples[i : i + step]
            if len(chunk) < step:
                chunk = np.pad(chunk, (0, step - len(chunk)))
            await source.capture_frame(rtc.AudioFrame(chunk.tobytes(), rate, 1, step))

    silence = np.zeros(rate // 2, dtype=np.int16)
    await push(silence)
    print("speaking the question…")
    await push(pcm)
    t_end_of_question.append(time.perf_counter())

    async def keep_quiet() -> None:  # a live mic keeps sending (silent) frames; VAD needs them to end the turn
        while not done.is_set():
            await push(silence)

    quiet = asyncio.ensure_future(keep_quiet())
    try:
        await asyncio.wait_for(done.wait(), args.timeout)
    except TimeoutError:
        print("timed out waiting for the spoken answer")
    quiet.cancel()
    await room.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
