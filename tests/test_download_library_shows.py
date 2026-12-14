import os
from datetime import datetime
from pathlib import Path

import pytest

from media_manager import paths, shows
from media_manager.archive import Archive, archive_path
from media_manager.convert import routing
from media_manager.download import library_shows
from media_manager.download.ytdlp import DownloadResult

NOW = datetime(2026, 9, 13, 12, 0, 0)
A, B = "aaaaaaaaaaa", "bbbbbbbbbbb"


@pytest.fixture(autouse=True)
def archives(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path / "archives")


def make_show(tmp_path, convert=True, urls=None):
    urls = urls or ({"url": f"https://www.youtube.com/watch?v={A}", "filename": None},)
    return shows.Show(
        media_type="video", library="YouTube", library_path=tmp_path / "lib", name="Linus", folder=None,
        source="", downloader="youtube_library", urls=tuple(urls), season=1, match=("Linus",), enabled=True,
        convert=convert, encoders=("x265",), subs=False, settings={})


class FakeWorker:
    def __init__(self):
        self.calls = []

    def submit(self, src, action=None):
        self.calls.append((Path(src), action))


def fake_download(log=None, statuses=None):
    statuses = statuses or {}

    def download(video_id, staging_dir, max_height):
        if log is not None:
            log.append(video_id)
        status, reason = statuses.get(video_id, ("downloaded", None))
        if status != "downloaded":
            return DownloadResult(status, reason=reason)
        os.makedirs(staging_dir, exist_ok=True)
        video = os.path.join(staging_dir, video_id + ".mp4")
        thumb = os.path.join(staging_dir, video_id + ".jpg")
        for p in (video, thumb):
            with open(p, "w") as f:
                f.write("x")
        info = {"id": video_id, "title": "Hello", "upload_date": "20260913", "channel": "TechLinked",
                "channel_id": "UC1", "description": "D", "duration": 5, "timestamp": 1789300000}
        return DownloadResult("downloaded", info=info, video_file=video, thumbnail_file=thumb)
    return download


def no_expand(url):
    raise AssertionError(f"unexpected expand {url}")


def run(show, tmp_path, worker=None, state=None, **kw):
    kw.setdefault("expand", no_expand)
    kw.setdefault("download", fake_download())
    return library_shows.download_library_show(
        show, tmp_path / "staging", worker or FakeWorker(), 1080, state if state is not None else {"videos": {}},
        now=NOW, **kw)


def test_skips_archived_ids(tmp_path):
    show = make_show(tmp_path)
    Archive(archive_path(show)).add(f"youtube {A}")
    log = []
    result = run(show, tmp_path, download=fake_download(log))
    assert log == []
    assert result.downloaded == [] and result.failed == []


def test_downloaded_video_goes_to_worker_with_its_library_target(tmp_path):
    show = make_show(tmp_path)
    worker, state = FakeWorker(), {"videos": {}}
    result = run(show, tmp_path, worker, state)
    assert len(worker.calls) == 1
    src, action = worker.calls[0]
    assert src.parent == tmp_path / "staging" and src.exists()
    assert result.downloaded == [src.name]
    season = show.library_path / "TechLinked" / "Season 2026"
    assert action == routing.Action("encode", src, season / routing.output_name(src.name),
                                    archive_path(show), show, action.reason)
    assert list(season.glob("*.nfo"))
    assert f"youtube {A}" in Archive(archive_path(show))


def test_convert_false_places_in_library(tmp_path):
    show = make_show(tmp_path, convert=False)
    worker = FakeWorker()
    result = run(show, tmp_path, worker)
    assert worker.calls == []
    season = show.library_path / "TechLinked" / "Season 2026"
    assert [p.name for p in season.glob("*.mp4")] == result.downloaded
    assert f"youtube {A}" in Archive(archive_path(show))


def test_no_worker_leaves_video_in_staging(tmp_path):
    show = make_show(tmp_path)
    result = library_shows.download_library_show(
        show, tmp_path / "staging", None, 1080, {"videos": {}}, now=NOW, expand=no_expand, download=fake_download())
    assert [p.name for p in (tmp_path / "staging").glob("*.mp4")] == result.downloaded
    assert f"youtube {A}" in Archive(archive_path(show))


def test_blocked_and_failed_are_failures(tmp_path):
    show = make_show(tmp_path, urls=({"url": A, "filename": None}, {"url": B, "filename": None}))
    result = run(show, tmp_path, download=fake_download(statuses={A: ("failed", "boom"), B: ("blocked", "bot")}))
    assert result.failed == [f"Linus: {A} failed: boom", f"Linus: {B} blocked: bot"]
    assert not archive_path(show).exists()


def test_skipped_is_not_failure(tmp_path, capsys):
    show = make_show(tmp_path)
    result = run(show, tmp_path, download=fake_download(statuses={A: ("skipped", "members-only")}))
    assert result.failed == [] and result.downloaded == []
    assert "members-only" in capsys.readouterr().out
    assert not archive_path(show).exists()


def test_place_error_is_failure_and_not_archived(tmp_path, monkeypatch):
    show = make_show(tmp_path)

    def boom(*a, **k):
        raise ValueError("no upload date")
    monkeypatch.setattr(library_shows.plex_sync, "place_video", boom)
    result = run(show, tmp_path)
    assert result.failed == [f"Linus: {A} failed placing: no upload date"]
    assert not archive_path(show).exists()


def test_info_id_differing_from_requested_id_is_used_for_state_lookup(tmp_path):
    show = make_show(tmp_path)
    inner = fake_download()

    def download(video_id, staging_dir, max_height):
        got = inner(video_id, staging_dir, max_height)
        got.info["id"] = "zzzzzzzzzzz"
        return got

    worker, state = FakeWorker(), {"videos": {}}
    result = run(show, tmp_path, worker, state, download=download)
    assert result.failed == [] and list(state["videos"]) == ["zzzzzzzzzzz"]
    assert len(worker.calls) == 1 and worker.calls[0][1].dest.parent.name == "Season 2026"


def test_state_lookup_error_is_a_failure_not_a_crash(tmp_path, monkeypatch):
    show = make_show(tmp_path, urls=({"url": A, "filename": None}, {"url": B, "filename": None}))
    real = library_shows.plex_sync.place_video

    def place(got, state, *args):
        path = real(got, state, *args)
        if got.info["id"] == A:
            state["videos"].clear()  # place_video recorded nothing for this one
        return path

    monkeypatch.setattr(library_shows.plex_sync, "place_video", place)
    worker = FakeWorker()
    result = run(show, tmp_path, worker)
    assert len(result.failed) == 1 and A in result.failed[0]
    assert len(worker.calls) == 1 and B in worker.calls[0][0].name


def test_playlist_url_expanded(tmp_path):
    urls = ({"url": "https://www.youtube.com/playlist?list=PLx", "filename": None},
            {"url": f"https://www.youtube.com/watch?v={B}", "filename": None})
    show = make_show(tmp_path, urls=urls)
    expanded, log = [], []

    def expand(url):
        expanded.append(url)
        return [A]
    run(show, tmp_path, expand=expand, download=fake_download(log))
    assert expanded == ["https://www.youtube.com/playlist?list=PLx"]
    assert log == [A, B]


def test_finish_library_fetches_art_per_root(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(library_shows.plex_sync, "ensure_channel_assets",
                        lambda state, root, summary: calls.append((state, root)))
    state = {"videos": {}}
    library_shows.finish_library(state, {tmp_path / "r1", tmp_path / "r2"})
    assert sorted(root for _, root in calls) == sorted([str(tmp_path / "r1"), str(tmp_path / "r2")])


def test_simulate_counts_unarchived_and_writes_nothing(tmp_path, capsys):
    show = make_show(tmp_path, urls=({"url": "https://www.youtube.com/playlist?list=PLx", "filename": None},))
    path = archive_path(show)
    path.parent.mkdir(parents=True)
    path.write_text(f"youtube {A}\n", encoding="utf-8")
    before = path.read_text(encoding="utf-8")
    result = library_shows.simulate_library_show(show, expand=lambda url: [A, B, "ccccccccccc"])
    assert "Linus: 2 new of 3 listed" in capsys.readouterr().out
    assert len(result.downloaded) == 2 and result.failed == []
    assert path.read_text(encoding="utf-8") == before
    assert not (tmp_path / "lib").exists()
