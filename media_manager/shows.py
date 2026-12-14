"""media.yaml: the shows the app downloads and converts, grouped into libraries.

Top-level keys: encoders, defaults, sources, convert, video, audio. `video` and `audio` map a
library name to {path, shows, <any show setting>}. A show's settings are resolved in this
order, later ones winning:
    defaults -> its source -> its library -> the show itself

Keys starting with "_" are notes and ignored; unknown keys are errors so typos are caught.
`!secret key` reads the value from config/secrets.yaml. See media.example.yaml.
"""

from __future__ import annotations

import socket
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import paths
from .convert.encoders import BUILTIN_ENCODERS


class ConfigError(ValueError):
    pass


# Keys a show, library, source or the defaults block may set (a show also needs `name`).
SETTING_KEYS = {
    "folder", "source", "url", "urls", "filename", "season", "match", "enabled", "convert",
    "encoders", "subs", "sub_langs", "resolution", "format", "audio_only", "audio_format",
    "album", "cookies", "cookies_from_browser", "referer", "embed_thumbnail", "embed_metadata", "break_on_existing",
    "batch_file", "extra_args", "metadata", "youtube_replace",
}
DOWNLOADERS = {"ytdlp", "youtube_library", "podcast", "floatplane", "none"}
NEEDS_URL = {"ytdlp", "podcast"}
MEDIA_TYPES = ("video", "audio")
SEASON_WORDS = {"auto_year", "from_name"}
TOP_LEVEL = {"encoders", "defaults", "sources", "convert", "download", *MEDIA_TYPES}
DOWNLOAD_DEFAULTS = {"staging_dir": "P:/Videos/Convert/Downloading"}
CONVERT_DEFAULTS = {
    "todo_dirs": ["P:/Videos/Convert/To-Do", "M:/Extra/Floatplane/To-Do"],
    "keep_source_dirs": ["M:/Extra/Floatplane/To-Do"],
    "done_dir": "P:/Videos/Convert/Done",
    "review_dir": "//nas/Media/To-Do",
    "organize_script": "P:/Code/ffmpeg/HandbrakeSort.ps1",
    "passes": 3,
    "max_size_ratio": 0.85,  # an encode larger than this share of the source is discarded
    "skip_below_kbps": 600,  # a source already below this overall bitrate is filed as is (0 = always encode)
    "sweep_limit": 20,   # download queues at most this many to-do files per run (0 = no sweep)
    "run_minutes": 120,  # `run` stops starting new convert files after this long (0 = no limit) when its next start is unknown
    "next_run_margin_minutes": 60,  # `run` stops starting new convert files this long before the task's next start
}
DEFAULT_PRIORITY = ["x265"]


@dataclass(frozen=True)
class Show:
    media_type: str
    library: str
    library_path: Path
    name: str
    folder: str | None
    source: str
    downloader: str
    urls: tuple[dict, ...]  # {"url": str, "filename": str | None}
    season: int | str  # int, "auto_year" or "from_name"
    match: tuple[str, ...]
    enabled: bool
    convert: bool
    encoders: tuple[str, ...]  # most preferred first; x265 always last
    subs: bool
    settings: dict  # every other resolved key


@dataclass(frozen=True)
class MediaConfig:
    shows: list[Show]
    encoders: dict[str, dict]
    convert: dict
    priority: list[str] = field(default_factory=lambda: list(DEFAULT_PRIORITY))  # this host's; for unmatched files
    download: dict = field(default_factory=lambda: dict(DOWNLOAD_DEFAULTS))


class _Loader(yaml.SafeLoader):
    pass


def _secret(loader, node):
    key = loader.construct_scalar(node)
    try:
        secrets = yaml.safe_load(paths.SECRETS_FILE.read_text(encoding="utf-8")) or {}
    except OSError as e:
        raise ConfigError(f"!secret {key}: cannot read {paths.SECRETS_FILE}: {e}") from e
    if not isinstance(secrets, dict) or key not in secrets:
        raise ConfigError(f"!secret {key}: key missing from {paths.SECRETS_FILE}")
    return secrets[key]


_Loader.add_constructor("!secret", _secret)


def _mapping(value, where: str) -> dict:
    """A mapping with "_" notes dropped (None counts as empty)."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a mapping")
    return {k: v for k, v in value.items() if not str(k).startswith("_")}


def _check_keys(block: dict, allowed: set, where: str) -> None:
    unknown = set(block) - allowed
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(map(str, unknown)))}")


def _name_list(value, where: str, known: dict) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(n, str) for n in value):
        raise ConfigError(f"{where}: encoders must be a list of names")
    for name in value:
        if name not in known:
            raise ConfigError(f"{where}: unknown encoder {name!r} (known: {', '.join(sorted(known))})")
    return value


def _encoder_section(raw, hostname: str) -> tuple[dict, list[str]]:
    """The merged encoder definitions and this host's priority list."""
    section = _mapping(raw, "encoders")
    priority_raw = section.pop("priority", None)
    definitions = {name: dict(d) for name, d in BUILTIN_ENCODERS.items()}
    for name, override in section.items():
        override = _mapping(override, f"encoders.{name}")
        _check_keys(override, {"input", "output"}, f"encoders.{name}")
        base = definitions.get(name, {"input": [], "output": []})
        merged = {part: override.get(part, base[part]) for part in ("input", "output")}
        for part, args in merged.items():
            if not isinstance(args, list):
                raise ConfigError(f"encoders.{name}.{part}: expected a list")
        definitions[name] = merged
    if priority_raw is None:
        return definitions, list(DEFAULT_PRIORITY)
    if isinstance(priority_raw, dict):
        by_host = {str(k).casefold(): v for k, v in priority_raw.items()}
        if "default" not in by_host:
            raise ConfigError("encoders.priority: a per-host map needs a `default` entry")
        for host, names in by_host.items():
            _name_list(names, f"encoders.priority.{host}", definitions)
        return definitions, list(by_host.get(hostname.casefold(), by_host["default"]))
    return definitions, list(_name_list(priority_raw, "encoders.priority", definitions))


def _layer(block, where: str, extra: set = frozenset()) -> dict:
    """One settings layer: notes dropped, keys checked, `url` turned into `urls`."""
    block = _mapping(block, where)
    _check_keys(block, SETTING_KEYS | extra, where)
    if "url" in block:
        if "urls" in block:
            raise ConfigError(f"{where}: set url or urls, not both")
        block["urls"] = [block.pop("url")]
    return block


def _urls(value, where: str) -> tuple[dict, ...]:
    if not isinstance(value, list):
        value = [value]
    out = []
    for item in value:
        if isinstance(item, str):
            item = {"url": item}
        item = _mapping(item, where)
        _check_keys(item, {"url", "filename"}, f"{where} urls item")
        if not isinstance(item.get("url"), str):
            raise ConfigError(f"{where}: every urls item needs a url")
        out.append({"url": item["url"], "filename": item.get("filename")})
    return tuple(out)


def _season(value, where: str):
    if isinstance(value, bool) or not (isinstance(value, int) or value in SEASON_WORDS):
        raise ConfigError(f"{where}: season must be a number, auto_year or from_name")
    return value


def _build_show(media_type, library, library_path, raw, lib_layer, sources, defaults, priority, encoders):
    if isinstance(raw, str):
        raw = {"name": raw}
    raw = _mapping(raw, f"{media_type}/{library}: show")
    if not isinstance(raw.get("name"), str) or not raw["name"]:
        raise ConfigError(f"{media_type}/{library}: every show needs a name")
    name = raw["name"]
    where = f"show {name!r} ({media_type}/{library})"
    show_layer = _layer({k: v for k, v in raw.items() if k != "name"}, where)

    source = show_layer.get("source") or lib_layer.get("source") or defaults.get("source") or ""
    if source and source not in sources:
        raise ConfigError(f"{where}: unknown source {source!r}")
    merged = {**defaults, **sources.get(source, {}), **lib_layer, **show_layer}
    downloader = merged.pop("downloader", "ytdlp")
    if downloader not in DOWNLOADERS:
        raise ConfigError(f"{where}: unknown downloader {downloader!r}")

    urls = _urls(merged.pop("urls", []), where)
    if downloader in NEEDS_URL and not urls and not merged.get("batch_file"):
        raise ConfigError(f"{where}: {downloader} show needs a url or batch_file")
    if downloader == "podcast" and len(urls) > 1:
        raise ConfigError(f"{where}: a podcast show takes one feed url, not {len(urls)}")

    season = _season(merged.pop("season", "from_name" if media_type == "video" else "auto_year"), where)
    match = merged.pop("match", None) or [name]
    match = [match] if isinstance(match, str) else match
    if not all(isinstance(m, str) for m in match):
        raise ConfigError(f"{where}: match must be a string or list of strings")

    own = merged.pop("encoders", None)
    chosen = list(priority) if own is None else list(_name_list(own, where, encoders))
    if "x265" not in chosen:
        chosen.append("x265")

    merged.pop("source", None)
    return Show(
        media_type=media_type, library=library, library_path=library_path, name=name,
        folder=merged.pop("folder", None), source=source, downloader=downloader, urls=urls,
        season=season, match=tuple(match), enabled=bool(merged.pop("enabled", True)),
        convert=bool(merged.pop("convert", True)), encoders=tuple(chosen),
        subs=bool(merged.pop("subs", False)), settings=merged,
    )


def _string_list(convert: dict, key: str) -> None:
    value = convert[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"convert.{key}: expected a list of folder paths")


def _check_convert(convert: dict) -> None:
    """Every convert setting has the right type; a scheduled run must not trip over a typo later."""
    for key in ("todo_dirs", "keep_source_dirs"):
        _string_list(convert, key)
    for key in ("done_dir", "review_dir", "organize_script"):
        if not isinstance(convert[key], str):
            raise ConfigError(f"convert.{key}: expected a path string")
    passes = convert["passes"]
    if isinstance(passes, bool) or not isinstance(passes, int) or passes < 1:
        raise ConfigError(f"convert.passes: expected a whole number of at least 1, got {passes!r}")
    for key in ("sweep_limit", "run_minutes", "next_run_margin_minutes", "skip_below_kbps"):
        value = convert[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ConfigError(f"convert.{key}: expected a whole number of at least 0, got {value!r}")
    ratio = convert["max_size_ratio"]
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 1:
        raise ConfigError(f"convert.max_size_ratio: expected a number above 0 and at most 1, got {ratio!r}")


def load(path: Path | None = None) -> MediaConfig:
    """Read media.yaml. Raises ConfigError, also for a missing or unreadable file."""
    path = paths.resolve(path or paths.MEDIA)
    if not path.is_file():
        raise ConfigError(f"{path}: not found")
    try:
        text = path.read_text(encoding="utf-8")
        raw = yaml.load(text, Loader=_Loader) or {}
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise ConfigError(f"{path}: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    raw = {k: v for k, v in raw.items() if not str(k).startswith("_")}
    _check_keys(raw, TOP_LEVEL, path.name)

    encoders, priority = _encoder_section(raw.get("encoders"), socket.gethostname())

    convert = _mapping(raw.get("convert"), "convert")
    _check_keys(convert, set(CONVERT_DEFAULTS), "convert")
    convert = {**CONVERT_DEFAULTS, **convert}
    _check_convert(convert)

    download = _mapping(raw.get("download"), "download")
    _check_keys(download, set(DOWNLOAD_DEFAULTS), "download")
    download = {**DOWNLOAD_DEFAULTS, **download}
    if not isinstance(download["staging_dir"], str):
        raise ConfigError("download.staging_dir: expected a path string")

    defaults = _layer(raw.get("defaults"), "defaults")
    if "encoders" in defaults:
        _name_list(defaults["encoders"], "defaults", encoders)
    sources = {}
    for source_name, block in _mapping(raw.get("sources"), "sources").items():
        layer = _layer(block, f"source {source_name!r}", {"downloader"})
        if "source" in layer:
            raise ConfigError(f"source {source_name!r}: a source cannot name another source")
        sources[source_name] = layer

    result: list[Show] = []
    seen_libraries: set[str] = set()
    for media_type in MEDIA_TYPES:
        for library, block in _mapping(raw.get(media_type), media_type).items():
            where = f"{media_type}/{library}"
            if library in seen_libraries:
                raise ConfigError(f"{where}: library name {library!r} is used under both video and audio")
            seen_libraries.add(library)
            block = _mapping(block, where)
            if not block.get("path"):
                raise ConfigError(f"{where}: needs a path")
            lib_layer = _layer({k: v for k, v in block.items() if k not in ("path", "shows")}, where)
            names: set[str] = set()
            for item in block.get("shows") or []:
                show = _build_show(media_type, library, Path(str(block["path"])), item, lib_layer,
                                   sources, defaults, priority, encoders)
                if show.name in names:
                    raise ConfigError(f"{where}: show {show.name!r} appears twice")
                names.add(show.name)
                result.append(show)
    return MediaConfig(shows=result, encoders=encoders, convert=convert, priority=priority,
                       download=download)


def select(shows: list[Show], types: list[str] | None = None, libraries: list[str] | None = None,
           only: list[str] | None = None) -> list[Show]:
    """Enabled shows narrowed by type and library; with `only`, exactly the named shows (even if disabled)."""
    wanted = {name.casefold() for name in only or []}
    unknown = wanted - {s.name.casefold() for s in shows}
    if unknown:
        raise ConfigError(f"no show named: {', '.join(sorted(unknown))}")
    types_cf = {t.casefold() for t in types or []}
    libs_cf = {lib.casefold() for lib in libraries or []}
    out = []
    for s in shows:
        if types_cf and s.media_type.casefold() not in types_cf:
            continue
        if libs_cf and s.library.casefold() not in libs_cf:
            continue
        if wanted:
            if s.name.casefold() not in wanted:
                continue
        elif not s.enabled:
            continue
        out.append(s)
    return out
