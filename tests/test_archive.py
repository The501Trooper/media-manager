from pathlib import Path

from media_manager import archive, lock, paths
from media_manager.archive import Archive, archive_path
from media_manager.shows import Show


def make_show(library, name, media_type="video"):
    return Show(
        media_type=media_type, library=library, library_path=Path("X:/lib"), name=name,
        folder=None, source="", downloader="ytdlp", urls=(), season=1, match=(),
        enabled=True, convert=True, encoders=("x265",), subs=False, settings={},
    )


def test_archive_path_layout():
    assert archive_path(make_show("TV Shows", "Um, Actually...")) == (
        paths.ARCHIVES / "TV Shows" / "Um, Actually.txt")
    assert archive_path(make_show("YouTube", "／noclip")) == (
        paths.ARCHIVES / "YouTube" / "／noclip.txt")
    assert archive.OTHER_ARCHIVE == paths.ARCHIVES / "_other.txt"


def test_fold_matches_ansi_written_lines(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("Boo!? [Nj-5V1mJeRg].mp4\n", encoding="utf-8")
    assert Archive(path).has_name("Boo!？ [Nj-5V1mJeRg].mp4")
    path.write_text("Boo!？ [Nj-5V1mJeRg].mp4\n", encoding="utf-8")
    assert Archive(path).has_name("Boo!? [Nj-5V1mJeRg].mp4")


def test_add_is_append_only_and_deduplicated(tmp_path):
    path = tmp_path / "sub" / "a.txt"
    arc = Archive(path)
    arc.add("youtube abc")
    arc.add("youtube abc")
    arc.add("youtube def")
    assert path.read_bytes() == b"youtube abc\nyoutube def\n"
    assert "youtube def" in arc
    assert Archive(path).has_name("youtube abc")


def test_add_after_missing_trailing_newline(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"youtube abc")
    Archive(path).add("youtube def")
    fresh = Archive(path)
    assert "youtube abc" in fresh
    assert "youtube def" in fresh


def test_merge_counts_new_lines(tmp_path):
    path = tmp_path / "a.txt"
    arc = Archive(path)
    arc.add("one")
    assert arc.merge(["one", "two", "three", "two"]) == 2
    assert path.read_text(encoding="utf-8").splitlines() == ["one", "two", "three"]
    assert "three" in arc


def test_add_waits_for_the_write_lock(tmp_path):
    import threading

    arc = Archive(tmp_path / "a.txt")
    done = threading.Event()
    thread = threading.Thread(target=lambda: (arc.add("one"), done.set()))
    with archive._WRITE_LOCK:
        thread.start()
        assert not done.wait(0.3)
    assert done.wait(5)
    thread.join()
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "one\n"


def test_concurrent_adds_all_land_once(tmp_path):
    import threading

    path = tmp_path / "a.txt"
    arcs = [Archive(path) for _ in range(4)]
    threads = [threading.Thread(target=lambda a=a, n=n: [a.add(f"line {n}-{i}") for i in range(25)])
               for n, a in enumerate(arcs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 100


def test_reads_ytdlp_lines(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("youtube abc\n", encoding="utf-8")
    arc = Archive(path)
    assert "youtube abc" in arc
    assert "youtube xyz" not in arc


def test_add_does_not_duplicate_a_line_another_process_appended(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path)
    path = tmp_path / "TV" / "Show.txt"
    a = Archive(path)
    a.has_name("warm")  # loads (empty) cache
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Show - S01E01.mkv\n", encoding="utf-8")  # the other machine
    a.add("Show - S01E01.mkv")
    assert path.read_text(encoding="utf-8") == "Show - S01E01.mkv\n"


def test_add_waits_for_the_write_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path)
    held = lock.acquire(tmp_path / ".write.lock")
    calls = []
    monkeypatch.setattr(archive.lock, "acquire_wait",
                        lambda p, **kw: calls.append(p) or lock.acquire(tmp_path / "other.lock"))
    Archive(tmp_path / "S.txt").add("line")
    lock.release(held)
    assert calls == [tmp_path / ".write.lock"]


def test_add_raises_when_the_write_lock_stays_busy(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path)
    monkeypatch.setattr(archive.lock, "acquire_wait", lambda p, **kw: None)
    with pytest.raises(OSError):
        Archive(tmp_path / "S.txt").add("line")
