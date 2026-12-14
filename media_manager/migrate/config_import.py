"""Generate media.yaml from the old projects (one-off; the result is then reviewed and hand-edited).

    python -m media_manager.migrate.config_import [--force] [--download-ps1 P] [--videos P]
        [--feeds P] [--shows-json P] [--podcasts-root P]

Reads yt-dlp's Download.ps1, youtube-sorter's videos.txt, podcast-downloader's rss_feeds.txt
and ffmpeg's shows.json. Writes media.yaml (refused if it exists, unless --force),
config/secrets.yaml (private feed URLs, merged into any existing keys) and
config/migration.yaml (old archive files per show, existing podcast folders).
Secret values are never printed.
"""

from __future__ import annotations

import argparse
import datetime
import json
import re
import shlex
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .. import paths
from ..shows import CONVERT_DEFAULTS

YTDLP_DIR = "P:/Code/yt-dlp"
INPUTS = {
    "download_ps1": f"{YTDLP_DIR}/Download.ps1",
    "videos": "P:/Code/youtube-sorter/YouTubeDownloader/videos.txt",
    "feeds": "P:/Code/podcast-downloader/rss_feeds.txt",
    "shows_json": "P:/Code/ffmpeg/shows.json",
    "podcasts_root": "M:/Podcasts",
}
# library -> (media type, path), in the order they are written
LIBRARIES = {
    "TV Shows": ("video", "M:/TV Shows"),
    "YouTube": ("video", "M:/YouTube"),
    "Other": ("video", "M:/To-Do"),
    "Podcasts": ("audio", "M:/Podcasts"),
    "Music": ("audio", "M:/To-Do/Music {}"),
}
SHOWS_JSON_LIBRARIES = {"TV": "TV Shows", "YouTube": "YouTube"}
ENCODERS = {"priority": {"MEDIA-PC": ["x265"], "HELPER-PC": ["amf", "x265"],
                         "default": ["nvenc", "qsv", "amf", "x265"]}}

# yt-dlp flags -> job keys
VALUE_FLAGS = {"--sub-langs": "sub_langs", "--referer": "referer", "-f": "format", "--cookies": "cookies",
               "--download-archive": "archive", "-o": "output", "-a": "batch_file",
               "--audio-format": "audio_format"}
BOOL_FLAGS = {"--write-subs": "subs", "--embed-thumbnail": "embed_thumbnail", "--embed-metadata": "embed_metadata",
              "--break-on-existing": "break_on_existing", "-x": "audio_only", "--extract-audio": "audio_only"}
BOOL_KEYS = ("subs", "embed_thumbnail", "embed_metadata", "break_on_existing", "audio_only")
VALUE_KEYS = ("cookies", "referer", "format", "sub_langs")  # shared via the source when most shows agree
KEY_ORDER = ("name", "enabled", "source", "url", "urls", "filename", "folder", "match", "season", "convert",
             "batch_file", "subs", "sub_langs", "format", "audio_only", "audio_format", "album", "cookies",
             "referer", "embed_thumbnail", "embed_metadata", "break_on_existing", "extra_args", "metadata",
             "youtube_replace")

SECTION = re.compile(r"^#\s*([A-Z]+)\s*-{3,}")      # "# DROPOUT -----"
TRAILING_COMMENT = re.compile(r"\s+#([^'\"#]+)$")   # "... <url> #CD Playlist"
TV_NAME = re.compile(r"^(.+?\(\d{4}\))\s+- S")      # "Game Changer (2019) - S08E..."
TVDB_TAG = re.compile(r"\s*\{tvdb-[^}]*\}\s*$")


class Secret(str):
    """A secrets.yaml key, written as `!secret <key>`."""


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


_Dumper.add_representer(Secret, lambda dumper, key: dumper.represent_scalar("!secret", str(key)))


def _dump(data) -> str:
    text = yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=200)
    return re.sub(r"!secret '(\w+)'", r"!secret \1", text)  # PyYAML quotes every custom-tagged scalar


# --- Download.ps1 ---------------------------------------------------------------------------

def _parse_args(args: list[str]) -> dict:
    job = dict.fromkeys(["url", *VALUE_FLAGS.values()])
    job.update(dict.fromkeys(BOOL_KEYS, False))
    job["extra_args"] = []
    it = iter(args)
    for arg in it:
        if arg in VALUE_FLAGS:
            job[VALUE_FLAGS[arg]] = next(it, None)
        elif arg in BOOL_FLAGS:
            job[BOOL_FLAGS[arg]] = True
        elif arg == "--cookies-from-browser":
            job["extra_args"] += [arg, next(it, "")]
        elif arg.startswith("-"):
            job["extra_args"].append(arg)
        else:
            job["url"] = arg
    return job


def parse_download_ps1(text: str) -> list[dict]:
    """One dict per yt-dlp download line (lines without -o, like `yt-dlp -U`, are skipped).

    `name` is the line's trailing `#comment`, else the nearest `#Comment` line above it in the
    same section; `enabled` is False for `#yt-dlp` lines; `section` is the `# NAME ----` header.
    """
    jobs, comment, section = [], None, None
    for raw in text.splitlines():
        line = raw.strip()
        header = SECTION.match(line)
        if header:
            section, comment = header.group(1), None
            continue
        enabled = not line.startswith("#")
        body = line if enabled else line[1:].strip()
        if not body.startswith("yt-dlp "):
            if line.startswith("#"):
                comment = line[1:].strip()
            continue
        name = comment
        trailing = TRAILING_COMMENT.search(body)
        if trailing:
            name, body = trailing.group(1).strip(), body[:trailing.start()]
        job = _parse_args(shlex.split(body.rstrip().rstrip(";"), posix=True)[1:])
        if job["output"]:
            jobs.append({"name": name, "enabled": enabled, "section": section, **job})
    return jobs


def _filename(output: str, library: str) -> str:
    """The -o template relative to the library path, else just its file name."""
    base = LIBRARIES[library][1] + "/"
    return output[len(base):] if output.startswith(base) else output.rsplit("/", 1)[-1]


def _classify(job: dict):
    """(library, show name, extra show keys) for one job, or None if it fits no rule."""
    output = job["output"]
    if job["batch_file"]:
        return "Other", "Batch", {"batch_file": "lists/" + job["batch_file"], "convert": False}
    if job["section"] == "MUSIC":
        return "Music", job["name"] or job["url"], {}
    folder, file = output.rsplit("/", 1)
    if job["audio_only"]:
        album = re.search(r" - ([^%/]+?) - %\(title\)", file)
        return "Podcasts", folder.rsplit("/", 1)[-1], {"album": album.group(1)} if album else {}
    tv = TV_NAME.match(file)
    if tv:
        return "TV Shows", re.sub(r"\s+", " ", tv.group(1)), {"season": "from_name"}
    return None


def import_download_ps1(jobs: list[dict], libs: dict, archives: dict, warn) -> list[dict]:
    """Add the Download.ps1 shows to `libs`; return them (still holding their raw `_settings`)."""
    made: dict[tuple, dict] = {}
    for job in jobs:
        if job["section"] == "BATCH" and not job["enabled"]:
            continue  # commented-out alternatives of the active batch job
        kind = _classify(job)
        if kind is None:
            warn(f"Download.ps1: no rule for the job writing {job['output']!r}; skipped")
            continue
        library, name, extra = kind
        settings = {key: job[key] for key in BOOL_KEYS + VALUE_KEYS}
        if settings["cookies"]:
            settings["cookies"] = settings["cookies"].removeprefix("./")
        show = made.get((library, name))
        if show is None:
            referer = (job["referer"] or "") + (job["url"] or "")
            show = made[(library, name)] = {
                "name": name, "enabled": job["enabled"],
                "source": "dropout" if "dropout.tv" in referer else "youtube",
                "urls": [], **extra, "_settings": settings}
            if job["audio_format"]:
                show["audio_format"] = job["audio_format"]
            if job["extra_args"]:
                show["extra_args"] = job["extra_args"]
            libs[library].append(show)
        elif settings != show["_settings"]:
            warn(f"Download.ps1: {library}/{name}: lines differ in settings; kept the first line's")
        filename = _filename(job["output"], library)
        if job["url"]:
            show["urls"].append({"url": job["url"], "filename": filename})
        else:
            show["filename"] = filename
        if job["archive"]:
            archive = archives.setdefault(f"{library}/{name}", [])
            if f"{YTDLP_DIR}/{job['archive']}" not in archive:
                archive.append(f"{YTDLP_DIR}/{job['archive']}")
    return list(made.values())


def factor_sources(ps1_shows: list[dict]) -> dict[str, dict]:
    """Settings most of a source's enabled shows agree on move to the source; shows keep the rest."""
    sources = {}
    for source in dict.fromkeys(s["source"] for s in ps1_shows):
        members = [s for s in ps1_shows if s["source"] == source]
        voters = [s for s in members if s["enabled"]] or members
        shared = {}
        for key in BOOL_KEYS + VALUE_KEYS:
            value, count = Counter(s["_settings"][key] for s in voters).most_common(1)[0]
            if count * 2 > len(voters) and value not in (None, False):
                shared[key] = value
        for show in members:
            own = show.pop("_settings")
            for key in BOOL_KEYS + VALUE_KEYS:
                if own[key] != shared.get(key, False if key in BOOL_KEYS else None):
                    show[key] = own[key]  # None (null) unsets a source value
        sources[source] = {"downloader": "ytdlp", **shared}
    return sources


# --- videos.txt -----------------------------------------------------------------------------

def import_videos(text: str, libs: dict) -> None:
    """One youtube_library show per comment prefix (the text before ` - `)."""
    groups: dict[str, dict] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"\s+#", line, maxsplit=1)
        url = parts[0].strip()
        name = (parts[1].strip() if len(parts) > 1 else url).split(" - ", 1)[0].strip()
        if name not in groups:
            groups[name] = {"name": name, "source": "youtube_library", "season": "auto_year", "urls": []}
            libs["YouTube"].append(groups[name])
        groups[name]["urls"].append(url)


# --- rss_feeds.txt --------------------------------------------------------------------------

def _podcast_folders(root: Path, warn) -> dict[str, Path]:
    try:
        return {p.name.casefold(): p for p in root.iterdir() if p.is_dir()}
    except OSError:
        warn(f"podcasts root {root} cannot be read; no podcast folders resolved")
        return {}


def _resolve_podcast(show: dict, candidates: list, folders: dict, podcast_dirs: dict, warn) -> None:
    """Name the show after its existing folder and pick up the folder's metadata_overrides.json."""
    found = next((folders[c.casefold()] for c in candidates if c and c.casefold() in folders), None)
    if found is None:
        podcast_dirs[f"Podcasts/{show['name']}"] = None
        warn(f"podcast folder not found for {show['name']!r}")
        return
    show["name"] = found.name
    podcast_dirs[f"Podcasts/{found.name}"] = found.as_posix()
    overrides_file = found / "metadata_overrides.json"
    if overrides_file.is_file():
        overrides = json.loads(overrides_file.read_text(encoding="utf-8-sig"))
        youtube_replace = overrides.pop("youtube_replace", None)
        if overrides:
            show["metadata"] = overrides
        if youtube_replace is not None:
            show["youtube_replace"] = youtube_replace


def _secret_key(name: str, taken: dict) -> str:
    base = "podcast_" + re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_")
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


SECRET_HOSTS = ("feeds.supercast.com", "www.patreon.com")  # plus *.memberfulcontent.com


def _is_private_feed(url: str) -> bool:
    """Feeds that carry a personal token: an `auth=` query or a tokenised host."""
    host = urlsplit(url).hostname or ""
    return "auth=" in url or host in SECRET_HOSTS or host.endswith(".memberfulcontent.com")


def import_feeds(text: str, folders: dict, libs: dict, secrets: dict, podcast_dirs: dict, warn) -> None:
    """`#Name` above `URL [| Folder]`; commented URLs are skipped; private feed URLs go to secrets."""
    comment = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            body = line[1:].strip()
            comment = None if "://" in body else body
            continue
        url, _, folder = (part.strip() for part in line.partition("|"))
        show = {"name": folder or comment or url, "source": "rss"}
        _resolve_podcast(show, [folder, comment], folders, podcast_dirs, warn)
        if _is_private_feed(url):
            key = _secret_key(show["name"], secrets)
            secrets[key] = url
            url = Secret(key)
        show["url"] = url
        libs["Podcasts"].append(show)
        comment = None


# --- shows.json -----------------------------------------------------------------------------

def _distinct(names) -> list[str]:
    seen, out = set(), []
    for name in names:
        if name.casefold() not in seen:
            seen.add(name.casefold())
            out.append(name)
    return out


def import_shows_json(data: dict, libs: dict, note, warn) -> None:
    """Convert-only shows; entries sharing a ShowTitle merge, as do shows already in the library."""
    entries: dict[tuple, dict] = {}
    for e in data.get("Shows", []):
        library = SHOWS_JSON_LIBRARIES.get(e.get("Library"))
        if library is None:
            warn(f"shows.json: {e.get('ShowTitle')!r} has unknown Library {e.get('Library')!r}; skipped")
            continue
        title = e["ShowTitle"].strip()
        key = (library, title.casefold())
        if key in entries:
            entries[key]["match"].append(e["ShowTitleShort"])
            note(f"shows.json: merged duplicate entry {title!r} (ShowTitleShort {e['ShowTitleShort']!r})")
            continue
        name = TVDB_TAG.sub("", title)
        season = str(e.get("CurrentSeason", "AUTO_YEAR"))
        entries[key] = {"library": library, "name": name, "folder": title if name != title else None,
                        "match": [e["ShowTitleShort"]],
                        "season": "auto_year" if season.upper() == "AUTO_YEAR" else int(season),
                        "subs": not e.get("ExcludeSubtitles", False)}
    for entry in entries.values():
        shows = libs[entry["library"]]
        show = next((s for s in shows if s["name"].casefold() == entry["name"].casefold()), None)
        if show is not None:
            note(f"shows.json: {entry['name']!r} merged into the existing {entry['library']}/{show['name']} show")
            show["match"] = _distinct([show["name"], *show.get("match", []), *entry["match"]])
        else:
            show = {"name": entry["name"], "source": "manual", "match": _distinct(entry["match"]),
                    "season": entry["season"], "subs": entry["subs"]}
            shows.append(show)
        if entry["folder"]:
            show["folder"] = entry["folder"]
        if [m.casefold() for m in show["match"]] == [show["name"].casefold()]:
            del show["match"]  # the default


# --- output ---------------------------------------------------------------------------------

def _tidy(show: dict) -> dict:
    show = dict(show)
    urls = show.pop("urls", [])
    if len(urls) == 1 and isinstance(urls[0], dict):
        show["url"] = urls[0]["url"]
        if urls[0]["filename"]:
            show["filename"] = urls[0]["filename"]
    elif len(urls) == 1:
        show["url"] = urls[0]
    elif urls:
        show["urls"] = [{k: v for k, v in u.items() if v is not None} if isinstance(u, dict) else u for u in urls]
    if show.get("enabled") is True:
        del show["enabled"]
    return dict(sorted(show.items(), key=lambda kv: KEY_ORDER.index(kv[0])))


def _library_block(library: str, shows: list[dict], warn) -> dict:
    """{path, source?, season?, shows}: a source/season every show has moves up when most share it."""
    block = {"path": LIBRARIES[library][1]}
    for key in ("source", "season"):
        if all(key in s for s in shows):
            top = Counter(s[key] for s in shows).most_common(1)[0][0]
            block[key] = top
            for show in shows:
                if show[key] == top:
                    del show[key]
    names = set()
    for show in shows:
        base, n = show["name"], 2
        while show["name"].casefold() in names:
            show["name"], n = f"{base} ({n})", n + 1
        if show["name"] != base:
            warn(f"{library}: two shows named {base!r}; renamed one to {show['name']!r}")
        names.add(show["name"].casefold())
    block["shows"] = [_tidy(s) for s in shows]
    return block


def render_media(sources: dict, convert: dict, libs: dict, warn, today: str) -> str:
    header = (f"# Generated on {today} by `python -m media_manager.migrate.config_import`; it is now hand-edited.\n"
              "# Check it with:  python -m media_manager shows   (every key is explained in media.example.yaml)\n\n")
    sections = [{"encoders": ENCODERS}, {"convert": convert}, {"sources": sources}]
    for media_type in ("video", "audio"):
        block = {lib: _library_block(lib, libs[lib], warn)
                 for lib, (kind, _) in LIBRARIES.items() if kind == media_type and libs[lib]}
        if block:
            sections.append({media_type: block})
    return header + "\n".join(_dump(section) for section in sections)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m media_manager.migrate.config_import", description=__doc__.split("\n")[0])
    for key, default in INPUTS.items():
        p.add_argument("--" + key.replace("_", "-"), default=default, metavar="PATH")
    p.add_argument("--force", action="store_true", help="overwrite an existing media.yaml")
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if paths.MEDIA.exists() and not args.force:
        print(f"{paths.MEDIA} already exists; pass --force to overwrite it.")
        return 1
    warnings, notes = [], []
    libs = {name: [] for name in LIBRARIES}
    archives, podcast_dirs, new_secrets = {}, {}, {}
    try:
        jobs = parse_download_ps1(Path(args.download_ps1).read_text(encoding="utf-8-sig"))
        videos = Path(args.videos).read_text(encoding="utf-8-sig")
        feeds = Path(args.feeds).read_text(encoding="utf-8-sig")
        shows_json = json.loads(Path(args.shows_json).read_text(encoding="utf-8-sig"))
        existing_secrets = {}
        if paths.SECRETS_FILE.exists():
            existing_secrets = yaml.safe_load(paths.SECRETS_FILE.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError) as e:
        print(f"cannot read input: {e}")
        return 1
    if not isinstance(existing_secrets, dict):
        print(f"{paths.SECRETS_FILE}: expected a mapping")
        return 1

    found = factor_sources(import_download_ps1(jobs, libs, archives, warnings.append))
    sources = {"dropout": found.get("dropout", {"downloader": "ytdlp"}),
               "youtube": found.get("youtube", {"downloader": "ytdlp"}),
               "youtube_library": {"downloader": "youtube_library"},
               "rss": {"downloader": "podcast"}, "manual": {"downloader": "none"}}
    folders = _podcast_folders(Path(args.podcasts_root), warnings.append)
    for show in libs["Podcasts"]:
        _resolve_podcast(show, [show["name"]], folders, podcast_dirs, warnings.append)
    import_videos(videos, libs)
    import_feeds(feeds, folders, libs, new_secrets, podcast_dirs, warnings.append)
    import_shows_json(shows_json, libs, notes.append, warnings.append)
    convert = {**CONVERT_DEFAULTS}
    if shows_json.get("KeepSourceFolders"):
        convert["keep_source_dirs"] = [p.replace("\\", "/") for p in shows_json["KeepSourceFolders"]]

    counts = [(LIBRARIES[lib][0], lib, len(shows), sum(not s.get("enabled", True) for s in shows))
              for lib, shows in libs.items() if shows]
    media_text = render_media(sources, convert, libs, warnings.append, datetime.date.today().isoformat())

    paths.MEDIA.parent.mkdir(parents=True, exist_ok=True)
    paths.MEDIA.write_text(media_text, encoding="utf-8")
    paths.CONFIG.mkdir(parents=True, exist_ok=True)
    (paths.CONFIG / "migration.yaml").write_text(
        _dump({"archives": archives, "podcast_dirs": podcast_dirs}), encoding="utf-8")
    if new_secrets:
        paths.SECRETS_FILE.parent.mkdir(parents=True, exist_ok=True)
        paths.SECRETS_FILE.write_text(_dump({**existing_secrets, **new_secrets}), encoding="utf-8")

    for media_type, lib, total, disabled in counts:
        print(f"{media_type}/{lib}: {total} shows" + (f" ({disabled} disabled)" if disabled else ""))
    for line in notes:
        print(f"note: {line}")
    for line in warnings:
        print(f"warning: {line}")
    print(f"wrote {paths.MEDIA}, {paths.CONFIG / 'migration.yaml'}"
          + (f", {len(new_secrets)} key(s) to {paths.SECRETS_FILE}" if new_secrets else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
