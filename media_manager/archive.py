"""One archive file per show: yt-dlp archive lines, podcast GUIDs and converted file names.

The file is `paths.ARCHIVES / <library> / <show>.txt`, UTF-8, one entry per line, append-only.
"""

from __future__ import annotations

import threading
import unicodedata
from pathlib import Path
from typing import Iterable

from . import lock, paths
from .plex.naming import sanitize
from .shows import Show

OTHER_ARCHIVE = paths.ARCHIVES / "_other.txt"
_WRITE_LOCK = threading.Lock()


def _write_lock_path() -> Path:
    """Byte-range lock file that serialises archive appends across machines."""
    return paths.ARCHIVES / ".write.lock"


def archive_path(show: Show) -> Path:
    return paths.ARCHIVES / sanitize(show.library, "Library") / f"{sanitize(show.name, 'Show')}.txt"


def fold(name: str) -> str:
    """Normalise a file name the way convert.ps1's ANSI round trip does.

    Fullwidth punctuation becomes ASCII (NFKC) and anything cp1252 cannot hold becomes "?".
    """
    return unicodedata.normalize("NFKC", name).encode("cp1252", "replace").decode("cp1252")


class Archive:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lines: set[str] | None = None
        self._folded: set[str] | None = None

    def _load(self) -> None:
        if self._lines is not None:
            return
        lines: set[str] = set()
        if self.path.exists():
            text = self.path.read_text(encoding="utf-8")
            lines = {line.rstrip("\r") for line in text.split("\n") if line.rstrip("\r")}
        self._lines = lines
        self._folded = {fold(line) for line in lines}

    def __contains__(self, line: str) -> bool:
        self._load()
        return line in self._lines

    def has_name(self, filename: str) -> bool:
        self._load()
        return fold(filename) in self._folded

    def add(self, line: str) -> None:
        with _WRITE_LOCK:  # the main thread and the convert worker can both append
            _write_lock_path().parent.mkdir(parents=True, exist_ok=True)
            handle = lock.acquire_wait(_write_lock_path())
            if handle is None:
                raise OSError("archive write lock busy")
            try:
                self._lines = None  # another machine may have appended since we loaded
                self._load()
                self._add(line)
            finally:
                lock.release(handle)

    def _add(self, line: str) -> None:
        self._load()
        if line in self._lines:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        prefix = ""
        if self.path.exists() and self.path.stat().st_size > 0:
            with open(self.path, "rb") as handle:
                handle.seek(-1, 2)
                if handle.read(1) != b"\n":
                    prefix = "\n"
        with open(self.path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(prefix + line + "\n")
        self._lines.add(line)
        self._folded.add(fold(line))

    def merge(self, lines: Iterable[str]) -> int:
        """Add every line not already present; returns how many were added."""
        self._load()
        added = 0
        for line in lines:
            before = len(self._lines)
            self.add(line)
            if len(self._lines) != before:
                added += 1
        return added
