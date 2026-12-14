"""Where each file in a to-do folder goes: the converter's decisions, with no side effects.

Ported from P:/Code/ffmpeg/convert.ps1 (archive check, season, name cleanup, E__ numbering,
dated YouTube codes, the "Others" path) and HandbrakeSort.ps1 (the `<show> {tvdb-` folder match
and the To-Do review folder). `plan_file` only reads: it lists folders and archives, never
creates or moves anything; locked-file checks belong to the caller.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

from ..archive import OTHER_ARCHIVE, Archive, archive_path, fold
from ..shows import Show

VIDEO_EXTS = (".mp4", ".mkv", ".avi", ".mov", ".m4v", ".ts", ".webm", ".flv")
SUB_EXTS = (".srt", ".vtt")
KEEP_CONTAINER = (".mp4", ".mkv", ".mov", ".m4v")

# convert.ps1 used PowerShell's -match, which ignores case; the patterns below do too.
_I = re.IGNORECASE
_AUTO_YEAR = (re.compile(r" - S(\d{4})[E{]", _I), re.compile(r" - (\d{4})-\d{2}-\d{2} - "))
_FROM_NAME = re.compile(r" - S(\d{2,4})E", _I)
_COMPLETE = re.compile(r" - S\d{2,4}E(\d{2,8}|__)", _I)  # E__ is numbered before the file lands
_DATE_GROUP = re.compile(r"\{[0-9\-]*\}")
_DATED = re.compile(r"^(?P<show>.+?) - (?P<date>(?P<year>\d{4})-\d{2}-\d{2}) - (?P<rest>.+)$", _I)
_LANG_TAG = re.compile(r"\.[A-Za-z]{2,3}([-_][A-Za-z0-9]+)?$")


@dataclass(frozen=True)
class Action:
    kind: str  # "encode" | "move" | "delete" | "skip"
    src: Path
    dest: Path | None
    archive: Path | None  # where the source name is recorded once the action succeeds
    show: Show | None
    reason: str


# --- matching -----------------------------------------------------------------------------------

@lru_cache(maxsize=4096)
def _key(text: str) -> str:
    return fold(text).casefold()


def match_show(filename: str, shows: list[Show]) -> Show | None:
    """The show whose match prefix + " - " starts the name (folded, any case); longest prefix wins."""
    name = _key(filename)
    best, best_len = None, -1
    for show in shows:
        for prefix in show.match:
            key = _key(prefix) + " - "
            if len(key) > best_len and name.startswith(key):
                best, best_len = show, len(key)
    return best


def video_shows(shows: list[Show]) -> list[Show]:
    """The shows video and subtitle files may be routed to."""
    return [s for s in shows if s.media_type == "video"]


# --- folders ------------------------------------------------------------------------------------

def _library_dirs(library: Path, cache: dict | None) -> tuple[str, ...] | None:
    """Sub-folder names of a library, sorted like Sort-Object Name; None when it cannot be listed."""
    key = os.path.normcase(os.path.normpath(str(library)))
    if cache is not None and key in cache:
        return cache[key]
    try:
        with os.scandir(library) as entries:
            names = tuple(sorted((e.name for e in entries if e.is_dir()), key=str.casefold))
    except OSError:
        names = None
    if cache is not None:
        cache[key] = names
    return names


def _known_folder(show: Show, cache: dict | None) -> str | None:
    """`show.folder`, else the first library folder named "<name> {tvdb-…" (HandbrakeSort's match)."""
    if show.folder:
        return show.folder
    tag = f"{show.name} {{tvdb-".casefold()
    for name in _library_dirs(show.library_path, cache) or ():
        if name.casefold().startswith(tag):
            return name
    return None


def resolve_folder(show: Show, cache: dict | None = None) -> str:
    return _known_folder(show, cache) or show.name


# --- seasons and names --------------------------------------------------------------------------

def season_for(show: Show, filename: str, today: date) -> str | None:
    """The season folder number ("08", "2026"); None when a from_name show's name has none."""
    if isinstance(show.season, int):
        return f"{show.season:02d}"
    if show.season == "auto_year":
        for pattern in _AUTO_YEAR:
            m = pattern.search(filename)
            if m:
                return m.group(1)
        return f"{today.year:04d}"
    m = _FROM_NAME.search(_DATE_GROUP.sub("", filename))  # HandbrakeSort saw the cleaned name
    return m.group(1) if m else None


def _is_sub(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in SUB_EXTS


def _episode_stem(name: str) -> str:
    """Get-EpisodeStem: no extension, and no subtitle language tag like ".en"."""
    stem = os.path.splitext(name)[0]
    if _is_sub(name):
        stem = _LANG_TAG.sub("", stem)
    return stem


def _visible_files(folder: Path) -> list[str]:
    """File names Get-ChildItem -File would list: no folders, no hidden files, no partial encodes.

    A missing folder is empty; any other listing error raises, because guessing "empty" would
    number a new episode E01 on top of existing ones.
    """
    try:
        with os.scandir(folder) as entries:
            found = []
            for e in entries:
                if not e.is_file() or e.name.startswith(".converting-"):
                    continue
                if getattr(e.stat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
                    continue
                found.append(e.name)
            return sorted(found, key=str.casefold)
    except FileNotFoundError:
        return []


def _date_code(files: list[str], day: str, rest: str) -> str:
    """Get-DateEpisodeCode: MMDD + index for the day; reuses the code of the same title."""
    stem = _episode_stem(rest).casefold()
    existing = re.compile(rf"^.+ - S\d{{4}}E(\d{{6}}) - {re.escape(day)} - (.+)$", _I)
    used = []
    for name in files:
        m = existing.match(name)
        if m:
            if _episode_stem(m.group(2)).casefold() == stem:
                return m.group(1)
            used.append(int(m.group(1)[4:]))
    return f"{day[5:7]}{day[8:10]}{max(used, default=0) + 1:02d}"


def _is_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXTS


def _episode_number(name: str, files: list[str]) -> str:
    """E__ -> next number in the folder (video files + 1); a subtitle reuses its video's.

    Only videos count: Plex sidecars (.nfo, .jpg) sit beside every episode and would double it.
    """
    videos = [f for f in files if _is_video(f)]
    if _is_sub(name):
        before, _, after = _episode_stem(name).partition("E__")
        same = re.compile(rf"^{re.escape(before)}E(\d{{2,}}){re.escape(after)}$", _I)
        for existing in reversed(videos):
            m = same.match(_episode_stem(existing))
            if m:
                return f"E{m.group(1)}"
    return f"E{len(videos) + 1:02d}"


def clean_name(filename: str, show: Show, season_dir: Path) -> str:
    """convert.ps1's cleanup: no "Captioned" or {date} groups, E__ numbered, dated names coded."""
    name = filename.replace("Captioned", "").replace("  ", " ")
    name = _DATE_GROUP.sub("", name)
    files = None
    if "E__" in name:
        files = _visible_files(season_dir)
        name = name.replace("E__", _episode_number(name, files))
    name = name.strip()
    m = _DATED.match(name)
    if m and _key(m.group("show")) in {_key(p) for p in show.match}:
        files = _visible_files(season_dir) if files is None else files
        code = _date_code(files, m.group("date"), m.group("rest"))
        name = f"{m.group('show')} - S{m.group('year')}E{code} - {m.group('date')} - {m.group('rest')}"
    return name


def assigns_number(name: str, show: Show) -> bool:
    """True when clean_name would pick this file's episode number (E__ or a dated name)."""
    cleaned = _DATE_GROUP.sub("", name.replace("Captioned", "").replace("  ", " ")).strip()
    if "E__" in cleaned:
        return True
    m = _DATED.match(cleaned)
    return bool(m) and _key(m.group("show")) in {_key(p) for p in show.match}


def has_final_number(name: str, show: Show) -> bool:
    """The name already carries its final episode number (digits, nothing left to assign)."""
    if assigns_number(name, show):
        return False
    m = _COMPLETE.search(_DATE_GROUP.sub("", name))
    return bool(m) and m.group(1) != "__"


def final_dest(action: Action) -> Path:
    """The destination re-worked from a fresh season listing, for sources that had a number assigned.

    A same-day same-title race reuses the occupied date code, then fails safely as "destination exists".
    """
    if action.show is None or not assigns_number(action.src.name, action.show):
        return action.dest
    season = action.dest.parent
    return season / output_name(clean_name(action.src.name, action.show, season))


def output_name(name: str) -> str:
    """The encoded file's name: .mp4/.mkv/.mov/.m4v kept, anything else becomes .mkv."""
    root, ext = os.path.splitext(name)
    return name if ext.lower() in KEEP_CONTAINER else root + ".mkv"


# --- plan ---------------------------------------------------------------------------------------

def _same_dir(a, b) -> bool:
    norm = lambda p: os.path.normcase(os.path.normpath(str(p))).rstrip("\\/")
    return norm(a) == norm(b)


def _archived(src: Path, archive: Path, convert: dict, show: Show | None) -> Action | None:
    if not Archive(archive).has_name(src.name):
        return None
    if any(_same_dir(src.parent, d) for d in convert.get("keep_source_dirs") or ()):
        return Action("skip", src, None, archive, show, "archived, source kept")
    return Action("delete", src, None, archive, show, "archived")


_LIBRARY_STEM = re.compile(r"^(?P<folder>.+) - S(?P<season>\d{4})E\d{6,8} - .* \[[\w-]{11}\]$")


def _root_reachable(root: Path, cache: dict | None) -> bool:
    key = ("library_root", os.path.normcase(os.path.normpath(str(root))))
    if cache is not None and key in cache:
        return cache[key]
    ok = Path(root).is_dir()
    if cache is not None:
        cache[key] = ok
    return ok


def library_target(src: Path, shows: list[Show], cache: dict | None = None) -> Action | None:
    """The Action for a YouTube library video (or subtitle) whose `.nfo` is already in its channel folder.

    The library list download places `<library>/<channel>/Season <year>/<stem>.nfo` and leaves the
    video in a to-do folder; it must be encoded (a subtitle: moved) back beside that NFO.
    """
    src = Path(src)
    if src.suffix.lower() not in VIDEO_EXTS + SUB_EXTS:
        return None
    stem = _episode_stem(src.name)
    match = _LIBRARY_STEM.match(stem)
    if not match:
        return None
    seen = set()
    unreachable = False
    for show in shows:
        if show.downloader != "youtube_library":
            continue
        key = os.path.normcase(os.path.normpath(str(show.library_path)))
        if key in seen:
            continue
        seen.add(key)
        if not _root_reachable(show.library_path, cache):
            unreachable = True  # an offline drive must not look like "no NFO": Done is never retried
            continue
        season_dir = show.library_path / match["folder"] / f"Season {match['season']}"
        if (season_dir / (stem + ".nfo")).is_file():
            if _is_sub(src.name):
                return Action("move", src, season_dir / src.name, archive_path(show), show,
                              "youtube library (nfo in place)")
            return Action("encode", src, season_dir / output_name(src.name), archive_path(show), show,
                          "youtube library (nfo in place)")
    if unreachable:
        return Action("skip", src, None, None, None, "library unavailable")
    return None


def plan_file(path: Path, shows: list[Show], convert: dict, today: date, cache: dict | None = None) -> Action:
    """Decide what happens to one to-do file. `cache` holds library listings for one run."""
    src = Path(path)
    ext = src.suffix.lower()
    if ext not in VIDEO_EXTS and ext not in SUB_EXTS:
        return Action("skip", src, None, None, None, "not a video or subtitle")
    is_sub = ext in SUB_EXTS
    done = Path(convert["done_dir"])

    # Only video shows: an audio show of the same name (a podcast feed of a YouTube channel) must
    # never receive video files, whatever order media.yaml lists them in.
    show = match_show(src.name, video_shows([s for s in shows if s.convert]))
    if show is None or (is_sub and not show.subs):
        archived = _archived(src, OTHER_ARCHIVE, convert, None)
        if archived:
            return archived
        # A matched show (subtitle with subs: false) keeps its own handling; only unmatched names are library leftovers.
        target = library_target(src, shows, cache) if show is None else None
        if target and target.kind == "skip":
            return target
        if target:
            return _archived(src, target.archive, convert, target.show) or target
        if is_sub:
            # recorded in _other.txt only when its source is kept (see runner), so it is placed once
            return Action("move", src, done / src.name, None, None, "subtitle, no show keeps it")
        return Action("encode", src, done / output_name(src.name), OTHER_ARCHIVE, None, "no matching show")

    archive = archive_path(show)
    archived = _archived(src, archive, convert, show)
    if archived:
        return archived

    season = season_for(show, src.name, today)
    folder = _known_folder(show, cache)
    review = Path(convert["review_dir"])
    if show.season == "from_name":
        if folder is None and not _library_dirs(show.library_path, cache):
            # HandbrakeSort leaves files alone when it cannot see the show folders
            return Action("skip", src, None, archive, show, f"cannot list {show.library_path}")
        if season is None:
            dest_dir, reason = review, "no season in the name"
        elif folder is None:
            dest_dir, reason = review / show.name / f"Season {season}", "no {tvdb-} folder for the show"
        elif not _COMPLETE.search(_DATE_GROUP.sub("", src.name)):
            dest_dir, reason = review / folder / f"Season {season}", "no episode number"
        else:
            dest_dir, reason = show.library_path / folder / f"Season {season}", show.name
    else:
        dest_dir, reason = show.library_path / (folder or show.name) / f"Season {season}", show.name

    name = clean_name(src.name, show, dest_dir)
    if is_sub:
        return Action("move", src, dest_dir / name, archive, show, reason)
    return Action("encode", src, dest_dir / output_name(name), archive, show, reason)
