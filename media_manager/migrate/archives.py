"""Seed the per-show archive files from the old projects' archives (never replaces anything).

    python -m media_manager migrate-archives [--print] [--config P] [--ffmpeg-archive P] [--library-archive P ...]
                                     [--floatplane-db FILE]

Sources, all merged into data/archives/<library>/<show>.txt:
  * every file listed for the show in config/migration.yaml (old yt-dlp archives),
  * for every youtube_library show, the union of the old YouTube downloader's archive and this
    project's data/download_archive.txt,
  * for every podcast show, <existing podcast folder>/archive.txt,
  * each line of ffmpeg's archive.txt, to the video show whose match prefix + " - " starts it
    (longest prefix wins, compared folded and case-insensitive), else data/archives/_other.txt.
  * for the Floatplane show (migration.yaml `floatplane: {show, db}`), `floatplane <id>` for every key of
    float.exe's attachments.json.
A real run always creates data/archives/_other.txt (convert refuses to run without it).
Running it again adds nothing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from .. import paths
from ..archive import OTHER_ARCHIVE, Archive, archive_path, fold
from ..convert.routing import match_show, video_shows
from ..shows import ConfigError, MediaConfig, Show
from ..shows import load as load_config

FFMPEG_ARCHIVE = Path("P:/Code/ffmpeg/archive.txt")
LIBRARY_ARCHIVES = [Path("P:/Code/youtube-sorter/YouTubeDownloader/download_archive.txt"), paths.LIBRARY_ARCHIVE]


FLOATPLANE_SHOW = "TV Shows/Floatplane Exclusive (2017)"
FLOATPLANE_DB = Path("P:/Code/floatplane-downloader/db/attachments.json")
_ATTACHMENT_ID = re.compile(r"[A-Za-z0-9_-]+")


def _key(text: str) -> str:
    return fold(text).casefold()


def _read_lines(path: Path) -> list[str]:
    text = Path(path).read_text(encoding="utf-8-sig")
    return [line for line in (raw.rstrip("\r") for raw in text.split("\n")) if line]


def _warn(message: str) -> None:
    print(f"--- WARNING: {message}")


def _read_source(path, label: str) -> list[str]:
    path = Path(path)
    if not path.is_file():
        _warn(f"{label}: {path} not found, skipped")
        return []
    try:
        return _read_lines(path)
    except (OSError, UnicodeDecodeError) as e:
        _warn(f"{label}: cannot read {path}: {e}, skipped")
        return []


def _find_show(config: MediaConfig, key: str) -> Show | None:
    library, _, name = key.partition("/")
    for show in config.shows:
        if _key(show.library) == _key(library) and _key(show.name) == _key(name):
            return show
    return None


def _floatplane_lines(db: Path) -> list[str]:
    """`floatplane <attachment id>` for every key of float.exe's attachments.json (what yt-dlp records)."""
    label = "floatplane"
    db = Path(db)
    if not db.is_file():
        _warn(f"{label}: {db} not found, skipped")
        return []
    try:
        data = json.loads(db.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:  # ValueError covers JSONDecodeError and UnicodeDecodeError
        _warn(f"{label}: cannot read {db}: {e}, skipped")
        return []
    if not isinstance(data, dict):
        _warn(f"{label}: {db} is not a JSON object, skipped")
        return []
    ids = [k for k in data if isinstance(k, str) and _ATTACHMENT_ID.fullmatch(k)]
    if len(ids) < len(data):
        _warn(f"{label}: {len(data) - len(ids)} keys in {db} are not attachment ids, skipped")
    return [f"floatplane {k}" for k in ids]


def migrate(config: MediaConfig, migration: dict, ffmpeg_archive: Path, library_archives: list[Path],
            print_only: bool, floatplane_db: Path | None = None) -> dict[str, int]:
    """Merge every source into the per-show archives; returns lines added (or that would be) per archive path."""
    wanted: dict[Path, list[str]] = {}

    def want(path: Path, lines: list[str]) -> None:
        wanted.setdefault(path, []).extend(lines)

    for key, files in ((migration or {}).get("archives") or {}).items():
        show = _find_show(config, key)
        if show is None:
            _warn(f"migration.yaml archives: {key!r} is not in media.yaml, skipped")
            continue
        for file in files or []:
            want(archive_path(show), _read_source(file, key))

    library_lines: list[str] = []
    for file in library_archives:
        library_lines += _read_source(file, "library archive")
    for show in config.shows:
        if show.downloader == "youtube_library":
            want(archive_path(show), library_lines)

    for key, folder in ((migration or {}).get("podcast_dirs") or {}).items():
        show = _find_show(config, key)
        if show is None:
            _warn(f"migration.yaml podcast_dirs: {key!r} is not in media.yaml, skipped")
        elif not folder:
            _warn(f"{key}: no existing podcast folder recorded, skipped")
        else:
            want(archive_path(show), _read_source(Path(folder) / "archive.txt", key))

    fp = (migration or {}).get("floatplane") or {}
    fp_key = fp.get("show") or FLOATPLANE_SHOW
    fp_show = _find_show(config, fp_key)
    if fp_show is None:
        _warn(f"floatplane: {fp_key!r} is not in media.yaml, skipped")
    else:
        want(archive_path(fp_show), _floatplane_lines(floatplane_db or fp.get("db") or FLOATPLANE_DB))

    # ffmpeg's lines are video conversions: video shows only (converted or not), so a channel that
    # is also a podcast gets them in its YouTube archive.
    targets = video_shows(config.shows)
    for line in _read_source(ffmpeg_archive, "ffmpeg archive"):
        show = match_show(line, targets)
        want(archive_path(show) if show else OTHER_ARCHIVE, [line])
    want(OTHER_ARCHIVE, [])  # always reported, and always created: convert checks it exists

    added: dict[str, int] = {}
    for path, lines in wanted.items():
        archive = Archive(path)
        if print_only:
            count = len({line for line in lines if line not in archive})
        else:
            count = archive.merge(lines)
        added[str(path)] = count
    if not print_only and not OTHER_ARCHIVE.exists():
        OTHER_ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
        OTHER_ARCHIVE.touch()  # marks the archives as seeded, even with nothing to add
    return added


def _display(path: str) -> str:
    try:
        return Path(path).relative_to(paths.ROOT).as_posix()
    except ValueError:
        return path


def run(args) -> int:
    try:
        config = load_config(paths.resolve(args.config))
    except (ConfigError, OSError) as e:
        print(f"--- ERROR: {e}")
        return 2
    migration_file = paths.CONFIG / "migration.yaml"
    migration: dict = {}
    if migration_file.exists():
        try:
            migration = yaml.safe_load(migration_file.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as e:
            print(f"--- ERROR: {migration_file}: {e}")
            return 2
    else:
        _warn(f"{migration_file} not found; only the library and ffmpeg archives are used")
    library_archives = [Path(p) for p in (args.library_archive or LIBRARY_ARCHIVES)]
    floatplane_db = Path(args.floatplane_db) if args.floatplane_db else None
    result = migrate(config, migration, Path(args.ffmpeg_archive), library_archives, args.print_only, floatplane_db)
    for path, count in sorted(result.items()):
        print(f"{_display(path)}: {'would add ' + str(count) if args.print_only else '+' + str(count)}")
    total = sum(result.values())
    print(f"Total: {'would add ' + str(total) if args.print_only else '+' + str(total)} lines in {len(result)} archives")
    return 0
