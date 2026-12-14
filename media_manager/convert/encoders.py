"""ffmpeg encoder definitions: the arguments placed before (input) and after (output) the source.

`pick_encoders` probes each hardware encoder once per process with a one-second test pattern and
returns the usable ones in priority order, always ending with x265 (software, never probed).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BUILTIN_ENCODERS = {
    "x265": {"input": [], "output": ["-c:v", "libx265", "-crf", "26", "-vtag", "hvc1", "-x265-params", "log-level=quiet"]},
    "nvenc": {"input": ["-hwaccel", "cuda"], "output": ["-c:v", "hevc_nvenc", "-preset", "p7", "-rc", "vbr", "-cq", "28", "-b:v", "0", "-vtag", "hvc1"]},
    "qsv": {"input": ["-hwaccel", "qsv"], "output": ["-c:v", "hevc_qsv", "-preset", "slower", "-global_quality", "25", "-vtag", "hvc1"]},
    "amf": {"input": [], "output": ["-c:v", "hevc_amf", "-quality", "quality", "-rc", "cqp", "-qp_i", "24", "-qp_p", "26", "-vtag", "hvc1"]},
}
LAST_RESORT = "x265"

_probe_cache: dict[tuple, bool] = {}


def clear_probe_cache() -> None:
    _probe_cache.clear()


def _console() -> bool:
    try:
        return bool(sys.stdout and sys.stdout.isatty())
    except (AttributeError, ValueError):  # no stdout, or a closed one
        return False


def ffmpeg_command(src: Path, dest: Path, encoder: dict) -> list[str]:
    """-nostdin: a scheduled run has no console to read keys from. Progress stats only on a console,
    since scheduled runs write everything to logs/<command>-<date>-<time>.log."""
    stats = "-stats" if _console() else "-nostats"
    return ["ffmpeg", "-nostdin", "-y", "-v", "quiet", stats, *encoder["input"], "-i", str(src),
            *encoder["output"], str(dest)]


def probe(name: str, encoder: dict, run=subprocess.run) -> bool:
    """True when ffmpeg can encode a short test pattern with this encoder (exit 0)."""
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "1",
           *encoder["output"], "-f", "null", "-"]
    try:
        return run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except OSError:  # ffmpeg missing
        return False


def pick_encoders(names, encoders: dict, probe=probe) -> list[str]:
    """The usable encoders among `names`, in order; x265 (software, never probed) appended if missing."""
    chosen = []
    for name in names:
        if name in chosen or name not in encoders:
            continue
        if name == LAST_RESORT:
            chosen.append(name)
            continue
        encoder = encoders[name]
        key = (name, tuple(encoder["input"]), tuple(encoder["output"]))
        if key not in _probe_cache:
            _probe_cache[key] = bool(probe(name, encoder))
        if _probe_cache[key]:
            chosen.append(name)
    return chosen if LAST_RESORT in chosen else chosen + [LAST_RESORT]


def is_locked(path: Path) -> bool:
    """True when the file cannot be opened for exclusive read/write (still being written, or gone).

    Matches HandbrakeSort's Test-FileLocked ([IO.File]::Open with FileShare.None).
    """
    if os.name != "nt":
        return not os.access(path, os.R_OK | os.W_OK)
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    generic_read_write, open_existing, no_sharing = 0x80000000 | 0x40000000, 3, 0
    handle = kernel32.CreateFileW(str(path), generic_read_write, no_sharing, None, open_existing, 0x80, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return True
    kernel32.CloseHandle(handle)
    return False
