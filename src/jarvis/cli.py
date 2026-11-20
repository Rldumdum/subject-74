"""Command line: `uv run jarvis <command>`."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

from jarvis.config import get_settings


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="jarvis", description="Personal RAG assistant")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("migrate", help="Apply database migrations")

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

    p = sub.add_parser("ingest", help="Ingest files or folders directly (bulk import)")
    p.add_argument("paths", nargs="+", type=Path)
    p.add_argument("--email", required=True, help="Owner's email")
    p.add_argument("--tenant", required=True)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("pgserver", "httpx", "httpx2", "huggingface_hub"):  # per-request / per-pg_ctl INFO logs
        logging.getLogger(noisy).setLevel(logging.WARNING)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    settings = get_settings()

    if args.cmd == "migrate":
        asyncio.run(_migrate(settings))
    elif args.cmd == "create-user":
        asyncio.run(_create_user(settings, args.tenant, args.email, args.role))
    elif args.cmd == "serve":
        import uvicorn

        uvicorn.run(
            "jarvis.api.main:app",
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


async def _migrate(settings) -> None:
    from jarvis.db import migrate, resolve_database_urls

    admin_url, _ = resolve_database_urls(settings)
    applied = await migrate(admin_url, settings)
    print("applied:", ", ".join(applied) if applied else "nothing (up to date)")


async def _create_user(settings, tenant: str, email: str, role: str) -> None:
    from jarvis.accounts import create_user
    from jarvis.db import migrate, resolve_database_urls

    admin_url, _ = resolve_database_urls(settings)
    await migrate(admin_url, settings)
    user, key = await create_user(admin_url, tenant, email, role)
    print(f"user {user.email} in tenant {tenant} ({user.tenant_id})")
    print(f"API key (shown once): {key}")


async def _worker(settings) -> None:
    from jarvis.container import Container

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
    from jarvis.domain import User

    async with c.db.system() as conn:
        row = await conn.fetchrow(
            "select u.id, u.tenant_id, u.email, u.role from users u join tenants t on t.id = u.tenant_id"
            " where t.name = $1 and u.email = $2",
            tenant,
            email.strip().lower(),
        )
    if row is None:
        sys.exit(f"No user {email} in tenant {tenant}; run `jarvis create-user` first.")
    return User(**dict(row))


async def _reindex(settings, tenant: str, email: str, ids: list[str], all_docs: bool) -> None:
    from uuid import UUID

    from jarvis.container import Container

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
    from jarvis.container import Container
    from jarvis.ingestion.parsers import KIND_BY_EXT
    from jarvis.sources import UnsupportedFile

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
