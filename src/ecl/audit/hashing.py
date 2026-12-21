"""SHA-256 hashing of files, directories and canonical JSON, used by the run manifest."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

_CHUNK = 1 << 20


def sha256_file(path: Path) -> str:
    """Hex SHA-256 of a file's bytes."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON encoding: sorted keys, no whitespace variance, str() for others."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def sha256_json(obj: Any) -> str:
    return sha256_bytes(canonical_json(obj))


def hash_tree(root: Path, exclude_dirs: tuple[str, ...] = ()) -> dict[str, str]:
    """Map of POSIX relative path -> SHA-256 for every file under ``root``, sorted by path.

    Entries whose first path component is in ``exclude_dirs`` are skipped.
    """
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            if rel.split("/")[0] not in exclude_dirs:
                out[rel] = sha256_file(p)
    return out
