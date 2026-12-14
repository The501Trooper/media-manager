"""Audio shows downloaded with yt-dlp (Dimension 20): file each download into its album and tag it.

Follows moveDimension20 in podcast_downloader.py V8: `<NN> - <album> - <title>.<ext>` becomes
`<show dir>/<album>/<NN> - <title>.<ext>`. A show without an `album` setting (Music) is downloaded
straight into its library folder.
"""

from __future__ import annotations

import os
import re
import shutil
from datetime import date
from pathlib import Path

from ..download import videos
from ..download.videos import ShowResult
from ..shows import Show
from .feeds import show_dir, sanitize_title
from .tags import tag_episode

AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac", ".opus", ".ogg"}
AUDIO_ONLY = " [Audio Only]"
_NAME = re.compile(r"^(?P<track>\d+) - (?P<album>.+?) - (?P<title>.+)\.(?P<ext>\w+)$")
_FRAGMENT = re.compile(r"\.(f\d+|temp)\.", re.IGNORECASE)


def _is_finished_audio(path: Path) -> bool:
    name = path.name
    if not path.is_file() or name.startswith("."):
        return False
    if path.suffix.lower() not in AUDIO_EXTENSIONS:
        return False  # also drops .part, .ytdl
    return not _FRAGMENT.search(name)


def _move(src: Path, dest: Path) -> None:
    """Rename, or copy to a temp name, rename and delete the source when crossing drives."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dest)
        return
    except OSError:
        if dest.exists():
            raise
    temp = dest.with_name(dest.name + ".part")
    try:
        shutil.copy2(src, temp)
        os.rename(temp, dest)
    finally:
        if temp.exists():
            temp.unlink()
    src.unlink()


def _metadata(show: Show, title: str, album: str, track: str, today: date) -> dict:
    metadata = {
        "title": title, "artist": show.name, "albumartist": show.name, "album": album,
        "year": str(today.year), "date": today.strftime("%Y-%m-%d"), "genre": "Podcast",
        "tracknumber": track,
    }
    overrides = dict(show.settings.get("metadata") or {})
    metadata.update({k: str(v) for k, v in overrides.items()})
    if "artist" in overrides and "albumartist" not in overrides:
        metadata["albumartist"] = metadata["artist"]
    return metadata


def _file_one(show: Show, path: Path, today: date, result: ShowResult) -> None:
    match = _NAME.match(path.name.replace(AUDIO_ONLY, ""))
    if not match:
        print(f'--- WARNING: {path.name}: name not "NN - album - title"')
        return
    track, album, title, ext = (match["track"], match["album"].strip(), match["title"].strip(), match["ext"])
    root = show_dir(show)
    filename = f"{track} - {sanitize_title(title)}.{ext}"
    dest = root / sanitize_title(album) / filename
    if dest.exists():
        if dest.stat().st_size == path.stat().st_size:  # an earlier copy that was filed already
            try:
                path.unlink()
                print(f"--- WARNING: {path.name}: already filed as {dest.name}; deleted the staging copy")
            except OSError as e:
                print(f"--- WARNING: {path.name}: already filed as {dest.name}; could not delete the staging copy ({e})")
            return
        result.failed.append(f"{show.name}: {path.name}: destination exists")
        return
    try:
        _move(path, dest)
    except OSError as e:
        result.failed.append(f"{show.name}: {path.name}: could not move ({e})")
        return
    cover = root / "Cover Art" / f"{album}.jpg"
    try:
        tag_episode(dest, _metadata(show, title, album, track, today), cover if cover.exists() else None)
    except Exception as e:  # keep the filed file, it is yt-dlp output
        print(f"--- WARNING: could not tag {dest.name}: {e}")
    result.downloaded.append(filename)


def plain_out_dir(show: Show) -> Path:
    """Where a show without an `album` setting downloads: straight into its library folder."""
    return Path(show.library_path) / show.folder if show.folder else Path(show.library_path)


def download_audio_show(show: Show, staging: Path, download=videos.download_show, today: date | None = None) -> ShowResult:
    album = show.settings.get("album")
    if not album:
        return download(show, plain_out_dir(show))
    today = today or date.today()
    out_dir = Path(staging) / "_audio" / sanitize_title(show.name)
    downloaded = download(show, out_dir)
    result = ShowResult(failed=list(downloaded.failed), warnings=list(downloaded.warnings))
    if out_dir.is_dir():
        for path in sorted(out_dir.iterdir()):
            if _is_finished_audio(path):
                _file_one(show, path, today, result)
    return result
