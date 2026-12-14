import pytest

from media_manager import cli
from media_manager.plex import sync as plex_sync
from media_manager.youtube import scan as ytdlp_scan
from media_manager.youtube import sorter


def test_scan_channel_includes_availability(monkeypatch):
    monkeypatch.setattr(ytdlp_scan, "_run_dump_json", lambda args: [
        {"id": "abc", "title": "T", "channel": "C", "availability": "subscriber_only", "live_status": None},
    ])
    assert ytdlp_scan.scan_channel("https://x", 1) == [
        {"video_id": "abc", "title": "T", "channel": "C", "availability": "subscriber_only", "live_status": None},
    ]


def test_run_skips_members_only_and_upcoming(monkeypatch):
    monkeypatch.setattr(sorter.youtube_api, "get_playlist_snapshot", lambda yt, pid: [])
    monkeypatch.setattr(sorter.youtube_api, "get_video_dates", lambda yt, ids: {i: "2026-09-13T00:00:00Z" for i in ids})
    monkeypatch.setattr(sorter.archive_module, "record_seen", lambda archive, ids: archive.update(ids))
    monkeypatch.setattr(sorter.ytdlp_scan, "scan_channel", lambda url, n: [
        {"video_id": "pub", "title": "Public", "channel": "C", "availability": None, "live_status": None},
        {"video_id": "mem", "title": "Members", "channel": "C", "availability": "subscriber_only", "live_status": None},
        {"video_id": "up", "title": "Premiere", "channel": "C", "availability": None, "live_status": "is_upcoming"},
    ])
    inserted = []
    monkeypatch.setattr(sorter.youtube_api, "insert_video", lambda yt, pid, vid, pos: inserted.append(vid))
    archive = set()
    channels = [{"name": "C", "url": "u", "subscribed": True, "check_count": 3}]
    target = sorter.run(lambda: None, channels, archive)
    assert [v["video_id"] for v in target] == ["pub"]
    assert inserted == ["pub"]
    assert archive == {"pub"}


def test_run_uses_configured_playlist(monkeypatch):
    seen = []
    monkeypatch.setattr(sorter, "TARGET_PLAYLIST_ID", "PLdefault")
    sorter.configure({"target_playlist_id": "PLconfigured"})
    monkeypatch.setattr(sorter.youtube_api, "get_playlist_snapshot", lambda yt, pid: seen.append(pid) or [])
    monkeypatch.setattr(sorter.youtube_api, "get_video_dates", lambda yt, ids: {})
    monkeypatch.setattr(sorter.archive_module, "record_seen", lambda archive, ids: None)
    sorter.run(lambda: None, [], set())
    assert seen == ["PLconfigured"]


@pytest.fixture
def alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(cli, "notify",
                        lambda kind, message, program=cli.SORT_PROGRAM: sent.append((kind, message)))
    return sent


def test_run_plex_config_error(monkeypatch, alerts):
    def missing(*args):
        raise plex_sync.ConfigError("settings.yaml not found")

    monkeypatch.setattr(cli.plex_sync, "load_config", missing)
    assert cli.run_plex([]) == "Plex sync skipped."
    assert alerts == [("Error", "Plex sync skipped: settings.yaml not found")]


def test_run_plex_success_alerts_repeated_failures(monkeypatch, alerts):
    monkeypatch.setattr(cli.plex_sync, "load_config", lambda: {"cfg": True})
    seen = {}

    def fake_sync(ids, config):
        seen["args"] = (ids, config)
        return plex_sync.Summary(downloaded=1, repeated_failures=[("bad", "HTTP 403"), ("worse", "timed out")])

    monkeypatch.setattr(cli.plex_sync, "sync", fake_sync)
    text = cli.run_plex([{"video_id": "a"}, {"video_id": "b"}])
    assert seen["args"] == (["a", "b"], {"cfg": True})
    assert text.startswith("Plex: 1 downloaded")
    assert alerts == [("Error", "2 video(s) failed to download 3 times in a row:\n• bad (HTTP 403)\n• worse (timed out)")]


def test_run_plex_alerts_when_youtube_blocks_downloads(monkeypatch, alerts):
    monkeypatch.setattr(cli.plex_sync, "load_config", lambda: {"cfg": True})
    monkeypatch.setattr(cli.plex_sync, "sync", lambda ids, config: plex_sync.Summary(blocked="cookies.txt has expired"))
    cli.run_plex([{"video_id": "a"}])
    assert alerts == [("Error", "YouTube is blocking downloads: cookies.txt has expired")]


def test_auth_failure_raises_autherror_and_keeps_token(monkeypatch, tmp_path):
    """A failed refresh must not return None (which crashed later with AttributeError),
    and must not delete token.pickle (which makes the next scheduled run hang on
    interactive OAuth until Task Scheduler kills it)."""
    token = tmp_path / "token.pickle"
    token.write_bytes(b"creds")
    monkeypatch.chdir(tmp_path)

    def boom():
        raise RuntimeError("invalid_grant: Token has been expired or revoked")

    monkeypatch.setattr(sorter.youtube_api, "get_authenticated_service", boom)
    get_youtube = sorter.make_youtube_client()
    with pytest.raises(sorter.AuthError, match="invalid_grant"):
        get_youtube()
    assert token.exists()


def test_auth_success_is_cached(monkeypatch):
    calls = []
    monkeypatch.setattr(sorter.youtube_api, "get_authenticated_service", lambda: calls.append(1) or "client")
    get_youtube = sorter.make_youtube_client()
    assert get_youtube() == "client" and get_youtube() == "client"
    assert len(calls) == 1


def test_run_plex_survives_unexpected_error(monkeypatch, alerts):
    """A Plex/network/disk failure must never abort the run: the sort already
    succeeded, so the process must still finish and exit 0."""
    monkeypatch.setattr(cli.plex_sync, "load_config", lambda: {"cfg": True})

    def boom(ids, config):
        raise OSError("[WinError 53] The network path was not found: 'M:\\\\YouTube'")

    monkeypatch.setattr(cli.plex_sync, "sync", boom)
    text = cli.run_plex([{"video_id": "a"}])
    assert "Plex sync failed" in text and "WinError 53" in text
    assert alerts == [("Error", text)]


def test_sort_without_token_alerts(monkeypatch, tmp_path, alerts):
    monkeypatch.setattr(cli.paths, "TOKEN", tmp_path / "token.pickle")
    assert cli.cmd_sort(cli.parse_args(["sort"])) == 0
    assert alerts == [("Error", "Need to sign in to YouTube API")]


# --- argument parsing ---------------------------------------------------------------

def test_parse_sort_args():
    assert cli.parse_args(["sort", "--plex"]).plex is True
    assert cli.parse_args(["sort"]).plex is False


@pytest.mark.parametrize("argv", [["--log", "sort"], ["sort", "--log"], ["--log", "jobs", "--log"]])
def test_log_flag_before_or_after_command(argv):
    assert cli.parse_args(argv).log is True


def test_log_flag_defaults_off():
    assert cli.parse_args(["jobs"]).log is False


def test_command_is_required():
    with pytest.raises(SystemExit):
        cli.parse_args([])


def test_jobs_args():
    args = cli.parse_args(["jobs", "x.yaml", "--no-update", "--only", "Batch", "Taskmaster"])
    assert (args.file, args.no_update, args.only, args.print_only) == ("x.yaml", True, ["Batch", "Taskmaster"], False)


def test_library_args_defaults():
    args = cli.parse_args(["library"])
    assert args.file.endswith("videos.txt") and args.archive.endswith("download_archive.txt")
    assert args.root is None and args.convert_dir is None and args.no_convert is False


def test_every_command_has_a_handler():
    sub = next(a for a in cli.build_parser()._actions if a.dest == "command")
    assert set(sub.choices) == set(cli.COMMANDS)
