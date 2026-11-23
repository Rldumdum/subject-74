"""Command line: `uv run subject74 <command>`."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

from subject74.config import get_settings


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="subject74", description="Personal RAG assistant")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Create MongoDB indexes and the Atlas Vector Search index, then wait until it's ready")

    p = sub.add_parser("create-user", help="Create a user (and tenant) and print an API key")
    p.add_argument("--tenant", required=True)
    p.add_argument("--email", required=True)
    p.add_argument("--role", choices=["admin", "member"], default="admin")

    p = sub.add_parser("serve", help="Run the API + chat UI (and an in-process worker)")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--reload", action="store_true")

    sub.add_parser("worker", help="Run a standalone ingestion/memory worker")

    p = sub.add_parser("reindex", help="Re-run ingestion (OCR, images, chunking) for existing documents")
    p.add_argument("source_ids", nargs="*", help="Source ids; omit with --all")
    p.add_argument("--all", action="store_true", help="Every document in the tenant")
    p.add_argument("--email", required=True)
    p.add_argument("--tenant", required=True)

    sub.add_parser("reembed", help="Re-embed every chunk with the configured embedding model (after changing it)")
    sub.add_parser("backfill-memory", help="Put every recorded conversation turn that isn't in memory yet into it")
    sub.add_parser("update-profiles", help="Refresh what Subject 74 knows about each user now (normally automatic)")

    sub.add_parser("voice-agent", help="Run the LiveKit voice agent (Whisper/Deepgram STT, Deepgram TTS)")

    p = sub.add_parser("livekit", help="Run a local LiveKit server in dev mode (downloads it on first use)")
    p.add_argument("--version", default=None, help="livekit-server release, e.g. 1.9.4 (default: latest)")
    p.add_argument("--lan", action="store_true", help="Also listen on the LAN so the mobile app can join calls")
    p.add_argument("--node-ip", default=None, help="Address to advertise to clients (default with --lan: this PC's LAN IP)")

    p = sub.add_parser("transcribe", help="Transcribe an audio file (Groq or local Whisper; checks the setup)")
    p.add_argument("file", type=Path)

    p = sub.add_parser("ingest", help="Ingest files or folders directly (bulk import)")
    p.add_argument("paths", nargs="+", type=Path)
    p.add_argument("--email", required=True, help="Owner's email")
    p.add_argument("--tenant", required=True)

    args = parser.parse_args(argv)
    if args.cmd != "voice-agent":  # LiveKit sets up its own (colored) logging
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("pymongo", "httpx", "httpx2", "huggingface_hub", "faster_whisper"):  # per-request / per-pg_ctl INFO logs
        logging.getLogger(noisy).setLevel(logging.WARNING)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    settings = get_settings()

    if args.cmd == "init":
        asyncio.run(_init(settings))
    elif args.cmd == "reembed":
        asyncio.run(_reembed(settings))
    elif args.cmd == "backfill-memory":
        asyncio.run(_maintain(settings, "backfill"))
    elif args.cmd == "update-profiles":
        asyncio.run(_maintain(settings, "profiles"))
    elif args.cmd == "voice-agent":
        from subject74.voice.agent import run

        run(settings)
    elif args.cmd == "livekit":
        from subject74.voice.livekit_server import run_dev_server

        run_dev_server(settings, args.version, lan=args.lan, node_ip=args.node_ip)
    elif args.cmd == "transcribe":
        from subject74.voice.whisper import make_transcriber

        t = make_transcriber(settings).transcribe_file(args.file.read_bytes())
        print(f"[{t.engine} {t.language}, {t.duration:.1f}s audio in {t.elapsed:.1f}s] {t.text}")
    elif args.cmd == "create-user":
        asyncio.run(_create_user(settings, args.tenant, args.email, args.role))
    elif args.cmd == "serve":
        import uvicorn

        uvicorn.run(
            "subject74.api.main:app",
            host=args.host or settings.host,
            port=args.port or settings.port,
            reload=args.reload,
        )
    elif args.cmd == "worker":
        asyncio.run(_worker(settings))
    elif args.cmd == "ingest":
        asyncio.run(_ingest(settings, args.paths, args.tenant, args.email))
    elif args.cmd == "reindex":
        if not args.all and not args.source_ids:
            parser.error("give source ids or --all")
        asyncio.run(_reindex(settings, args.tenant, args.email, args.source_ids, args.all))


async def _init(settings) -> None:
    from subject74.container import Container

    c = await Container.build(settings)  # creates indexes and waits for the vector index
    try:
        print(f"MongoDB {c.db.name}: indexes ready, Atlas Vector Search index ready ({settings.embed_dim}-d, {c.embedder.name})")
    finally:
        await c.close()


async def _reembed(settings) -> None:
    from subject74.container import Container

    c = await Container.build(settings, check_embedding=False)
    try:
        n = await c.pipeline.reembed_all()
        print(f"re-embedded {n} chunks with {c.embedder.signature}")
    finally:
        await c.close()


async def _maintain(settings, what: str) -> None:
    from subject74.container import Container

    c = await Container.build(settings)
    try:
        if what == "backfill":
            n = await c.pipeline.backfill_memory()
            print(f"indexed {n} conversation turns into memory")
        else:
            async for u in c.db.users.find({}, {"tenant_id": 1, "email": 1}):
                tdb = c.db.tenant(u["tenant_id"])
                if await c.profiles.update(tdb, u["_id"]):
                    p = await c.profiles.get(tdb, u["_id"])
                    print(f"{u['email']}: {p['name'] or '(no name)'}, {len(p['facts'])} facts")
    finally:
        await c.close()


async def _create_user(settings, tenant: str, email: str, role: str) -> None:
    from subject74.accounts import create_user
    from subject74.container import Container

    c = await Container.build(settings)
    try:
        user, key = await create_user(c.db, tenant, email, role)
    finally:
        await c.close()
    print(f"user {user.email} in tenant {tenant} ({user.tenant_id})")
    print(f"API key (shown once): {key}")


async def _worker(settings) -> None:
    from subject74.container import Container

    c = await Container.build(settings)
    stop = asyncio.Event()
    if sys.platform != "win32":
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
    try:
        await c.worker.run_forever(stop)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await c.close()


async def _find_user(c, tenant: str, email: str):
    from subject74.accounts import find_user

    user = await find_user(c.db, tenant, email)
    if user is None:
        sys.exit(f"No user {email} in tenant {tenant}; run `subject74 create-user` first.")
    return user


async def _reindex(settings, tenant: str, email: str, ids: list[str], all_docs: bool) -> None:
    from uuid import UUID

    from subject74.container import Container

    c = await Container.build(settings)
    try:
        user = await _find_user(c, tenant, email)
        if all_docs:
            ids = [str(s["id"]) for s in await c.sources.list(user) if s["kind"] != "conversation"]
        for sid in ids:
            src = await c.sources.reindex(user, UUID(sid))
            print(f"queued {src['title']}" if src else f"skip {sid}: not found")
        print("processing… (OCR takes a few seconds per scanned page)")
        await c.worker.drain()
        for sid in ids:
            s = await c.sources.get(user, UUID(sid))
            if s:
                m = s["meta"]
                print(
                    f"{s['status']:>7}  {s['title']}: {m.get('pages', 0)} pages, {len(m.get('ocr_pages', []))} via OCR,"
                    f" {m.get('images', 0)} images, {m.get('chunks', 0)} chunks" + (f"  ({s['error']})" if s["error"] else "")
                )
    finally:
        await c.close()


async def _ingest(settings, paths: list[Path], tenant: str, email: str) -> None:
    from subject74.container import Container
    from subject74.ingestion.parsers import KIND_BY_EXT
    from subject74.sources import UnsupportedFile

    c = await Container.build(settings)
    try:
        user = await _find_user(c, tenant, email)
        files = [f for p in paths for f in ([p] if p.is_file() else sorted(p.rglob("*")))]
        files = [f for f in files if f.is_file() and f.suffix.lower() in KIND_BY_EXT]
        for f in files:
            try:
                src = await c.sources.add_path(user, f)
                print(f"{'dup ' if src['duplicate'] else 'add '} {f}")
            except UnsupportedFile as e:
                print(f"skip {f}: {e}")
        n = await c.worker.drain()
        print(f"processed {n} job(s)")
        for s in await c.sources.list(user):
            if s["status"] == "failed":
                print(f"FAILED {s['title']}: {s['error']}")
    finally:
        await c.close()
