"""Per-file claims: a byte-range lock file per source file, so two converters never take the same one.

The lock is held by the process that is converting the file, so it frees itself if that process dies.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .. import lock, paths
from ..archive import fold


def key(name: str) -> str:
    return hashlib.sha1(fold(name).casefold().encode("utf-8")).hexdigest()


def take(src: Path):
    """A handle holding the claim on `src`, or None when another process holds it."""
    paths.CLAIMS.mkdir(parents=True, exist_ok=True)
    return lock.acquire(paths.CLAIMS / f"{key(Path(src).name)}.lock")


def give_back(handle) -> None:
    name = getattr(handle, "name", None)
    lock.release(handle)
    if name:
        try:
            Path(name).unlink()
        except OSError:
            pass
