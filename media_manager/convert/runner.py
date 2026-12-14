"""Convert everything in the to-do folders: HEVC encodes, subtitle moves, archived leftovers deleted.

Replaces P:/Code/ffmpeg/convert.ps1. Files are handled strictly one at a time, in name order per
folder: each is planned (routing.plan_file) right before it is acted on, so E__ numbers and date
codes see every file that already landed. Nothing is ever overwritten: an existing destination
fails the file and leaves the source where it is. Encodes are written to ".converting-<name>"
and renamed only when ffmpeg succeeded; a file is archived only once it is in place.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ..archive import OTHER_ARCHIVE, Archive
from ..shows import MediaConfig, Show
from . import claims
from . import encoders as enc
from . import routing

TEMP_PREFIX = ".converting-"
RECORD_TRIES = 4
RECORD_DELAY = 0.25


@dataclass
class Summary:
    converted: list[str] = field(default_factory=list)
    moved: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)  # "<name> (<reason>)"
    skipped: int = 0  # includes the unplanned files
    deleted: list[str] = field(default_factory=list)
    unplanned: list[str] = field(default_factory=list)  # "<name> (<error>)": plan_file raised

    def text(self) -> str:
        text = (f"Converted {len(self.converted)}, moved {len(self.moved)}, deleted {len(self.deleted)}, "
                f"failed {len(self.failed)}, skipped {self.skipped}.")
        if self.unplanned:
            text += f" Could not plan {len(self.unplanned)}."
        return text


class Failed(Exception):
    pass


_Failed = Failed  # old name


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


def _keeps_source(src: Path, convert: dict) -> bool:
    return any(routing._same_dir(src.parent, d) for d in convert.get("keep_source_dirs") or ())


def _show_key(show: Show) -> tuple:
    return show.media_type, show.library, show.name


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _remove_source(src: Path) -> None:
    """The source is archived by now, so a failed delete is retried (as "archived") next run."""
    try:
        src.unlink()
    except OSError as e:
        print(f"--- WARNING: could not delete {src}: {e}")


def _place(src: Path, dest: Path, keep_source: bool) -> None:
    """Put `src` at `dest` without overwriting; the source is gone afterwards unless keep_source.

    A rename when possible; otherwise (another drive, or keeping the source) a copy to a temp
    name in the destination folder, renamed once complete, so no half-copied file is left.
    """
    if os.path.lexists(dest):
        raise Failed("destination exists")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not keep_source:
        try:
            os.rename(src, dest)
            return
        except FileExistsError:
            raise Failed("destination exists")
        except OSError:
            pass  # another drive: copy, then delete
    temp = dest.with_name(TEMP_PREFIX + dest.name)
    try:
        shutil.copy2(src, temp)
        os.rename(temp, dest)
    except FileExistsError:
        _remove(temp)
        raise Failed("destination exists")
    except BaseException:
        _remove(temp)
        raise
    if not keep_source:
        _remove_source(src)


def _record(archive: Path, name: str) -> None:
    """Archive `name` once its file is in place. yt-dlp can briefly lock the archive on Windows, so
    retry; if it stays unwritable the file still counts as done (it is warned about, not failed)."""
    for attempt in range(RECORD_TRIES):
        try:
            Archive(archive).add(name)
            return
        except OSError as e:
            error = e
            if attempt + 1 < RECORD_TRIES:
                time.sleep(RECORD_DELAY)
    print(f"--- WARNING: could not record {name} in {archive}: {error}")


def source_kbps(src: Path, run=subprocess.run) -> int | None:
    """The overall bitrate of `src` in kbit/s from ffprobe, or None when it cannot be told."""
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=bit_rate", "-of", "default=nw=1:nk=1", str(src)]
    try:
        result = run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            return None
        bits = int(str(result.stdout).strip())
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return None
    return bits // 1000 if bits > 0 else None


def _already_small(src: Path, config: MediaConfig, run) -> int | None:
    """The source's kbps when it is below convert.skip_below_kbps (so it is not worth encoding)."""
    limit = int(config.convert.get("skip_below_kbps") or 0)
    if limit <= 0:
        return None
    kbps = source_kbps(src, run)
    return kbps if kbps is not None and kbps < limit else None


def _encode(action: routing.Action, config: MediaConfig, run, probe) -> tuple[str, Path]:
    src, dest = action.src, action.dest
    if os.path.lexists(dest):
        raise Failed("destination exists")
    keep = _keeps_source(src, config.convert)
    small = _already_small(src, config, run)
    if small is not None:
        kept = dest.with_suffix(src.suffix)
        print(f"--- Already small ({small} kbps); filing the original")
        _place(src, kept, keep)
        _record(action.archive, src.name)
        return "moved", kept
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(TEMP_PREFIX + dest.name)
    names = action.show.encoders if action.show else config.priority
    try:
        for name in enc.pick_encoders(names, config.encoders, probe=probe):
            print(f"Converting [{name}]: {src.name} -> {dest}")
            try:
                result = run(enc.ffmpeg_command(src, temp, config.encoders[name]))
                code = result.returncode
            except OSError as e:
                code = e
            if code == 0 and temp.exists() and temp.stat().st_size > 0:
                break
            _remove(temp)
            print(f"--- {name} failed on {src.name} (exit {code})")
        else:
            raise Failed("every encoder failed")

        if temp.stat().st_size > float(config.convert["max_size_ratio"]) * src.stat().st_size:
            _remove(temp)
            kept = dest.with_suffix(src.suffix)
            fresh = routing.final_dest(action).with_suffix(src.suffix)  # a number may have landed meanwhile
            if fresh != kept:
                print(f"--- Renumbered: {kept.name} -> {fresh.name}")
                kept = fresh
            print(f"--- Encode not smaller; keeping the original as {kept.name}")
            _place(src, kept, keep)
            _record(action.archive, src.name)
            return "moved", kept
        final = routing.final_dest(action)  # another PC may have filed a number while we encoded
        if final != dest:
            print(f"--- Renumbered: {dest.name} -> {final.name}")
            dest = final
        try:
            os.rename(temp, dest)  # never replaces an existing file on Windows
        except FileExistsError:
            raise Failed("destination exists")
    finally:
        _remove(temp)
    _record(action.archive, src.name)
    if not keep:
        _remove_source(src)
    return "converted", dest


def execute(action: routing.Action, config: MediaConfig, run, probe) -> tuple[str, Path | None]:
    if action.kind == "encode":
        return _encode(action, config, run, probe)
    if action.kind == "move":
        keep = _keeps_source(action.src, config.convert)
        _place(action.src, action.dest, keep)
        if action.archive:
            _record(action.archive, action.src.name)
        elif keep:  # a kept source must be recorded somewhere, or every run would place it again
            _record(OTHER_ARCHIVE, action.src.name)
        return "moved", action.dest
    if action.kind == "delete":
        action.src.unlink()
        return "deleted", None
    return "skipped", None


_execute = execute  # old name


def _todo_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        print(f"--- WARNING: to-do folder not found: {folder}")
        return []
    try:
        return [folder / name for name in routing._visible_files(folder)]
    except OSError as e:
        print(f"--- WARNING: cannot list {folder}: {e}")
        return []


def _describe(action: routing.Action, config: MediaConfig, run=subprocess.run) -> str:
    if action.kind == "encode":
        small = _already_small(action.src, config, run)
        if small is not None:
            return f"move  {action.src} -> {action.dest.with_suffix(action.src.suffix)}  (already small ({small} kbps))"
        first = (list(action.show.encoders if action.show else config.priority) or [enc.LAST_RESORT])[0]
        return f"encode  {action.src} -> {action.dest}  [{first}]"
    if action.kind == "move":
        return f"move  {action.src} -> {action.dest}"
    return f"{action.kind}  {action.src}  ({action.reason})"


def convert_all(config: MediaConfig, shows: list[Show], print_only: bool = False,
                dirs: list[Path] | None = None, run=subprocess.run, today: date | None = None,
                deadline: float | None = None, clock=time.monotonic) -> Summary:
    """Work through the to-do folders (or `dirs`) until a pass does nothing, at most convert.passes.

    `shows` narrows the run: when it is not every show in the config, only files of those shows
    are touched (unmatched files too are left alone). Files always match against every show.
    `deadline` (a `clock()` time) stops the run from starting new files once it has passed; the
    file in progress finishes. Not used by print runs.
    """
    today = today or date.today()
    convert = config.convert
    folders = [Path(d) for d in (dirs if dirs is not None else convert["todo_dirs"])]
    wanted = {_show_key(s) for s in shows}
    narrowed = wanted != {_show_key(s) for s in config.shows}
    probe = lambda name, encoder: enc.probe(name, encoder, run=run)
    cache: dict = {}  # library-root listings only; season folders are listed fresh per file
    summary = Summary()
    status: dict[str, str] = {}  # file -> last outcome, so a file is counted once
    passes = 1 if print_only else max(1, int(convert["passes"]))
    counts: dict[str, int] = {}

    out_of_time = False
    for _ in range(passes):
        progress = False
        for index, folder in enumerate(folders):
            files = _todo_files(folder)
            for position, src in enumerate(files):
                key = _norm(src)
                if deadline is not None and not print_only and clock() >= deadline:
                    rest = files[position:] + [f for later in folders[index + 1:] for f in _todo_files(later)]
                    left = [f for f in rest if _norm(f) not in status]
                    print(f"--- Convert: time budget reached; {len(left)} file(s) left for the next run")
                    out_of_time = True
                    break
                if status.get(key) in ("failed", "warned"):
                    continue  # tried once this run; the next run tries again
                handle = None
                if not print_only:
                    try:
                        handle = claims.take(src)
                    except OSError as e:
                        print(f"--- Skipped (claim error): {src.name}: {e}")
                        status[key] = "skipped"
                        continue
                    if handle is None:
                        print(f"--- Skipped (claimed by another converter): {src.name}")
                        status[key] = "skipped"
                        continue
                try:
                    if handle is not None:
                        if not src.exists():
                            status[key] = "skipped"
                            continue
                        # Locking opens the file exclusively, so only do it once the claim is ours:
                        # it could make the other converter's ffprobe/ffmpeg open fail.
                        if enc.is_locked(src):
                            print(f"--- Skipped (in use): {src}")
                            status[key] = "skipped"
                            continue
                    try:
                        action = routing.plan_file(src, config.shows, convert, today, cache)
                    except Exception as e:
                        print(f"--- WARNING: {src}: {e}")
                        status[key] = "warned"
                        summary.unplanned.append(f"{src.name} ({e})")
                        continue
                    if narrowed and (action.show is None or _show_key(action.show) not in wanted):
                        status[key] = "skipped"
                        continue
                    if print_only:
                        line = _describe(action, config, run)
                        print(line)
                        kind = "move" if line.startswith("move  ") else action.kind
                        counts[kind] = counts.get(kind, 0) + 1
                        status[key] = "skipped" if action.kind == "skip" else "previewed"
                        continue
                    try:
                        outcome, _landed = execute(action, config, run, probe)
                    except (Failed, OSError) as e:
                        print(f"--- FAILED: {src.name}: {e}")
                        summary.failed.append(f"{src.name} ({e})")
                        status[key] = "failed"
                        continue
                    status[key] = outcome
                    if outcome == "skipped":
                        continue
                    getattr(summary, outcome).append(src.name)
                    progress = True
                finally:
                    if handle is not None:
                        claims.give_back(handle)
            if out_of_time:
                break
        if out_of_time or not progress:
            break

    # HandbrakeSort only reads the Done folder, so one call after the passes is enough; it runs
    # whenever Done holds anything, including files an earlier run left there.
    if not print_only:
        organize_done(config, run)

    summary.skipped = sum(1 for s in status.values() if s in ("skipped", "warned"))
    if print_only:
        print(f"Would encode {counts.get('encode', 0)}, move {counts.get('move', 0)}, "
              f"delete {counts.get('delete', 0)}; skip {summary.skipped} (including warnings and unselected files)")
    return summary


def _has_visible_files(folder: Path) -> bool:
    try:
        return bool(routing._visible_files(folder))
    except OSError as e:
        print(f"--- WARNING: cannot list {folder}: {e}")
        return False


def organize_done(config: MediaConfig, run=subprocess.run) -> None:
    """Run the organize script when the Done folder holds anything."""
    if _has_visible_files(Path(config.convert["done_dir"])):
        _organize(config.convert.get("organize_script"), run)


def _organize(script, run) -> None:
    """HandbrakeSort.ps1 sorts what landed in the Done folder into the TV library."""
    if not script or not Path(script).exists():
        return
    try:
        run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)])
    except OSError as e:
        print(f"--- WARNING: organize script failed: {e}")
