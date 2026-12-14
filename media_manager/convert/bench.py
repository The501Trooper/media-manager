"""Encoder benchmark: cut a clip from the middle of a file, encode it with each encoder, score with VMAF.

Everything happens in a temporary folder that is removed afterwards; the source is only read.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .encoders import ffmpeg_command


@dataclass
class BenchResult:
    encoder: str
    seconds: float  # wall-clock encode time
    speed: float  # clip seconds / encode seconds ("x realtime")
    size_pct: float  # encoded size as a percentage of the reference clip
    vmaf: float | None
    error: str | None


def parse_vmaf(stderr: str) -> float | None:
    match = re.search(r"VMAF score: ([\d.]+)", stderr or "")
    return float(match.group(1)) if match else None


def _tail(text: str, limit: int = 200) -> str:
    return (text or "").strip()[-limit:]


def _duration(src: Path, run) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
              capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {_tail(out.stderr)}")
    return float(out.stdout.strip())


def bench(src: Path, encoders: dict[str, dict], seconds: int, run=subprocess.run) -> list[BenchResult]:
    results = []
    with tempfile.TemporaryDirectory(prefix="media-manager-bench-") as tmp:
        folder = Path(tmp)
        reference = folder / "reference.mp4"
        start = max(0.0, _duration(src, run) / 2 - seconds / 2)
        cut = run(["ffmpeg", "-y", "-v", "error", "-ss", str(start), "-i", str(src), "-t", str(seconds),
                   "-c", "copy", "-an", "-sn", str(reference)], capture_output=True, text=True)
        if cut.returncode != 0:
            raise RuntimeError(f"could not cut the reference clip: {_tail(cut.stderr)}")
        reference_size = reference.stat().st_size
        clip_seconds = _duration(reference, run)  # the real length: keyframe snapping, short sources
        if reference_size == 0 or clip_seconds <= 0:
            raise RuntimeError("the reference clip is empty (zero duration); try a longer file or --seconds")
        for name, encoder in encoders.items():
            dest = folder / f"{name}.mp4"
            cmd = ffmpeg_command(reference, dest, encoder)
            cmd[cmd.index("-i") + 2:cmd.index("-i") + 2] = ["-an"]  # no audio, right after the input
            cmd[cmd.index("-v") + 1] = "error"
            began = time.perf_counter()
            try:
                encoded = run(cmd, capture_output=True, text=True)
            except OSError as e:
                results.append(BenchResult(name, 0.0, 0.0, 0.0, None, str(e)))
                continue
            elapsed = time.perf_counter() - began
            if encoded.returncode != 0:
                results.append(BenchResult(name, elapsed, 0.0, 0.0, None, _tail(encoded.stderr) or "ffmpeg failed"))
                continue
            scored = run(["ffmpeg", "-v", "info", "-i", str(dest), "-i", str(reference),
                          "-lavfi", "[0:v][1:v]libvmaf=n_threads=8", "-f", "null", "-"],
                         capture_output=True, text=True)
            results.append(BenchResult(name, elapsed, clip_seconds / elapsed if elapsed else 0.0,
                                       dest.stat().st_size / reference_size * 100, parse_vmaf(scored.stderr),
                                       None if scored.returncode == 0 else _tail(scored.stderr)))
    return results


def format_table(results: list[BenchResult]) -> str:
    rows = [("encoder", "speed (x realtime)", "size % of source", "VMAF", "error")]
    for r in results:
        if r.error and r.vmaf is None:
            rows.append((r.encoder, "-", "-", "-", r.error.replace("\n", " ")))
        else:
            rows.append((r.encoder, f"{r.speed:.1f}x", f"{r.size_pct:.0f}%",
                         "-" if r.vmaf is None else f"{r.vmaf:.2f}", r.error or ""))
    widths = [max(len(row[i]) for row in rows) for i in range(5)]
    lines = [" | ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip() for row in rows]
    lines.insert(1, "-+-".join("-" * w for w in widths))
    return "\n".join(lines)
