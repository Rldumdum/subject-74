"""Postgres access: connection pool, tenant-scoped transactions, migrations, embedded server."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import asyncpg
from pgvector.asyncpg import register_vector

from jarvis.config import Settings

log = logging.getLogger(__name__)

_embedded_servers: list = []  # keep pgserver handles alive for the process lifetime


def resolve_database_urls(settings: Settings) -> tuple[str, str]:
    """Return (admin_url, app_url). Starts an embedded Postgres if no URL is configured."""
    if settings.database_url:
        return settings.database_url, settings.app_database_url or settings.database_url

    import pgserver  # embedded Postgres + pgvector, installed with the project

    pgdir = Path(settings.data_dir, "pg").resolve()
    pgdir.mkdir(parents=True, exist_ok=True)
    # pgserver waits only 10s for pg_ctl. After an unclean shutdown (killed process), crash
    # recovery can take much longer on Windows; Postgres keeps starting in the background and
    # pgserver raises (TimeoutExpired, or AssertionError while the pid file is half-written).
    # Retrying attaches to the server once it is up.
    attempts = 10
    for attempt in range(1, attempts + 1):
        try:
            server = pgserver.get_server(pgdir, cleanup_mode="stop")
            admin = server.get_uri()  # also asserts on a half-written pid file during recovery
            break
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError, AssertionError) as e:
            if attempt == attempts:
                raise RuntimeError(
                    f"Embedded Postgres in {pgdir} did not start; see {pgdir / 'log'}. "
                    "If another Jarvis process is running, stop it first."
                ) from e
            log.warning("embedded Postgres still starting (attempt %d/%d: %s)", attempt, attempts, type(e).__name__)
            time.sleep(5)
    _embedded_servers.append(server)
    return admin, settings.app_database_url or _with_user(admin, settings.app_db_role)


def _with_user(url: str, user: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit(parts._replace(netloc=f"{user}@{host}"))


async def _init_connection(conn: asyncpg.Connection) -> None:
    await register_vector(conn)
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


class Database:
    def __init__(self, url: str):
        self.url = url
        self.pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=10, init=_init_connection)
        async with self.pool.acquire() as conn:
            bypass = await conn.fetchval(
                "select rolsuper or rolbypassrls from pg_roles where rolname = current_user"
            )
        if bypass:
            log.warning("Runtime DB role bypasses row-level security; use a restricted app role in production.")

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    @asynccontextmanager
    async def tenant(self, tenant_id: UUID | str) -> AsyncIterator[asyncpg.Connection]:
        """Transaction where row-level security limits every query to one tenant."""
        assert self.pool
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute("select set_config('app.tenant_id', $1, true)", str(tenant_id))
            yield conn

    @asynccontextmanager
    async def system(self) -> AsyncIterator[asyncpg.Connection]:
        """Transaction without tenant context: only non-RLS tables (users, tenants, jobs) are visible."""
        assert self.pool
        async with self.pool.acquire() as conn, conn.transaction():
            yield conn


async def migrate(admin_url: str, settings: Settings) -> list[str]:
    """Apply pending SQL migrations as the owner role. Returns the versions applied."""
    conn = await asyncpg.connect(admin_url)
    applied: list[str] = []
    try:
        await conn.execute(
            "create table if not exists schema_migrations (version text primary key, applied_at timestamptz default now())"
        )
        done = {r["version"] for r in await conn.fetch("select version from schema_migrations")}
        files = sorted(
            (f for f in resources.files("jarvis.migrations").iterdir() if f.name.endswith(".sql")),
            key=lambda f: f.name,
        )
        for f in files:
            version = f.name.removesuffix(".sql")
            if version in done:
                continue
            sql = (
                f.read_text(encoding="utf-8")
                .replace("{{EMBED_DIM}}", str(int(settings.embed_dim)))
                .replace("{{APP_ROLE}}", _ident(settings.app_db_role))
            )
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute("insert into schema_migrations (version) values ($1)", version)
            applied.append(version)
            log.info("applied migration %s", version)
    finally:
        await conn.close()
    return applied


def _ident(name: str) -> str:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"invalid role name: {name!r}")
    return name
