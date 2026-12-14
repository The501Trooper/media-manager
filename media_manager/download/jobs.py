"""Download videos, music and shows with yt-dlp.

The downloads are listed in config/jobs.yaml (or the file passed with `media-manager jobs FILE`).
See config/jobs.example.yaml for every available setting.

Each item's settings are resolved in this order, later ones winning:
    "defaults"  ->  the item's "preset" (from "presets")  ->  the item itself

Keys starting with "_" are treated as notes and ignored. yt-dlp runs from the project root,
so relative paths in jobs.yaml (cookies, batch files) are relative to it; "archive" names a
file inside data/archives/.
"""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import yaml  # pip install pyyaml

from .. import paths

ROOT = paths.ROOT
CONFIG = paths.JOBS
ARCHIVE_DIR = paths.ARCHIVES.relative_to(paths.ROOT).as_posix()

_yt_dlp_exe = shutil.which("yt-dlp")
YT_DLP = [_yt_dlp_exe] if _yt_dlp_exe else [sys.executable, "-m", "yt_dlp"]

# yt-dlp exits with 101 when --break-on-existing stops at an already-archived video.
OK_EXIT_CODES = {0, 101}

# Every setting an item can have, with the value used when nothing sets it.
SETTINGS = {
    "enabled": True,
    "url": None,
    "batch_file": None,  # read URLs from this file (-a) instead of url
    "folder": None,
    "filename": "%(title)s.%(ext)s",
    "resolution": None,  # max height, e.g. 720; null = best available
    "format": None,  # raw -f value; replaces the audio_only format
    "audio_only": False,
    "audio_format": None,  # e.g. "mp3"; null keeps the original audio format
    "subs": False,
    "sub_langs": "en",
    "embed_thumbnail": True,
    "embed_metadata": True,
    "cookies": None,
    "referer": None,
    "archive": None,  # file name inside archives/
    # Only for newest-first sources (channel /videos tabs): stops at the first archived video.
    "break_on_existing": False,
    "extra_args": [],  # any other yt-dlp arguments, passed through as-is
}
ITEM_ONLY = {"name", "preset"}


def _settings(block: dict, where: str) -> dict:
    """Drop "_" notes and reject unknown keys so typos don't silently do nothing."""
    block = {k: v for k, v in block.items() if not k.startswith("_")}
    unknown = set(block) - set(SETTINGS) - ITEM_ONLY
    if unknown:
        raise ValueError(f"{where}: unknown setting(s) {', '.join(sorted(unknown))}")
    return block


def load_jobs(path: Path) -> list[dict]:
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    defaults = {**SETTINGS, **_settings(config.get("defaults") or {}, "defaults")}
    presets = {name: _settings(p, f"preset {name!r}") for name, p in (config.get("presets") or {}).items()}

    jobs = []
    for i, raw in enumerate(config.get("items") or []):
        item = _settings(raw, f"item {i}")
        name = item.get("name") or f"item {i}"
        preset = item.get("preset")
        if preset is not None and preset not in presets:
            raise ValueError(f"{name}: unknown preset {preset!r}")
        job = {**defaults, **presets.get(preset, {}), **item, "name": name}
        if not job["url"] and not job["batch_file"]:
            raise ValueError(f"{name}: needs a url or batch_file")
        jobs.append(job)
    return jobs


def update() -> list[str]:
    """Upgrade the tools; returns one entry per failed command (empty when all succeeded)."""
    failed = []
    for cmd in (
        [sys.executable, "-m", "pip", "install", "--upgrade", "pip"],
        [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"],
        [*YT_DLP, "-U"],
        [sys.executable, "-m", "pip", "install", "-U", "yt-dlp-ejs"],
        [sys.executable, "-m", "pip", "install", "-U", "pyyaml"],
    ):
        text = " ".join(str(part) for part in cmd[1:] if part != "-m") if cmd[0] == sys.executable else " ".join(cmd)
        try:
            result = subprocess.run(cmd, cwd=ROOT)
        except OSError as e:
            failed.append(f"{text}: {type(e).__name__}")
            continue
        if result.returncode != 0:
            failed.append(f"{text}: exit {result.returncode}")
    return failed


def has_urls(batch_file: Path) -> bool:
    """Same rules as yt-dlp batch files: blank lines and lines starting with # ; ] are ignored."""
    if not batch_file.is_file():
        return False
    lines = batch_file.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    return any(line.strip() and not line.lstrip().startswith(("#", ";", "]")) for line in lines)


def build_command(job: dict) -> list[str]:
    cmd = [*YT_DLP]
    if job["embed_thumbnail"]:
        cmd.append("--embed-thumbnail")
    if job["embed_metadata"]:
        cmd.append("--embed-metadata")
    if job["subs"]:
        cmd += ["--write-subs", "--sub-langs", job["sub_langs"]]
    if job["referer"]:
        cmd += ["--referer", job["referer"]]
    if job["cookies"]:
        cmd += ["--cookies", job["cookies"]]

    if job["format"]:
        cmd += ["-f", job["format"]]
    elif job["audio_only"]:
        cmd += ["-f", "ba"]
    if job["audio_only"]:
        cmd.append("--extract-audio")
        if job["audio_format"]:
            cmd += ["--audio-format", job["audio_format"]]
    elif job["resolution"]:
        cmd += ["-S", f"res:{job['resolution']}"]

    if job["break_on_existing"]:
        cmd.append("--break-on-existing")
    cmd += job["extra_args"]
    if job["archive"]:
        cmd += ["--download-archive", f"{ARCHIVE_DIR}/{job['archive']}"]

    output = f"{job['folder'].rstrip('/')}/{job['filename']}" if job["folder"] else job["filename"]
    cmd += ["-o", output]
    if job["batch_file"]:
        cmd += ["-a", job["batch_file"]]
    else:
        cmd.append(job["url"])
    return cmd


class UnknownJob(ValueError):
    """--only named a job that isn't in the file: a typo at the console, not a failed run."""


def select_jobs(jobs: list[dict], only: list[str] | None) -> list[dict]:
    """Enabled jobs, or with `only`, exactly the named ones (case-insensitive, even if disabled)."""
    if not only:
        return [job for job in jobs if job["enabled"]]
    wanted = {name.casefold() for name in only}
    unknown = wanted - {job["name"].casefold() for job in jobs}
    if unknown:
        raise UnknownJob(f"no job named: {', '.join(sorted(unknown))}")
    return [job for job in jobs if job["name"].casefold() in wanted]


def run_jobs(jobs: list[dict]) -> list[str]:
    """Run each job's yt-dlp command; returns a description of each job that failed."""
    failed = []
    for job in jobs:
        if job["batch_file"] and not has_urls(ROOT / job["batch_file"]):
            print(f"\n== {job['name']}: skipped, {job['batch_file']} is empty or missing", flush=True)
            continue

        print(f"\n== {job['name']}", flush=True)
        cmd = build_command(job)
        print(shlex.join(cmd), flush=True)
        result = subprocess.run(cmd, cwd=ROOT)
        if result.returncode not in OK_EXIT_CODES:
            failed.append(f"{job['name']} (exit code {result.returncode})")

    if failed:
        print("\nFailed:\n  " + "\n  ".join(failed))
    else:
        print("\nAll jobs finished.")
    return failed


def add_arguments(parser) -> None:
    parser.add_argument("file", nargs="?", default=str(CONFIG), help="jobs file (default: config/jobs.yaml)")
    parser.add_argument("--no-update", action="store_true", help="skip upgrading yt-dlp and friends first")
    parser.add_argument("--only", nargs="+", metavar="NAME", help="run only these items (by name), even if disabled")
    parser.add_argument("--print", dest="print_only", action="store_true",
                        help="print each selected job's yt-dlp command without running it")


def run(args) -> list[str]:
    """Load, (optionally) update, run. Returns the failed jobs; raises ValueError for a bad jobs file."""
    jobs = select_jobs(load_jobs(paths.resolve(args.file)), args.only)  # fail before the slow update
    if args.print_only:
        for job in jobs:
            print(f"== {job['name']}\n{shlex.join(build_command(job))}")
        return []
    if not args.no_update:
        update()
    return run_jobs(jobs)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return 1 if run(parser.parse_args(argv)) else 0
