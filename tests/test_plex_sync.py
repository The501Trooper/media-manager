import json
import os
from datetime import datetime

import pytest

from media_manager.plex import client as plex_client
from media_manager.plex import state as plex_state
from media_manager.plex import sync as plex_sync
from media_manager.plex import recycle as recycle_cleanup
from media_manager.download import ytdlp as ytdlp_download
from media_manager.download.ytdlp import DownloadResult

NOW = datetime(2026, 9, 13, 12, 0, 0)


def base_config(root, **overrides):
    config = {**plex_sync.DEFAULTS, "server_url": "http://plex", "token": "t", "library_section_id": 10, "library_root": str(root)}
    config.update(overrides)
    return config


def info(video_id, title="Hello?", upload_date="20260913", channel="TechLinked"):
    return {"id": video_id, "title": title, "upload_date": upload_date, "channel": channel,
            "channel_id": "UC1", "description": "Desc", "duration": 540, "timestamp": 1789300000}


def stage(staging, video_id, ext=".mp4"):
    for suffix in (ext, ".jpg", ".info.json"):
        with open(os.path.join(staging, video_id + suffix), "w") as f:
            f.write(suffix)
    return DownloadResult("downloaded", info=info(video_id), video_file=os.path.join(staging, video_id + ext),
                          thumbnail_file=os.path.join(staging, video_id + ".jpg"))


# --- config -------------------------------------------------------------

def write_settings(tmp_path, plex):
    path = tmp_path / "settings.yaml"
    path.write_text(json.dumps({"plex": plex}), encoding="utf-8")  # JSON is valid YAML
    return str(path)


def test_load_config_missing(tmp_path):
    with pytest.raises(plex_sync.ConfigError, match="not found"):
        plex_sync.load_config(str(tmp_path / "nope.yaml"))


def test_load_config_invalid_yaml(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("plex: [", encoding="utf-8")
    with pytest.raises(plex_sync.ConfigError, match="not valid YAML"):
        plex_sync.load_config(str(path))


def test_load_config_no_plex_section(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("youtube: {target_playlist_id: PLx}\n", encoding="utf-8")
    with pytest.raises(plex_sync.ConfigError, match="no plex section"):
        plex_sync.load_config(str(path))


def test_load_config_missing_token(tmp_path):
    path = write_settings(tmp_path, {"server_url": "x", "library_section_id": 10, "library_root": r"M:\YouTube"})
    with pytest.raises(plex_sync.ConfigError, match="token"):
        plex_sync.load_config(path)


def test_load_config_unknown_key(tmp_path):
    path = write_settings(tmp_path, {"server_url": "x", "token": "t", "library_section_id": 10,
                                     "library_root": r"M:\YouTube", "max_hieght": 720})
    with pytest.raises(plex_sync.ConfigError, match="max_hieght"):
        plex_sync.load_config(path)


def test_load_config_defaults(tmp_path):
    path = write_settings(tmp_path, {"server_url": "x", "token": "t", "library_section_id": 10,
                                     "library_root": r"M:\YouTube", "max_height": 720})
    config = plex_sync.load_config(path)
    assert config["max_height"] == 720
    assert config["playlist_name"] == "YouTube Queue"
    assert config["recycle_label"] == "Recycle"
    assert config["max_downloads_per_run"] is None


def test_summary_text():
    summary = plex_sync.Summary(downloaded=2, failed=1, recycled=1, deleted=2,
                                bytes_freed=int(2.5 * 1024 ** 3), playlist_changes=3)
    summary.skipped.update({"upcoming": 1, "members_only": 2})
    summary.warnings.append("Plex update failed: boom")
    assert summary.text() == (
        "Plex: 2 downloaded, 3 skipped (members_only: 2, upcoming: 1), 1 failing, 1 recycled, "
        "0 restored, 2 deleted (2.5 GB freed), 3 playlist changes. Warnings: Plex update failed: boom"
    )


# --- library preparation and placement ---------------------------------------

def test_prepare_library(tmp_path):
    staging = plex_sync.prepare_library(str(tmp_path))
    assert staging == os.path.join(str(tmp_path), ".staging")
    assert (tmp_path / ".plexignore").read_text(encoding="utf-8") == ".staging/*\n"
    (tmp_path / ".staging" / "leftover.part").write_text("x")
    (tmp_path / ".plexignore").write_text("custom\n", encoding="utf-8")
    plex_sync.prepare_library(str(tmp_path))
    assert os.listdir(staging) == []
    assert (tmp_path / ".plexignore").read_text(encoding="utf-8") == "custom\n"


def test_place_video(tmp_path):
    staging = plex_sync.prepare_library(str(tmp_path))
    state = plex_state.load_state(str(tmp_path / "state.json"))
    path = plex_sync.place_video(stage(staging, "aaaaaaaaaaa"), state, str(tmp_path), NOW)

    season_dir = tmp_path / "TechLinked" / "Season 2026"
    base = "TechLinked - S2026E091301 - 2026-09-13 - Hello？ [aaaaaaaaaaa]"
    assert path == str(season_dir / (base + ".mp4"))
    assert (season_dir / (base + ".mp4")).exists()
    assert (season_dir / (base + ".jpg")).exists()
    nfo_text = (season_dir / (base + ".nfo")).read_text(encoding="utf-8")
    assert "<title>Hello?</title>" in nfo_text
    assert os.listdir(staging) == []

    entry = state["videos"]["aaaaaaaaaaa"]
    assert entry["status"] == plex_state.ACTIVE
    assert entry["folder"] == "TechLinked" and entry["episode"] == 91301
    assert entry["video_path"] == os.path.join("TechLinked", "Season 2026", base + ".mp4")


def test_place_video_into_convert_dir(tmp_path):
    library = tmp_path / "library"
    staging = plex_sync.prepare_library(str(library))
    convert_dir = tmp_path / "To-Do"
    state = {"version": 1, "videos": {}}
    path = plex_sync.place_video(stage(staging, "aaaaaaaaaaa"), state, str(library), NOW, video_dir=str(convert_dir))

    season_dir = library / "TechLinked" / "Season 2026"
    base = "TechLinked - S2026E091301 - 2026-09-13 - Hello？ [aaaaaaaaaaa]"
    assert path == str(convert_dir / (base + ".mp4"))
    assert os.listdir(convert_dir) == [base + ".mp4"]
    assert sorted(os.listdir(season_dir)) == [base + ".jpg", base + ".nfo"]
    assert os.listdir(staging) == []
    assert state["videos"]["aaaaaaaaaaa"]["video_path"] == os.path.join("TechLinked", "Season 2026", base + ".mp4")


def test_place_video_into_convert_dir_keeps_episode_number_taken(tmp_path):
    """The video is away being converted, but its NFO must still reserve the episode."""
    library = tmp_path / "library"
    staging = plex_sync.prepare_library(str(library))
    convert_dir = str(tmp_path / "To-Do")
    first = plex_sync.place_video(stage(staging, "aaaaaaaaaaa"), {"version": 1, "videos": {}}, str(library), NOW, video_dir=convert_dir)
    second = plex_sync.place_video(stage(staging, "bbbbbbbbbbb"), {"version": 1, "videos": {}}, str(library), NOW, video_dir=convert_dir)
    assert "S2026E091301" in first and "S2026E091302" in second


def test_place_video_into_convert_dir_never_shows_a_partial_video(tmp_path, monkeypatch):
    """A scheduled converter watches the folder, so the video must appear there only complete."""
    library = tmp_path / "library"
    staging = plex_sync.prepare_library(str(library))
    destinations = []
    real_move = plex_sync.shutil.move
    monkeypatch.setattr(plex_sync.shutil, "move", lambda src, dst: destinations.append(dst) or real_move(src, dst))
    plex_sync.place_video(stage(staging, "aaaaaaaaaaa"), {"version": 1, "videos": {}}, str(library), NOW,
                          video_dir=str(tmp_path / "To-Do"))
    video_moves = [d for d in destinations if str(tmp_path / "To-Do") in d]
    assert len(video_moves) == 1 and video_moves[0].endswith(".mp4.partial")


def test_place_video_writes_metadata_before_the_video_lands(tmp_path, monkeypatch):
    """Plex has FSEventLibraryPartialScanEnabled, so it scans the moment the video file
    appears. Every metadata file must already be on disk by then, or Plex invents a show
    identity from the filename and later splits into a duplicate show."""
    staging = plex_sync.prepare_library(str(tmp_path))
    seen = {}
    real_move = plex_sync.shutil.move

    def watched_move(src, dst):
        if dst.lower().endswith((".mp4", ".mkv", ".webm")):
            season_dir = os.path.dirname(dst)
            base = os.path.splitext(dst)[0]
            seen["episode_nfo"] = os.path.exists(base + ".nfo")
            seen["thumbnail"] = os.path.exists(base + ".jpg")
            seen["tvshow_nfo"] = os.path.exists(os.path.join(os.path.dirname(season_dir), "tvshow.nfo"))
        return real_move(src, dst)

    monkeypatch.setattr(plex_sync.shutil, "move", watched_move)
    plex_sync.place_video(stage(staging, "aaaaaaaaaaa"), {"version": 1, "videos": {}}, str(tmp_path), NOW)
    assert seen == {"episode_nfo": True, "thumbnail": True, "tvshow_nfo": True}


def test_place_video_show_nfo_carries_channel_id(tmp_path):
    staging = plex_sync.prepare_library(str(tmp_path))
    plex_sync.place_video(stage(staging, "aaaaaaaaaaa"), {"version": 1, "videos": {}}, str(tmp_path), NOW)
    text = (tmp_path / "TechLinked" / "tvshow.nfo").read_text(encoding="utf-8")
    assert '<uniqueid type="youtube" default="true">UC1</uniqueid>' in text


def test_ensure_channel_assets_keeps_existing_uniqueid(tmp_path, monkeypatch):
    """Rewriting tvshow.nfo with a different uniqueid changes the show's identity and
    makes Plex create a second show, so an existing id must never be replaced."""
    show_dir = tmp_path / "TechLinked"
    show_dir.mkdir()
    nfo_mod = plex_sync.nfo
    (show_dir / "tvshow.nfo").write_text(
        nfo_mod.tvshow_nfo(channel="TechLinked", description=None, channel_id="UC_ORIGINAL"), encoding="utf-8")
    monkeypatch.setattr(ytdlp_download, "fetch_channel_info", lambda url: ("Tech news", None))
    state = {"version": 1, "videos": {"aaaaaaaaaaa": {
        "status": "active", "folder": "TechLinked", "channel": "TechLinked", "channel_id": "UC_DIFFERENT"}}}
    plex_sync.ensure_channel_assets(state, str(tmp_path), plex_sync.Summary())
    text = (show_dir / "tvshow.nfo").read_text(encoding="utf-8")
    assert "UC_ORIGINAL" in text and "UC_DIFFERENT" not in text
    assert "<plot>Tech news</plot>" in text


def test_place_video_counters_use_state_and_disk(tmp_path):
    staging = plex_sync.prepare_library(str(tmp_path))
    season_dir = tmp_path / "TechLinked" / "Season 2026"
    season_dir.mkdir(parents=True)
    (season_dir / "TechLinked - S2026E091301 - 2026-09-13 - Manual [zzzzzzzzzzz].mp4").write_text("x")
    state = plex_state.load_state(str(tmp_path / "state.json"))
    first = plex_sync.place_video(stage(staging, "aaaaaaaaaaa"), state, str(tmp_path), NOW)
    second = plex_sync.place_video(stage(staging, "bbbbbbbbbbb"), state, str(tmp_path), NOW)
    assert "S2026E091302" in first
    assert "S2026E091303" in second


def test_place_video_without_date_raises(tmp_path):
    staging = plex_sync.prepare_library(str(tmp_path))
    result = stage(staging, "aaaaaaaaaaa")
    result.info = {"id": "aaaaaaaaaaa", "title": "x", "channel": "C"}
    with pytest.raises(ValueError, match="no upload date"):
        plex_sync.place_video(result, {"version": 1, "videos": {}}, str(tmp_path), NOW)


# --- downloads ------------------------------------------------------------

def test_download_pending(tmp_path, monkeypatch):
    root = str(tmp_path)
    staging = plex_sync.prepare_library(root)
    state = {"version": 1, "videos": {"ccccccccccc": {"status": "failed", "reason": "error: x", "fail_count": 2}}}
    outcomes = {
        "aaaaaaaaaaa": lambda: stage(staging, "aaaaaaaaaaa"),
        "bbbbbbbbbbb": lambda: DownloadResult("skipped", reason="members_only"),
        "ccccccccccc": lambda: DownloadResult("failed", reason="HTTP 403"),
        "ddddddddddd": lambda: DownloadResult("failed", reason="never reached"),
    }
    calls = []
    monkeypatch.setattr(ytdlp_download, "download_video", lambda vid, st, h: calls.append((vid, st, h)) or outcomes[vid]())
    saves = []
    summary = plex_sync.Summary()
    config = base_config(root, max_downloads_per_run=3, max_height=720)
    placed = plex_sync.download_pending(state, list(outcomes), config, staging, summary, NOW, saves.append)

    assert placed == ["aaaaaaaaaaa"]
    assert [c[0] for c in calls] == ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    assert calls[0][1:] == (staging, 720)
    assert len(saves) == 3
    assert summary.downloaded == 1 and summary.skipped == {"members_only": 1}
    assert summary.repeated_failures == [("ccccccccccc", "HTTP 403")]
    assert state["videos"]["bbbbbbbbbbb"]["status"] == "skipped"
    assert state["videos"]["ccccccccccc"]["fail_count"] == 3


def test_download_pending_placement_error_is_failure(tmp_path, monkeypatch):
    root = str(tmp_path)
    staging = plex_sync.prepare_library(root)
    bad = DownloadResult("downloaded", info={"id": "aaaaaaaaaaa", "channel": "C"}, video_file=os.path.join(staging, "aaaaaaaaaaa.mp4"))
    monkeypatch.setattr(ytdlp_download, "download_video", lambda vid, st, h: bad)
    state = {"version": 1, "videos": {}}
    summary = plex_sync.Summary()
    assert plex_sync.download_pending(state, ["aaaaaaaaaaa"], base_config(root), staging, summary, NOW, lambda s: None) == []
    assert state["videos"]["aaaaaaaaaaa"]["status"] == "failed"
    assert "no upload date" in state["videos"]["aaaaaaaaaaa"]["reason"]


def test_download_pending_stops_when_youtube_blocks(tmp_path, monkeypatch):
    """A bot check blocks every video alike: stop at the first one and keep the
    videos pending, instead of counting a failure against each of them."""
    root = str(tmp_path)
    staging = plex_sync.prepare_library(root)
    calls = []
    blocked = DownloadResult("blocked", reason="cookies.txt has expired")
    monkeypatch.setattr(ytdlp_download, "download_video", lambda vid, st, h: calls.append(vid) or blocked)
    state = {"version": 1, "videos": {}}
    summary = plex_sync.Summary()
    plex_sync.download_pending(state, ["aaaaaaaaaaa", "bbbbbbbbbbb"], base_config(root), staging, summary, NOW, lambda s: None)
    assert calls == ["aaaaaaaaaaa"]
    assert summary.blocked == "cookies.txt has expired"
    assert summary.repeated_failures == []
    assert state["videos"] == {}
    assert "Downloads blocked by YouTube" in summary.text()


def test_failure_reason_drops_ytdlp_prefix():
    assert plex_sync.short_reason("ERROR: [youtube] abcdefghijk: Video is gone") == "Video is gone"
    assert len(plex_sync.short_reason("x" * 500)) <= plex_sync.ALERT_REASON_LEN


# --- channel assets ----------------------------------------------------------

def downloaded_state(folder="TechLinked", channel_id="UC1"):
    return {"version": 1, "videos": {"aaaaaaaaaaa": {
        "status": "active", "folder": folder, "channel": "TechLinked", "channel_id": channel_id}}}


def test_ensure_channel_assets_writes_nfo_and_poster(tmp_path, monkeypatch):
    (tmp_path / "TechLinked").mkdir()
    fetched = []
    monkeypatch.setattr(ytdlp_download, "fetch_channel_info", lambda url: fetched.append(url) or ("Tech news", "http://avatar"))

    def fake_save(url, dest):
        with open(dest, "wb") as f:
            f.write(b"jpg")

    monkeypatch.setattr(ytdlp_download, "save_image_as_jpg", fake_save)
    summary = plex_sync.Summary()
    plex_sync.ensure_channel_assets(downloaded_state(), str(tmp_path), summary)
    assert fetched == ["https://www.youtube.com/channel/UC1"]
    assert (tmp_path / "TechLinked" / "poster.jpg").read_bytes() == b"jpg"
    assert "<plot>Tech news</plot>" in (tmp_path / "TechLinked" / "tvshow.nfo").read_text(encoding="utf-8")
    plex_sync.ensure_channel_assets(downloaded_state(), str(tmp_path), summary)
    assert len(fetched) == 1
    assert summary.warnings == []


def test_ensure_channel_assets_failure_still_writes_nfo(tmp_path, monkeypatch):
    (tmp_path / "TechLinked").mkdir()

    def boom(url):
        raise RuntimeError("offline")

    monkeypatch.setattr(ytdlp_download, "fetch_channel_info", boom)
    summary = plex_sync.Summary()
    plex_sync.ensure_channel_assets(downloaded_state(), str(tmp_path), summary)
    nfo_text = (tmp_path / "TechLinked" / "tvshow.nfo").read_text(encoding="utf-8")
    assert "<title>TechLinked</title>" in nfo_text and "<plot>" not in nfo_text
    assert not (tmp_path / "TechLinked" / "poster.jpg").exists()
    assert "offline" in summary.warnings[0]


def test_ensure_channel_assets_skips_missing_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(ytdlp_download, "fetch_channel_info", lambda url: pytest.fail("should not fetch"))
    plex_sync.ensure_channel_assets(downloaded_state(), str(tmp_path), plex_sync.Summary())


# --- Plex update ------------------------------------------------------------

def test_update_plex_unreachable_is_warning(tmp_path, monkeypatch):
    def refuse(*args):
        raise ConnectionError("refused")

    monkeypatch.setattr(plex_client, "connect", refuse)
    summary = plex_sync.Summary()
    plex_sync.update_plex({"version": 1, "videos": {}}, [], [], base_config(tmp_path), summary, lambda s: None)
    assert summary.warnings == ["Plex update failed: refused"]


def test_update_plex_happy_path(tmp_path, monkeypatch):
    state = {"version": 1, "videos": {
        "aaaaaaaaaaa": {"status": "active"},
        "bbbbbbbbbbb": {"status": "recycle"},
        "ccccccccccc": {"status": "active"},
        "ddddddddddd": {"status": "active"},
    }}
    episodes = {"aaaaaaaaaaa": "A", "bbbbbbbbbbb": "B", "ccccccccccc": "C"}
    section, server = object(), object()
    seen = {}
    monkeypatch.setattr(plex_client, "connect", lambda url, token, sid: (server, section))
    monkeypatch.setattr(plex_client, "scan_and_wait", lambda sec, ids, timeout: (episodes, {"ddddddddddd"}))
    monkeypatch.setattr(plex_client, "labelled_ids", lambda sec, label: {"aaaaaaaaaaa"})
    monkeypatch.setattr(plex_client, "reconcile_labels", lambda videos, eps, labelled, label: (["bbbbbbbbbbb"], ["aaaaaaaaaaa"]))
    monkeypatch.setattr(plex_client, "map_episodes", lambda sec: episodes)
    monkeypatch.setattr(plex_client, "merge_duplicate_shows", lambda sec: [])
    monkeypatch.setattr(recycle_cleanup, "delete_recycled", lambda labelled, st, eps, root: ([], 0, []))

    def fake_playlist(srv, name, desired, eps):
        seen["args"] = (srv, name, desired)
        return 2

    monkeypatch.setattr(plex_client, "reconcile_playlist", fake_playlist)
    summary = plex_sync.Summary()
    playlist = ["ccccccccccc", "aaaaaaaaaaa", "bbbbbbbbbbb", "ddddddddddd"]
    plex_sync.update_plex(state, playlist, ["ddddddddddd"], base_config(tmp_path), summary, lambda s: None)
    assert seen["args"] == (server, "YouTube Queue", ["ccccccccccc", "aaaaaaaaaaa"])
    assert summary.labels_changed == 2 and summary.playlist_changes == 2
    assert summary.warnings == ["1 new video(s) not visible in Plex yet"]


class TrashSection:
    def __init__(self, calls):
        self.calls = calls

    def update(self, path=None):
        self.calls.append("update")

    def emptyTrash(self):
        self.calls.append("emptyTrash")


def patch_plex(monkeypatch, calls, episodes, deleted, scan_finished=True):
    section, server = TrashSection(calls), object()
    monkeypatch.setattr(plex_client, "connect", lambda url, token, sid: (server, section))
    monkeypatch.setattr(plex_client, "labelled_ids", lambda sec, label: calls.append("labelled") or {"bbbbbbbbbbb"})
    monkeypatch.setattr(plex_client, "map_episodes", lambda sec: calls.append("map") or dict(episodes))

    def fake_delete(labelled, state, eps, root):
        calls.append(("delete", sorted(labelled)))
        for video_id in deleted:
            state["videos"].pop(video_id)
        return list(deleted), 1024 * len(deleted), []

    monkeypatch.setattr(recycle_cleanup, "delete_recycled", fake_delete)

    def fake_scan(sec, ids, timeout):
        sec.update()
        return dict(episodes), set()

    monkeypatch.setattr(plex_client, "scan_and_wait", fake_scan)
    monkeypatch.setattr(plex_client, "wait_for_scan", lambda srv, sid, timeout: calls.append("wait") or scan_finished)
    monkeypatch.setattr(plex_client, "merge_duplicate_shows", lambda sec: calls.append("merge") or [("Level1Techs", 2)])
    monkeypatch.setattr(plex_client, "reconcile_labels", lambda videos, eps, labelled, label: ([], []))
    monkeypatch.setattr(plex_client, "reconcile_playlist", lambda srv, name, desired, eps: 0)


def test_update_plex_deletes_recycled_then_empties_trash(tmp_path, monkeypatch):
    calls = []
    state = {"version": 1, "videos": {"aaaaaaaaaaa": {"status": "active"}, "bbbbbbbbbbb": {"status": "recycle"}}}
    patch_plex(monkeypatch, calls, {"aaaaaaaaaaa": "A", "bbbbbbbbbbb": "B"}, ["bbbbbbbbbbb"])
    saves, summary = [], plex_sync.Summary()
    plex_sync.update_plex(state, ["aaaaaaaaaaa"], [], base_config(tmp_path), summary, saves.append)
    assert calls[:6] == ["labelled", "map", ("delete", ["bbbbbbbbbbb"]), "update", "wait", "emptyTrash"]
    assert saves == [state] and "bbbbbbbbbbb" not in state["videos"]
    assert summary.deleted == 1 and summary.bytes_freed == 1024
    assert summary.warnings == []


def test_update_plex_merges_duplicate_shows_every_run(tmp_path, monkeypatch):
    """Duplicate shows are repaired on every run, not only when files changed."""
    calls = []
    state = {"version": 1, "videos": {"aaaaaaaaaaa": {"status": "active"}}}
    patch_plex(monkeypatch, calls, {"aaaaaaaaaaa": "A"}, [])
    summary = plex_sync.Summary()
    plex_sync.update_plex(state, ["aaaaaaaaaaa"], [], base_config(tmp_path), summary, lambda s: None)
    assert "merge" in calls
    assert summary.merged == 1
    assert "merged 1 duplicate show(s)" in summary.text()


def test_update_plex_without_deletions_skips_scan_and_trash(tmp_path, monkeypatch):
    calls = []
    state = {"version": 1, "videos": {"aaaaaaaaaaa": {"status": "active"}}}
    patch_plex(monkeypatch, calls, {"aaaaaaaaaaa": "A"}, [])
    saves = []
    plex_sync.update_plex(state, ["aaaaaaaaaaa"], [], base_config(tmp_path), plex_sync.Summary(), saves.append)
    assert "update" not in calls and "wait" not in calls and "emptyTrash" not in calls
    assert saves == []


def test_update_plex_scan_still_running_leaves_trash(tmp_path, monkeypatch):
    calls = []
    state = {"version": 1, "videos": {"bbbbbbbbbbb": {"status": "recycle"}}}
    patch_plex(monkeypatch, calls, {"bbbbbbbbbbb": "B"}, ["bbbbbbbbbbb"], scan_finished=False)
    summary = plex_sync.Summary()
    plex_sync.update_plex(state, [], [], base_config(tmp_path), summary, lambda s: None)
    assert "emptyTrash" not in calls
    assert summary.warnings == ["Plex scan still running; trash not emptied (deleted episodes vanish after a later scan)"]


# --- whole stage ------------------------------------------------------------

def test_sync_end_to_end_without_plex(tmp_path, monkeypatch):
    root = tmp_path / "lib"
    root.mkdir()
    state_path = str(tmp_path / "state.json")
    monkeypatch.setattr(ytdlp_download, "download_video", lambda vid, staging, h: stage(staging, vid))
    monkeypatch.setattr(ytdlp_download, "fetch_channel_info", lambda url: ("Tech news", None))

    def refuse(*args):
        raise ConnectionError("refused")

    monkeypatch.setattr(plex_client, "connect", refuse)
    summary = plex_sync.sync(["aaaaaaaaaaa", "aaaaaaaaaaa"], base_config(root), now=NOW, state_path=state_path)
    assert summary.downloaded == 1
    assert plex_state.load_state(state_path)["videos"]["aaaaaaaaaaa"]["status"] == "active"
    assert (root / "TechLinked" / "tvshow.nfo").exists()
    assert summary.warnings == ["Plex update failed: refused"]

    summary = plex_sync.sync([], base_config(root), now=NOW, state_path=state_path)
    assert summary.recycled == 1 and summary.downloaded == 0
    assert plex_state.load_state(state_path)["videos"]["aaaaaaaaaaa"]["status"] == "recycle"
