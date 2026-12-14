import shutil
import subprocess

import pytest
from mutagen.id3 import ID3

from media_manager.podcasts.tags import _looks_like_text as looks_like_text
from media_manager.podcasts.tags import tag_episode

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

META = {
    "title": "Pilot", "artist": "The Show", "albumartist": "The Show", "album": "2024",
    "year": "2024", "date": "2024-03-05", "genre": "Podcast", "tracknumber": "03",
}


def make_mp3(path):
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
         "-t", "1", "-q:a", "9", str(path)], check=True)
    return path


def _text(tmp_path, data):
    p = tmp_path / "x.bin"
    p.write_bytes(data)
    return looks_like_text(p)


def test_looks_like_text_cases(tmp_path):
    assert _text(tmp_path, b"<html><body>Not found</body></html>")
    assert _text(tmp_path, b"\xef\xbb\xbf \r\n<!DOCTYPE html><html></html>")
    assert _text(tmp_path, "Just some plain text, café.".encode("utf-8"))
    assert not _text(tmp_path, b"ID3\x03\x00\x00\x00\x00\x00\x10<html>show notes</html>" + b"\xff\xfb" * 100)
    assert not _text(tmp_path, b"abc\x00def")
    assert not _text(tmp_path, b"\xff\xfb\x90\x00" + b"<html>")
    # a 3-byte UTF-8 character cut after 2 bytes at the 512-byte boundary
    assert _text(tmp_path, b"a" * 510 + "€".encode("utf-8") + b"tail")


def test_tags_written_with_single_cover(tmp_path):
    mp3 = make_mp3(tmp_path / "a.mp3")
    cover = tmp_path / "folder.jpg"
    cover.write_bytes(b"\xff\xd8fakejpeg")
    tag_episode(mp3, dict(META), cover)
    tags = ID3(mp3)
    assert str(tags["TIT2"]) == "Pilot"
    assert str(tags["TPE1"]) == "The Show"
    assert str(tags["TPE2"]) == "The Show"
    assert str(tags["TALB"]) == "2024"
    assert str(tags["TCON"]) == "Podcast"
    assert str(tags["TRCK"]) == "03"
    assert str(tags["TDRC"]) == "2024-03-05"
    apics = tags.getall("APIC")
    assert len(apics) == 1
    assert apics[0].data == b"\xff\xd8fakejpeg"
    assert apics[0].type == 3


def test_no_cover_means_no_apic(tmp_path):
    mp3 = make_mp3(tmp_path / "a.mp3")
    tag_episode(mp3, dict(META), None)
    assert ID3(mp3).getall("APIC") == []


def test_no_cover_keeps_embedded_mp3_picture(tmp_path):
    from mutagen.id3 import APIC
    mp3 = make_mp3(tmp_path / "a.mp3")
    tags = ID3()
    tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=b"thumb"))
    tags.save(mp3)
    tag_episode(mp3, dict(META), None)
    apics = ID3(mp3).getall("APIC")
    assert len(apics) == 1 and apics[0].data == b"thumb"
    assert str(ID3(mp3)["TIT2"]) == "Pilot"


def test_no_cover_keeps_embedded_mp4_picture(tmp_path):
    from mutagen.mp4 import MP4, MP4Cover
    m4a = tmp_path / "a.m4a"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                    "-t", "1", "-c:a", "aac", str(m4a)], check=True)
    audio = MP4(m4a)
    audio["covr"] = [MP4Cover(b"thumb", imageformat=MP4Cover.FORMAT_JPEG)]
    audio.save()
    tag_episode(m4a, dict(META), None)
    assert [bytes(c) for c in MP4(m4a)["covr"]] == [b"thumb"]


def test_retagging_replaces_cover(tmp_path):
    mp3 = make_mp3(tmp_path / "a.mp3")
    cover = tmp_path / "folder.png"
    cover.write_bytes(b"\x89PNGdata")
    tag_episode(mp3, dict(META), cover)
    tag_episode(mp3, dict(META), cover)
    apics = ID3(mp3).getall("APIC")
    assert len(apics) == 1 and apics[0].mime == "image/png"
