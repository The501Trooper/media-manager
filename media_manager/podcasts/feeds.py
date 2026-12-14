"""RSS podcasts: plan numbered episodes per year, download them, tag them, archive their GUIDs.

Layout and tags follow podcast_downloader.py V8: `<show>/<YYYY>/<NN> - <title>.<ext>`.
Feed URLs can hold access tokens, so nothing here prints one; use `redact` on any error text.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import feedparser
import requests

from ..archive import Archive, archive_path
from ..shows import Show
from .tags import NotAudioError, tag_episode

USER_AGENT = "PodcastDownloader/8.0"
ATTEMPTS = 3
RETRY_DELAY = 5
MIN_SECRET_PIECE = 8  # shorter URL pieces are too generic to redact on their own
TYPE_EXTENSIONS = {
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a", "audio/aac": ".aac",
}
FEED_URL_PLACEHOLDER = "<feed url>"
AUDIO_EXTENSIONS = (".mp3", ".m4a", ".aac")
_ILLEGAL = re.compile(r'[\\/*?:"<>|]')
_NUMBERED = re.compile(r"^(\d+) - (.*)\.[^.]+$")


@dataclass
class Episode:
    guid: str
    title: str
    published: time.struct_time
    url: str | None
    year: str
    track: int
    padding: int
    filename: str


@dataclass
class FeedResult:
    downloaded: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    feed_title: str | None = None


def sanitize_title(title: str) -> str:
    return re.sub(r"\s+", " ", _ILLEGAL.sub("", title)).strip()[:150]


def show_dir(show: Show) -> Path:
    return Path(show.library_path) / (show.folder or show.name)


def feed_url(show: Show) -> str:
    return show.urls[0]["url"]


def redact(text: str, show: Show) -> str:
    """Replace each of the show's feed URLs, and their query strings and paths (where tokens live)."""
    text = str(text)
    for entry in show.urls:
        url = entry["url"]
        parts = urlsplit(url)
        text = text.replace(url, FEED_URL_PLACEHOLDER)
        if parts.query:
            text = text.replace(f"{parts.path}?{parts.query}", "<feed path>")
            if len(parts.query) >= MIN_SECRET_PIECE:
                text = text.replace(parts.query, "<token>")
        if len(parts.path) >= MIN_SECRET_PIECE:
            text = text.replace(parts.path, "<feed path>")
    return text


def _scrub(text, show: Show, *extra: str | None) -> str:
    """Redact the feed URL and any episode URL, including the pieces requests quotes on their own."""
    text = redact(text, show)
    for url in extra:
        if not url:
            continue
        parts = urlsplit(url)
        text = text.replace(url, "<episode url>")
        if parts.query:
            text = text.replace(f"{parts.path}?{parts.query}", "<episode path>")
            if len(parts.query) >= MIN_SECRET_PIECE:
                text = text.replace(parts.query, "<token>")
        if len(parts.path) >= MIN_SECRET_PIECE:
            text = text.replace(parts.path, "<episode path>")
    return text


class FetchError(Exception):
    """A short, URL-free description of a failed HTTP request."""


def _http_failure(error: Exception, url: str) -> FetchError:
    """Status code and reason, or class name and host: never the requests message (it quotes the
    final, possibly redirected and signed, URL)."""
    response = getattr(error, "response", None)
    if isinstance(error, requests.HTTPError) and response is not None and response.status_code:
        return FetchError(f"HTTP {response.status_code} {response.reason or ''}".strip())
    return FetchError(f"{type(error).__name__} ({urlsplit(url).hostname})")


def requests_fetch(url: str, dest) -> None:
    try:
        with requests.get(url, stream=True, timeout=60, headers={"User-Agent": USER_AGENT}) as r:
            r.raise_for_status()
            with open(dest, "wb") as handle:
                for chunk in r.iter_content(chunk_size=8192):
                    handle.write(chunk)
    except requests.RequestException as e:
        raise _http_failure(e, url) from None


def _extension(url: str | None, default: str, mime: str | None = None) -> str:
    ext = os.path.splitext(url.split("?")[0])[-1] if url else ""
    if ext:
        return ext
    return TYPE_EXTENSIONS.get((mime or "").split(";")[0].strip().lower(), default)


def plan_episodes(feed) -> list[Episode]:
    """Every entry with a publish date and GUID, numbered by position within its year."""
    by_year: dict[str, list] = {}
    for entry in feed.entries:
        if entry.get("published_parsed") and entry.get("guid"):
            by_year.setdefault(time.strftime("%Y", entry.published_parsed), []).append(entry)
    plan = []
    for year in sorted(by_year):
        entries = sorted(by_year[year], key=lambda e: e.published_parsed)
        padding = 3 if len(entries) > 100 else 2
        for index, entry in enumerate(entries, 1):
            enclosures = entry.get("enclosures") or []
            url = enclosures[0].get("href") if enclosures else None
            mime = enclosures[0].get("type") if enclosures else None
            title = entry.get("title") or "Untitled"
            filename = f"{index:0{padding}d} - {sanitize_title(title)}{_extension(url, '.mp3', mime)}"
            plan.append(Episode(entry.guid, title, entry.published_parsed, url, year, index, padding, filename))
    return plan


def _fetch_with_retries(fetch, url: str, dest: Path, sleep, show: Show, extra=()) -> str | None:
    """Fetch to `dest`; returns None on success or the redacted last error. Leaves nothing on failure."""
    error = None
    for attempt in range(ATTEMPTS):
        ok = False
        try:
            fetch(url, dest)
            ok = True
            return None
        except Exception as e:  # noqa: BLE001 - any failure is a failed attempt
            error = _scrub(e, show, url, *extra)
            print(f"  Download attempt {attempt + 1}/{ATTEMPTS} failed: {error}")
        finally:
            if not ok:  # also on Ctrl+C: never leave a partial file behind
                Path(dest).unlink(missing_ok=True)
        if attempt < ATTEMPTS - 1:
            sleep(RETRY_DELAY)
    return error


def _fetch_cover(feed, folder: Path, fetch, sleep, show: Show) -> Path | None:
    image = feed.feed.get("image") or {}
    href = image.get("href") if hasattr(image, "get") else None
    if not href:
        return None
    cover = folder / f"folder{_extension(href, '.jpg')}"
    if cover.exists():
        return cover
    print("  Downloading show cover art...")
    folder.mkdir(parents=True, exist_ok=True)
    part = cover.with_name(cover.name + ".part")
    if _fetch_with_retries(fetch, href, part, sleep, show) is None:
        os.replace(part, cover)
        return cover
    return None


def _metadata(show: Show, feed_title: str, ep: Episode) -> dict:
    metadata = {
        "title": ep.title, "artist": feed_title, "albumartist": feed_title, "album": ep.year,
        "year": ep.year, "date": time.strftime("%Y-%m-%d", ep.published), "genre": "Podcast",
        "tracknumber": f"{ep.track:0{ep.padding}d}",
    }
    overrides = dict(show.settings.get("metadata") or {})
    metadata.update({k: str(v) for k, v in overrides.items()})
    if "artist" in overrides and "albumartist" not in overrides:
        metadata["albumartist"] = metadata["artist"]
    return metadata


def cleanup_duplicates(year_dir: Path) -> None:
    """Delete smaller copies sharing track number and title; warn on same number, different title."""
    by_track: dict[int, dict[str, list[Path]]] = {}
    for path in sorted(year_dir.iterdir()):
        match = _NUMBERED.match(path.name)
        if match and path.suffix.lower() in AUDIO_EXTENSIONS:
            by_track.setdefault(int(match.group(1)), {}).setdefault(match.group(2), []).append(path)
    for track, titles in by_track.items():
        for title, files in titles.items():
            if len(files) < 2:
                continue
            best = max(files, key=lambda p: p.stat().st_size)
            print(f"  Duplicate track {track} '{title}': keeping '{best.name}'.")
            for path in files:
                if path != best:
                    try:
                        path.unlink()
                        print(f"    Deleted '{path.name}'.")
                    except OSError as e:
                        print(f"    Failed to delete '{path.name}': {e}")
        if len(titles) > 1:
            print(f"--- WARNING: track {track} in {year_dir.name} has different titles: "
                  + "; ".join(sorted(titles)))


def _default_parse(url: str):
    """Fetch with a timeout, then parse the bytes as if feedparser had fetched the URL itself
    (the headers keep relative GUIDs and links resolving the same way)."""
    try:
        response = requests.get(url, timeout=60, headers={"User-Agent": USER_AGENT})
        response.raise_for_status()
    except requests.HTTPError as e:
        raise _http_failure(e, url) from None
    except Exception as e:  # noqa: BLE001 - class name only: the message may hold the URL
        raise FetchError(type(e).__name__) from None
    return feedparser.parse(response.content, response_headers={
        "content-location": response.url, "content-type": response.headers.get("content-type", "")})


def download_feed(show: Show, fetch=requests_fetch, parse=_default_parse, sleep=time.sleep) -> FeedResult:
    result = FeedResult()
    unreadable = f"{show.name}: could not read the feed"
    try:
        feed = parse(feed_url(show))
    except Exception as e:  # noqa: BLE001
        message = redact(e, show)
        print(f"  {unreadable}: {message}")
        result.failed.append(f"{unreadable} ({message})")
        return result
    reason = type(feed.get("bozo_exception")).__name__ if feed.get("bozo_exception") else None
    if "title" not in feed.feed or (feed.get("bozo") and not feed.entries):
        print(f"--- {unreadable}" + (f" ({reason})" if reason else ""))
        result.failed.append(unreadable)
        return result
    if feed.get("bozo"):  # e.g. a character-encoding or trailing-junk complaint; the content parsed fine
        print(f"--- {show.name}: feed reported {reason or 'a problem'}; reading it anyway")

    feed_title = result.feed_title = feed.feed.title
    folder = show_dir(show)
    archive = Archive(archive_path(show))
    cover = _fetch_cover(feed, folder, fetch, sleep, show)
    touched: list[Path] = []

    for ep in plan_episodes(feed):
        if ep.guid in archive:
            continue
        print(f"  New episode (track {ep.track}): '{ep.title}'")
        if not ep.url:
            print("    No audio URL (enclosure). Skipping.")
            continue
        year_dir = folder / ep.year
        final = year_dir / ep.filename
        if final.exists():  # fetched by the old task (or an earlier run): never overwrite it
            print(f"--- {show.name}: {ep.year}/{ep.filename} already on disk; recorded in the archive")
            archive.add(ep.guid)
            continue
        year_dir.mkdir(parents=True, exist_ok=True)
        part = year_dir / (ep.filename + ".part")
        label = f"{show.name}: {ep.year}/{ep.filename}"
        error = _fetch_with_retries(fetch, ep.url, part, sleep, show)
        if error is not None:
            result.failed.append(f"{label} ({error})")
            continue
        try:
            os.replace(part, final)
        except OSError as e:  # e.g. the file is held open: this episode fails, the rest go on
            message = _scrub(e, show, ep.url)
            print(f"    Could not move into place: {message}")
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            result.failed.append(f"{label} (could not move into place: {message})")
            continue
        try:
            tag_episode(final, _metadata(show, feed_title, ep), cover)
        except NotAudioError as e:
            message = _scrub(e, show, ep.url)
            print(f"    Not audio, removing: {message}")
            final.unlink(missing_ok=True)
            result.failed.append(f"{label} ({message})")
            continue
        except Exception as e:  # noqa: BLE001 - real audio we cannot tag: keep it, like V8
            print(f"--- WARNING: could not tag {ep.filename}: {_scrub(e, show, ep.url)}")
        archive.add(ep.guid)
        result.downloaded.append(f"{show.name}: {ep.year}/{ep.filename}")
        if year_dir not in touched:
            touched.append(year_dir)

    for year_dir in touched:
        cleanup_duplicates(year_dir)
    return result
