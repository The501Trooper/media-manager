"""Write episode tags: ID3 for MP3, MP4 atoms for M4A/AAC, easy tags for anything else."""

from __future__ import annotations

import codecs
from pathlib import Path

from mutagen import File, MutagenError
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TRCK
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover

class NotAudioError(ValueError):
    """The file is not audio at all (for example an HTML error page)."""


def _looks_like_text(path: Path) -> bool:
    """True when the first 512 bytes are markup or plain UTF-8 text (an error page, not audio)."""
    with open(path, "rb") as handle:
        head = handle.read(512)
    if head.startswith((b"ID3", b"\xff")) or b"\x00" in head:  # binary markers first
        return False
    if head.startswith(b"\xef\xbb\xbf"):
        head = head[3:]
    stripped = head.lstrip(b" \t\r\n")
    lowered = head.lower()
    if stripped.startswith(b"<") or b"<html" in lowered or b"<!doctype" in lowered:
        return True
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)  # tolerate a cut last char
    except UnicodeDecodeError:
        return False
    return True


_MIME = {".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}


def _mime(cover: Path) -> str:
    return _MIME.get(cover.suffix.lower(), "image/jpeg")


def tag_episode(path: Path, metadata: dict, cover: Path | None) -> None:
    """Tag `path`. Keys: title, artist, albumartist, album, year, date, genre, tracknumber.

    Raises NotAudioError only when the file is text/markup (e.g. an HTML error page): the caller
    should discard it. Any other exception means the file may be real audio we could not tag:
    the caller should keep it and warn.
    """
    path = Path(path)
    cover_bytes = Path(cover).read_bytes() if cover and Path(cover).exists() else None
    mime = _mime(Path(cover)) if cover else "image/jpeg"
    error = None
    try:
        audio = File(path)  # detect the format from the content, not the extension
    except MutagenError as e:
        audio, error = None, e
    if audio is None:
        if _looks_like_text(path):
            raise NotAudioError(f"{path.name} is not an audio file")
        raise ValueError(f"could not read {path.name} as audio" + (f": {error}" if error else ""))
    if isinstance(audio, MP3):
        _tag_mp3(path, metadata, cover_bytes, mime)
    elif isinstance(audio, MP4):
        _tag_mp4(path, metadata, cover_bytes, mime)
    else:
        _tag_easy(path, metadata)


def _tag_mp3(path: Path, md: dict, cover: bytes | None, mime: str) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    frames = {
        "TIT2": TIT2, "TPE1": TPE1, "TPE2": TPE2, "TALB": TALB, "TCON": TCON, "TRCK": TRCK, "TDRC": TDRC,
    }
    values = {
        "TIT2": md.get("title"), "TPE1": md.get("artist"), "TPE2": md.get("albumartist"),
        "TALB": md.get("album"), "TCON": md.get("genre", "Podcast"), "TRCK": md.get("tracknumber"),
        "TDRC": md.get("date") or md.get("year"),
    }
    for key, value in values.items():
        tags.delall(key)
        if value not in (None, ""):
            tags.add(frames[key](encoding=3, text=str(value)))
    if cover:  # without one, keep the cover already embedded (yt-dlp's thumbnail)
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=cover))
    tags.save(path, v2_version=3)


def _tag_mp4(path: Path, md: dict, cover: bytes | None, mime: str) -> None:
    audio = MP4(path)
    mapping = {
        "\xa9nam": md.get("title"), "\xa9ART": md.get("artist"), "aART": md.get("albumartist"),
        "\xa9alb": md.get("album"), "\xa9gen": md.get("genre", "Podcast"),
        "\xa9day": md.get("date") or md.get("year"),
    }
    for key, value in mapping.items():
        if value not in (None, ""):
            audio[key] = [str(value)]
    track = str(md.get("tracknumber") or "")
    if track.isdigit():
        audio["trkn"] = [(int(track), 0)]
    if cover:
        fmt = MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
        audio["covr"] = [MP4Cover(cover, imageformat=fmt)]
    audio.save()


def _tag_easy(path: Path, md: dict) -> None:
    audio = File(path, easy=True)
    if audio is None:
        raise ValueError(f"unsupported audio file: {path.name}")
    for key in ("title", "artist", "albumartist", "album", "genre", "date", "tracknumber"):
        value = md.get(key)
        if value not in (None, ""):
            audio[key] = str(value)
    audio.save()
