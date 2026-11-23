"""Tenants, users and API keys. Keys are random 256-bit tokens; only their SHA-256 is stored.

Voice sessions get a short-lived signed grant instead of the API key (`s74v_...`), so the
LiveKit agent can act for the user without ever seeing the key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from uuid import UUID

from subject74.db import Database, now
from subject74.domain import User

KEY_PREFIXES = ("s74_", "yn_", "jv_")  # yn_ and jv_: keys issued before the rename to Subject 74


def new_api_key() -> str:
    return "s74_" + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _user(doc) -> User:
    return User(id=doc["_id"], tenant_id=doc["tenant_id"], email=doc["email"], role=doc["role"])


async def create_user(
    db: Database, tenant_name: str, email: str, role: str = "admin", api_key: str | None = None
) -> tuple[User, str]:
    """Create (or reuse) a tenant and add a user to it (or rotate their key). Returns the user and API key."""
    key = api_key or new_api_key()
    tenant = await db.tenants.find_one_and_update(
        {"name": tenant_name},
        {"$setOnInsert": {"_id": uuid.uuid4(), "name": tenant_name, "created_at": now()}},
        upsert=True,
        return_document=True,
    )
    doc = await db.users.find_one_and_update(
        {"tenant_id": tenant["_id"], "email": email.strip().lower()},
        {
            "$set": {"role": role, "api_key_hash": hash_key(key)},
            "$setOnInsert": {"_id": uuid.uuid4(), "created_at": now()},
        },
        upsert=True,
        return_document=True,
    )
    return _user(doc), key


async def find_user(db: Database, tenant_name: str, email: str) -> User | None:
    tenant = await db.tenants.find_one({"name": tenant_name})
    if tenant is None:
        return None
    doc = await db.users.find_one({"tenant_id": tenant["_id"], "email": email.strip().lower()})
    return _user(doc) if doc else None


async def authenticate(db: Database, key: str, signing_key: bytes | None = None) -> User | None:
    if not key:
        return None
    if key.startswith("s74v_") and signing_key:
        claims = verify_voice_grant(signing_key, key)
        if claims is None:
            return None
        doc = await db.users.find_one({"_id": UUID(claims["u"]), "tenant_id": UUID(claims["t"])})
        return _user(doc) if doc else None
    if not key.startswith(KEY_PREFIXES):
        return None
    doc = await db.users.find_one({"api_key_hash": hash_key(key)})
    return _user(doc) if doc else None


# ---- voice grants -------------------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def issue_voice_grant(signing_key: bytes, user: User, ttl_seconds: int) -> str:
    payload = _b64(json.dumps({"u": str(user.id), "t": str(user.tenant_id), "exp": int(time.time()) + ttl_seconds}).encode())
    sig = _b64(hmac.new(signing_key, f"voice:{payload}".encode(), hashlib.sha256).digest())
    return f"s74v_{payload}.{sig}"


def verify_voice_grant(signing_key: bytes, grant: str) -> dict | None:
    try:
        payload, sig = grant.removeprefix("s74v_").split(".", 1)
        expected = _b64(hmac.new(signing_key, f"voice:{payload}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, json.JSONDecodeError):
        return None
    return claims if claims.get("exp", 0) > time.time() else None
