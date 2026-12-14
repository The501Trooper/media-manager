"""`convert --helper`: work on MEDIA-PC's queue from a second PC, newest files first.

The helper takes only files whose episode number is already final (see `eligible`), claims each
file before touching it (claims.take) and leaves everything else for MEDIA-PC. It takes no
convert.lock, sends no alerts and never runs the organizer. A file that fails, is ineligible or
vanished is tried once per run, so the loop ends when a listing leaves nothing to do.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import time
import traceback
from datetime import date
from pathlib import Path

from ..shows import MediaConfig
from . import claims
from . import encoders as enc
from . import routing, runner

_FRAGMENT_STEM = re.compile(r"\.(f(?:\d|hls|dash|http|m3u8)[\w-]*|temp)$")  # yt-dlp format pieces: x.f137.mp4, x.fhls-1234-720p.mp4, x.temp.mp4


STAGING_MIN_AGE = 600  # seconds: yt-dlp post-processors briefly leave a finished-looking file unlocked


def staging_files(staging) -> list[Path]:
    """Finished videos and subtitles directly in the staging folder.

    Not _youtube/, dot-files, partial downloads (.part, .ytdl, .part-FragN), yt-dlp's per-format
    pieces and temp merge files, thumbnails or anything else that is not a video or subtitle.
    """
    wanted = routing.VIDEO_EXTS + routing.SUB_EXTS
    try:
        return sorted(p for p in Path(staging).iterdir()
                      if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in wanted
                      and not _FRAGMENT_STEM.search(p.stem))
    except OSError:
        return []


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _under(path: Path, folder) -> bool:
    root = _norm(folder).rstrip("\\/") + os.sep
    return _norm(path).startswith(root)


def eligible(action: routing.Action, config: MediaConfig) -> bool:
    """True when the helper may encode this planned file (its number is final and it lands in a library)."""
    if action.kind != "encode" or action.show is None or action.dest is None:
        return False
    if action.src.suffix.lower() not in routing.VIDEO_EXTS:
        return False
    if not routing.has_final_number(action.src.name, action.show):
        return False
    if not _under(action.dest, action.show.library_path):
        return False
    for key in ("review_dir", "done_dir"):
        folder = config.convert.get(key)
        if folder and _under(action.dest, folder):
            return False
    return not runner._keeps_source(action.src, config.convert)


def _settled(path: Path, now: float) -> bool:
    try:
        return now - path.stat().st_mtime >= STAGING_MIN_AGE
    except OSError:
        return False


def _candidates(config: MediaConfig, now: float | None = None) -> list[tuple[Path, bool]]:
    """(file, from staging) newest first: to-do folders in reverse name order, then staging.

    A staging file younger than STAGING_MIN_AGE may still be in yt-dlp's post-processing: left alone.
    """
    now = time.time() if now is None else now
    found = []
    for folder in config.convert["todo_dirs"]:
        files = [f for f in runner._todo_files(Path(folder)) if f.suffix.lower() in routing.VIDEO_EXTS]
        found += [(f, False) for f in sorted(files, key=lambda f: f.name, reverse=True)]
    staging = config.download.get("staging_dir")
    if staging:
        files = [f for f in staging_files(Path(staging)) if f.suffix.lower() in routing.VIDEO_EXTS and _settled(f, now)]
        found += [(f, True) for f in sorted(files, key=lambda f: f.name, reverse=True)]
    return found


def _plan(src: Path, staged: bool, config: MediaConfig, today: date, cache: dict) -> routing.Action:
    if staged:
        action = routing.library_target(src, config.shows, cache)
        if action is not None and action.kind != "skip":
            return action
    return routing.plan_file(src, config.shows, config.convert, today, cache)


def missing_folders(config: MediaConfig) -> list[str]:
    """Folders the helper needs that this PC cannot see: to-do folders (not keep-source ones), staging, library roots."""
    keep = config.convert.get("keep_source_dirs") or ()
    needed = [d for d in config.convert["todo_dirs"] if not any(routing._same_dir(d, k) for k in keep)]
    staging = config.download.get("staging_dir")
    if staging:
        needed.append(staging)
    needed += [s.library_path for s in config.shows if s.enabled and s.media_type == "video"]
    missing: list[str] = []
    for folder in needed:
        if not os.path.isdir(folder) and str(folder) not in missing:
            missing.append(str(folder))
    return missing


def pick_encoder(config: MediaConfig, probe=enc.probe) -> str | None:
    """The first encoder in this host's priority list that passes a test encode (x265 included), else None."""
    for name in dict.fromkeys(config.priority):
        encoder = config.encoders.get(name)
        if encoder is not None and probe(name, encoder):
            return name
    return None


def run_helper(config: MediaConfig, run=subprocess.run, today: date | None = None) -> runner.Summary:
    today = today or date.today()
    summary = runner.Summary()
    tried: set[str] = set()
    probe = lambda name, encoder: enc.probe(name, encoder, run=run)
    worked = True
    while worked:  # one listing per round; a round that did nothing ends the run
        worked = False
        cache: dict = {}
        for src, staged in _candidates(config):
            if _norm(src) in tried:
                continue
            try:
                handle = claims.take(src)
            except OSError as e:
                print(f"--- Skipped (claim error): {src.name}: {e}")
                continue  # not tried: a later listing may find the claim usable
            if handle is None:
                continue  # the other machine has it
            try:
                if not src.exists():
                    tried.add(_norm(src))
                    continue
                if enc.is_locked(src):  # after the claim: the lock check must not disturb the other machine
                    tried.add(_norm(src))
                    continue
                tried.add(_norm(src))
                try:
                    action = _plan(src, staged, config, today, cache)
                except Exception as e:
                    traceback.print_exc()
                    print(f"--- WARNING: {src}: {e}")
                    summary.unplanned.append(f"{src.name} ({e})")
                    continue
                if not eligible(action, config) or runner._already_small(src, config, run) is not None:
                    continue
                try:
                    outcome, _landed = runner.execute(action, config, run, probe)
                except (runner.Failed, OSError) as e:
                    print(f"--- FAILED: {src.name}: {e}")
                    summary.failed.append(f"{src.name} ({e})")
                else:
                    if outcome == "skipped":
                        summary.skipped += 1
                    else:
                        getattr(summary, outcome).append(src.name)
                worked = True
            finally:
                claims.give_back(handle)
            if worked:
                break  # new files may have arrived: list again
    print(f"--- Helper: {summary.text()}")
    return summary
