"""Original-file storage. Local disk now; an S3/EU bucket adapter can implement the same methods."""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from uuid import UUID

_KEY = re.compile(r"^[0-9a-f-]{36}/[0-9a-f]{64}\.[a-z0-9]{1,10}$")


class LocalBlobStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def key_for(self, tenant_id: UUID, sha256: str, ext: str) -> str:
        return f"{tenant_id}/{sha256}.{ext.lstrip('.').lower()}"

    def _path(self, key: str) -> Path:
        if not _KEY.match(key):
            raise ValueError(f"invalid blob key: {key!r}")
        return self.root / key

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def temp_path(self) -> Path:
        """A scratch file on the same disk as the store, so put_file() is a cheap rename."""
        tmp_dir = self.root / ".incoming"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        return tmp_dir / uuid.uuid4().hex

    def put_file(self, key: str, src: Path) -> None:
        """Move an already-written file (e.g. a streamed upload) into place without reading it."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, path)

    def path(self, key: str) -> Path:
        return self._path(key)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)
