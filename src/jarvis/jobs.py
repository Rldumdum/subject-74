"""Postgres-backed job queue: durable, retried, and safe with several workers (SKIP LOCKED)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import asyncpg

from jarvis.db import Database

log = logging.getLogger(__name__)

Handler = Callable[[asyncpg.Record], Awaitable[None]]

_CLAIM = """
update jobs set status = 'running', locked_at = now(), attempts = attempts + 1
where id = (
  select id from jobs where status = 'queued' and run_after <= now()
  order by id for update skip locked limit 1
)
returning id, tenant_id, kind, payload, attempts
"""

_REQUEUE_STALE = """
update jobs set status = 'queued' where status = 'running' and locked_at < now() - interval '15 minutes'
"""


async def enqueue(conn: asyncpg.Connection, tenant_id: UUID, kind: str, payload: dict[str, Any]) -> int:
    return await conn.fetchval(
        "insert into jobs (tenant_id, kind, payload) values ($1, $2, $3) returning id", tenant_id, kind, payload
    )


class Worker:
    def __init__(self, db: Database, handlers: dict[str, Handler], max_attempts: int = 3, poll_seconds: float = 1.0):
        self.db = db
        self.handlers = handlers
        self.max_attempts = max_attempts
        self.poll_seconds = poll_seconds

    async def run_once(self) -> bool:
        """Claim and run one job. Returns False when the queue is empty."""
        async with self.db.system() as conn:
            job = await conn.fetchrow(_CLAIM)
        if job is None:
            return False
        handler = self.handlers.get(job["kind"])
        heartbeat = asyncio.create_task(self._heartbeat(job["id"]))
        try:
            if handler is None:
                raise RuntimeError(f"no handler for job kind {job['kind']!r}")
            await handler(job)
        except Exception as e:
            final = job["attempts"] >= self.max_attempts
            log.exception("job %s (%s) failed, attempt %s", job["id"], job["kind"], job["attempts"])
            async with self.db.system() as conn:
                await conn.execute(
                    "update jobs set status = $2, last_error = $3, locked_at = null,"
                    " run_after = now() + make_interval(secs => $4) where id = $1",
                    job["id"],
                    "failed" if final else "queued",
                    f"{type(e).__name__}: {e}"[:2000],
                    float(2 ** job["attempts"]),
                )
        else:
            async with self.db.system() as conn:
                await conn.execute("update jobs set status = 'done', locked_at = null where id = $1", job["id"])
        finally:
            heartbeat.cancel()
        return True

    async def _heartbeat(self, job_id: int, every: float = 60.0) -> None:
        """Keep locked_at fresh so a long job (OCR of a big scan) isn't re-queued as stale."""
        while True:
            await asyncio.sleep(every)
            try:
                async with self.db.system() as conn:
                    await conn.execute("update jobs set locked_at = now() where id = $1 and status = 'running'", job_id)
            except Exception:
                log.warning("heartbeat for job %s failed", job_id, exc_info=True)

    async def drain(self, limit: int = 1000) -> int:
        """Run until no job is ready (used by tests and the CLI ingest command)."""
        n = 0
        while n < limit and await self.run_once():
            n += 1
        return n

    async def run_forever(self, stop: asyncio.Event) -> None:
        log.info("worker started")
        ticks = 0
        while not stop.is_set():
            try:
                if ticks % 60 == 0:
                    async with self.db.system() as conn:
                        await conn.execute(_REQUEUE_STALE)
                ticks += 1
                if await self.run_once():
                    continue
            except Exception:
                log.exception("worker loop error")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                pass
        log.info("worker stopped")
