"""Tenants, users and API keys. Keys are random 256-bit tokens; only their SHA-256 is stored."""

from __future__ import annotations

import hashlib
import secrets

import asyncpg

from jarvis.db import Database
from jarvis.domain import User


def new_api_key() -> str:
    return "jv_" + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def create_user(admin_url: str, tenant_name: str, email: str, role: str = "admin") -> tuple[User, str]:
    """Create (or reuse) a tenant and add a user to it. Runs as the owner role. Returns the user and API key."""
    key = new_api_key()
    conn = await asyncpg.connect(admin_url)
    try:
        async with conn.transaction():
            tenant_id = await conn.fetchval(
                "insert into tenants (name) values ($1) on conflict (name) do update set name = excluded.name"
                " returning id",
                tenant_name,
            )
            row = await conn.fetchrow(
                "insert into users (tenant_id, email, role, api_key_hash) values ($1, $2, $3, $4)"
                " on conflict (tenant_id, email) do update set api_key_hash = excluded.api_key_hash, role = excluded.role"
                " returning id, tenant_id, email, role",
                tenant_id,
                email.strip().lower(),
                role,
                hash_key(key),
            )
    finally:
        await conn.close()
    return User(**dict(row)), key


async def authenticate(db: Database, key: str) -> User | None:
    if not key or not key.startswith("jv_"):
        return None
    async with db.system() as conn:
        row = await conn.fetchrow(
            "select id, tenant_id, email, role from users where api_key_hash = $1", hash_key(key)
        )
    return User(**dict(row)) if row else None
