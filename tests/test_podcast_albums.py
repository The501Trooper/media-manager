import shutil
import subprocess
from datetime import date

import pytest
from mutagen.id3 import ID3

from media_manager.download.videos import ShowResult
from media_manager.podcasts import albums
from media_manager.shows import Show

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
TODAY = date(2026, 11, 30)


def make_show(tmp_path, album="Toylight", folder=None, metadata=None):
    settings = {"metadata": metadata} if metadata else {}
    if album:
        settings["album"] = album
    return Show(
        media_type="audio", library="Podcasts", library_path=tmp_path / "lib", name="Dimension 20",
        folder=folder, source="dropout", downloader="ytdlp", urls=({"url": "https://x/y", "filename": None},),
        season=1, match=(), enabled=True, convert=False, encoders=("x265",), subs=False,
        settings=settings,
    )


@pytest.fixture(scope="session")
def sample_mp3(tmp_path_factory):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    path = tmp_path_factory.mktemp("audio") / "sample.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
         "-t", "1", "-q:a", "9", str(path)], check=True)
    return path


def fake_download(sample, names, failed=None):
    calls = []

    def download(show, out_dir, worker=None):
        calls.append(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copy(sample, out_dir / name)
        return ShowResult(downloaded=list(names), failed=list(failed or []))

    download.calls = calls
    return download


def run(show, tmp_path, download):
    return albums.download_audio_show(show, tmp_path / "staging", download=download, today=TODAY)


@needs_ffmpeg
def test_files_and_tags_with_cover(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    cover = tmp_path / "lib" / "Dimension 20" / "Cover Art" / "Toylight.jpg"
    cover.parent.mkdir(parents=True)
    cover.write_bytes(b"\xff\xd8\xff\xe0jpegdata")
    result = run(show, tmp_path, fake_download(sample_mp3, ["03 - Toylight - Hello, World.mp3"]))
    dest = tmp_path / "lib" / "Dimension 20" / "Toylight" / "03 - Hello, World.mp3"
    assert dest.exists()
    assert result.downloaded == ["03 - Hello, World.mp3"]
    assert result.failed == []
    tags = ID3(dest)
    assert str(tags["TIT2"]) == "Hello, World"
    assert str(tags["TPE1"]) == "Dimension 20"
    assert str(tags["TPE2"]) == "Dimension 20"
    assert str(tags["TALB"]) == "Toylight"
    assert str(tags["TRCK"]) == "03"
    assert str(tags["TDRC"]) == "2026-11-30"
    assert str(tags["TCON"]) == "Podcast"
    assert tags.getall("APIC")[0].data.endswith(b"jpegdata")
    assert not (tmp_path / "staging" / "_audio" / "Dimension 20" / "03 - Toylight - Hello, World.mp3").exists()


@needs_ffmpeg
def test_audio_only_marker_stripped(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    run(show, tmp_path, fake_download(sample_mp3, ["01 - Toylight - Intro [Audio Only].mp3"]))
    assert (tmp_path / "lib" / "Dimension 20" / "Toylight" / "01 - Intro.mp3").exists()


@needs_ffmpeg
def test_leftover_from_earlier_run_is_filed_in_its_own_album(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    staging = tmp_path / "staging" / "_audio" / "Dimension 20"
    staging.mkdir(parents=True)
    shutil.copy(sample_mp3, staging / "02 - Old Season - Leftover.mp3")
    result = run(show, tmp_path, fake_download(sample_mp3, []))
    assert (tmp_path / "lib" / "Dimension 20" / "Old Season" / "02 - Leftover.mp3").exists()
    assert result.downloaded == ["02 - Leftover.mp3"]


@needs_ffmpeg
def test_existing_destination_is_failure_and_file_stays(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    dest = tmp_path / "lib" / "Dimension 20" / "Toylight" / "03 - Hi.mp3"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"original")
    name = "03 - Toylight - Hi.mp3"
    result = run(show, tmp_path, fake_download(sample_mp3, [name]))
    assert dest.read_bytes() == b"original"
    assert (tmp_path / "staging" / "_audio" / "Dimension 20" / name).exists()
    assert result.downloaded == []
    assert result.failed == [f"Dimension 20: {name}: destination exists"]


@needs_ffmpeg
def test_same_size_destination_deletes_staging_copy_with_warning(tmp_path, sample_mp3, capsys):
    show = make_show(tmp_path)
    dest = tmp_path / "lib" / "Dimension 20" / "Toylight" / "03 - Hi.mp3"
    dest.parent.mkdir(parents=True)
    shutil.copy(sample_mp3, dest)
    before = dest.read_bytes()
    name = "03 - Toylight - Hi.mp3"
    result = run(show, tmp_path, fake_download(sample_mp3, [name]))
    assert not (tmp_path / "staging" / "_audio" / "Dimension 20" / name).exists()
    assert dest.read_bytes() == before
    assert result.failed == [] and result.downloaded == []
    assert "WARNING" in capsys.readouterr().out


@needs_ffmpeg
def test_same_size_destination_with_undeletable_staging_copy_only_warns(tmp_path, sample_mp3, monkeypatch, capsys):
    show = make_show(tmp_path)
    dest = tmp_path / "lib" / "Dimension 20" / "Toylight" / "03 - Hi.mp3"
    dest.parent.mkdir(parents=True)
    shutil.copy(sample_mp3, dest)
    monkeypatch.setattr(albums.Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError("in use")))
    result = run(show, tmp_path, fake_download(sample_mp3, ["03 - Toylight - Hi.mp3"]))
    assert result.failed == [] and result.downloaded == []
    assert "could not delete the staging copy" in capsys.readouterr().out


@needs_ffmpeg
def test_unmatched_name_stays_with_warning(tmp_path, sample_mp3, capsys):
    show = make_show(tmp_path)
    result = run(show, tmp_path, fake_download(sample_mp3, ["random.mp3", "x.mp3.part", ".hidden.mp3"]))
    out = capsys.readouterr().out
    assert '--- WARNING: random.mp3: name not "NN - album - title"' in out
    assert "x.mp3.part" not in out and ".hidden.mp3" not in out
    assert (tmp_path / "staging" / "_audio" / "Dimension 20" / "random.mp3").exists()
    assert result.downloaded == [] and result.failed == []


@needs_ffmpeg
def test_download_failures_are_passed_through(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    result = run(show, tmp_path, fake_download(sample_mp3, [], failed=["Dimension 20: boom"]))
    assert result.failed == ["Dimension 20: boom"]


def test_tag_error_keeps_file_and_counts_downloaded(tmp_path, capsys):
    show = make_show(tmp_path)

    def download(show, out_dir, worker=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "04 - Toylight - Bad.mp3").write_text("<html>nope</html>")
        return ShowResult()

    result = run(show, tmp_path, download)
    assert (tmp_path / "lib" / "Dimension 20" / "Toylight" / "04 - Bad.mp3").exists()
    assert result.downloaded == ["04 - Bad.mp3"]
    assert "--- WARNING: could not tag" in capsys.readouterr().out


@needs_ffmpeg
def test_metadata_override(tmp_path, sample_mp3):
    show = make_show(tmp_path, metadata={"artist": "Dropout", "genre": "Comedy"})
    run(show, tmp_path, fake_download(sample_mp3, ["01 - Toylight - A.mp3"]))
    tags = ID3(tmp_path / "lib" / "Dimension 20" / "Toylight" / "01 - A.mp3")
    assert str(tags["TPE1"]) == "Dropout"
    assert str(tags["TPE2"]) == "Dropout"
    assert str(tags["TCON"]) == "Comedy"


def test_show_without_album_downloads_into_library_folder(tmp_path):
    show = make_show(tmp_path, album=None, folder="Music Sub")
    seen = []

    def download(show, out_dir, worker=None):
        seen.append((out_dir, worker))
        return ShowResult(downloaded=["a.mp3"])

    result = albums.download_audio_show(show, tmp_path / "staging", download=download, today=TODAY)
    assert seen == [(tmp_path / "lib" / "Music Sub", None)]
    assert result.downloaded == ["a.mp3"]
    assert not (tmp_path / "staging").exists()


def test_show_without_album_or_folder_uses_library_path(tmp_path):
    show = make_show(tmp_path, album=None)
    seen = []
    albums.download_audio_show(show, tmp_path / "s", download=lambda s, d, worker=None: seen.append(d) or ShowResult())
    assert seen == [tmp_path / "lib"]
