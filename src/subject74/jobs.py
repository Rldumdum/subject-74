"""MongoDB-backed job queue: durable, retried, and safe with several workers (atomic claim)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

from bson import ObjectId
from pymongo import ReturnDocument

from subject74.db import Database, TenantDB, now

log = logging.getLogger(__name__)

Job = dict[str, Any]
Handler = Callable[[Job], Awaitable[None]]

STALE_AFTER = timedelta(minutes=15)


async def enqueue(tdb: TenantDB, kind: str, payload: dict[str, Any]) -> ObjectId:
    """Jobs are queued from inside a tenant's scope, so a job always belongs to the right tenant."""
    res = await tdb._db.jobs.insert_one(
        {
            "tenant_id": tdb.tenant_id,
            "kind": kind,
            "payload": payload,
            "status": "queued",
            "attempts": 0,
            "run_after": now(),
            "created_at": now(),
        }
    )
    return res.inserted_id


async def enqueue_debounced(tdb: TenantDB, kind: str, key: str, payload: dict[str, Any], delay: timedelta) -> None:
    """At most one queued job per key; every call pushes its start back by `delay`, so the job
    runs once activity pauses (e.g. after a conversation goes quiet, not after every message)."""
    await tdb._db.jobs.update_one(
        {"tenant_id": tdb.tenant_id, "kind": kind, "key": key, "status": "queued"},
        {"$set": {"payload": payload, "run_after": now() + delay}, "$setOnInsert": {"attempts": 0, "created_at": now()}},
        upsert=True,
    )


class Worker:
    def __init__(self, db: Database, handlers: dict[str, Handler], max_attempts: int = 3, poll_seconds: float = 1.0):
        self.db = db
        self.handlers = handlers
        self.max_attempts = max_attempts
        self.poll_seconds = poll_seconds

    async def _claim(self) -> Job | None:
        return await self.db.jobs.find_one_and_update(
            {"status": "queued", "run_after": {"$lte": now()}},
            {"$set": {"status": "running", "locked_at": now()}, "$inc": {"attempts": 1}},
            sort=[("run_after", 1), ("_id", 1)],
            return_document=ReturnDocument.AFTER,
        )

    async def run_once(self) -> bool:
        """Claim and run one job. Returns False when the queue is empty."""
        job = await self._claim()
        if job is None:
            return False
        handler = self.handlers.get(job["kind"])
        heartbeat = asyncio.create_task(self._heartbeat(job["_id"]))
        try:
            if handler is None:
                raise RuntimeError(f"no handler for job kind {job['kind']!r}")
            await handler(job)
        except Exception as e:
            final = job["attempts"] >= self.max_attempts
            log.exception("job %s (%s) failed, attempt %s", job["_id"], job["kind"], job["attempts"])
            await self.db.jobs.update_one(
                {"_id": job["_id"]},
                {
                    "$set": {
                        "status": "failed" if final else "queued",
                        "last_error": f"{type(e).__name__}: {e}"[:2000],
                        "locked_at": None,
                        "run_after": now() + timedelta(seconds=2 ** job["attempts"]),
                    }
                },
            )
        else:
            await self.db.jobs.update_one({"_id": job["_id"]}, {"$set": {"status": "done", "locked_at": None}})
        finally:
            heartbeat.cancel()
        return True

    async def _heartbeat(self, job_id: ObjectId, every: float = 60.0) -> None:
        """Keep locked_at fresh so a long job (OCR of a big scan) isn't re-queued as stale."""
        while True:
            await asyncio.sleep(every)
            try:
                await self.db.jobs.update_one({"_id": job_id, "status": "running"}, {"$set": {"locked_at": now()}})
            except Exception:
                log.warning("heartbeat for job %s failed", job_id, exc_info=True)

    async def requeue_stale(self) -> None:
        await self.db.jobs.update_many(
            {"status": "running", "locked_at": {"$lt": now() - STALE_AFTER}}, {"$set": {"status": "queued"}}
        )

    async def drain(self, limit: int = 1000, tenant_id: UUID | None = None) -> int:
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
                    await self.requeue_stale()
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
