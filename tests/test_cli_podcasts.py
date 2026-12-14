from pathlib import Path

import pytest

from media_manager import cli, paths
from media_manager.archive import OTHER_ARCHIVE
from media_manager.download import videos
from media_manager.podcasts import albums, feeds, youtube_replace

TOKEN_URL = "https://feeds.example.com/private/feed.xml?token=SECRETTOKEN123456"


def fwd(p):
    return str(p).replace("\\", "/")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path / "archives")
    monkeypatch.setattr(paths, "LOCKS", tmp_path / "locks")
    staging = tmp_path / "staging"
    yt = tmp_path / "ytdir"
    yt.mkdir()
    media = tmp_path / "media.yaml"
    media.write_text(
        f"download:\n  staging_dir: '{fwd(staging)}'\n"
        f"convert:\n  todo_dirs: ['{fwd(tmp_path / 'todo')}']\n  keep_source_dirs: []\n"
        f"  done_dir: '{fwd(tmp_path / 'done')}'\n  organize_script: '{fwd(tmp_path / 'none.ps1')}'\n"
        "sources:\n  podcasts: {downloader: podcast}\n  dropout: {downloader: ytdlp}\n"
        "video:\n  TV Shows:\n"
        f"    path: '{fwd(tmp_path / 'tv')}'\n    shows:\n"
        "      - {name: Alpha, season: 1, url: 'https://example.com/a'}\n"
        f"audio:\n  Podcasts:\n    path: '{fwd(tmp_path / 'pod')}'\n    source: podcasts\n    shows:\n"
        f"      - name: One\n        url: '{TOKEN_URL}'\n"
        f"        youtube_replace: {{enabled: true, youtube_dir: '{fwd(yt)}'}}\n"
        f"      - name: Two\n        url: 'https://example.com/two.xml'\n"
        f"  Dimension 20:\n    path: '{fwd(tmp_path / 'd20')}'\n    source: dropout\n    shows:\n"
        "      - {name: Dimension 20, url: 'https://www.dropout.tv/dimension-20', album: Dimension 20}\n"
        f"  Music:\n    path: '{fwd(tmp_path / 'music')}'\n    source: dropout\n    shows:\n"
        "      - {name: Tunes, url: 'https://example.com/music', enabled: false}\n",
        encoding="utf-8")
    OTHER_ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    OTHER_ARCHIVE.touch()
    calls = {"feed": [], "replace": [], "audio": []}
    alerts = []
    monkeypatch.setattr(cli, "notify", lambda type, message, program="": alerts.append((type, message, program)))

    def fake_feed(show, **kw):
        calls["feed"].append(show.name)
        return feeds.FeedResult(downloaded=[f"{show.name}.mp3"])

    def fake_replace(show, folder, cfg, **kw):
        calls["replace"].append((show.name, Path(folder), cfg))
        return youtube_replace.ReplaceResult(replaced=[f"{show.name} ep"])

    def fake_audio(show, staging_dir, **kw):
        calls["audio"].append((show.name, Path(staging_dir)))
        return videos.ShowResult(downloaded=["d20.mp3"])

    monkeypatch.setattr(feeds, "download_feed", fake_feed)
    monkeypatch.setattr(youtube_replace, "replace_pass", fake_replace)
    monkeypatch.setattr(albums, "download_audio_show", fake_audio)
    return {"media": media, "staging": staging, "calls": calls, "alerts": alerts, "tmp": tmp_path}


def run(env, *extra):
    return cli.cmd_podcasts(cli.parse_args(["podcasts", "--config", str(env["media"]), *extra]))


def test_print_touches_nothing_and_has_no_url(env, capsys):
    assert run(env, "--print") == 0
    out = capsys.readouterr().out
    assert "http" not in out and "SECRETTOKEN" not in out
    assert "One: rss -> " in out and "(+ YouTube replacement from " in out
    assert "Two: rss -> " in out and "Two: rss -> " in out
    assert out.count("YouTube replacement") == 1
    assert "Dimension 20: yt-dlp audio -> " in out and "_audio" in out
    assert "Tunes" not in out and "Alpha" not in out
    assert not env["staging"].exists()
    assert env["calls"] == {"feed": [], "replace": [], "audio": []}
    assert env["alerts"] == []


def test_print_names_disabled_show_with_only(env, capsys):
    assert run(env, "--print", "--only", "Tunes") == 0
    assert "Tunes: yt-dlp -> " in capsys.readouterr().out


def test_print_shows_real_destination_for_show_without_album(env, capsys):
    assert run(env, "--print", "--only", "Tunes") == 0
    out = capsys.readouterr().out
    assert f"Tunes: yt-dlp -> {env['tmp'] / 'music'}" in out
    assert "staging" not in out


def test_config_error_exits_2_with_alert(env):
    env["media"].write_text("nonsense: [", encoding="utf-8")
    assert run(env) == 2
    assert env["alerts"][0][0] == "Error" and env["alerts"][0][2] == "Podcasts"


def test_unseeded_exits_2(env):
    OTHER_ARCHIVE.unlink()
    assert run(env) == 2
    assert env["alerts"][0][0] == "Error" and "migrate-archives" in env["alerts"][0][1]
    assert env["calls"]["feed"] == []


def test_unseeded_print_only_warns(env, capsys):
    OTHER_ARCHIVE.unlink()
    assert run(env, "--print") == 0
    assert "WARNING" in capsys.readouterr().out and env["alerts"] == []


def test_runs_audio_podcast_shows_in_order(env, capsys):
    assert run(env) == 0
    calls = env["calls"]
    assert calls["feed"] == ["One", "Two"]
    assert [c[0] for c in calls["replace"]] == ["One"]
    assert calls["replace"][0][2]["enabled"] is True
    assert calls["audio"] == [("Dimension 20", env["staging"])]
    assert "--- Podcasts: downloaded 3, replaced 1, failed 0." in capsys.readouterr().out
    assert env["alerts"] == [("Success", "Podcasts: downloaded 3, replaced 1, failed 0.", "Podcasts")]


def test_item_warnings_in_summary_not_an_error(env, monkeypatch, capsys):
    monkeypatch.setattr(albums, "download_audio_show", lambda show, staging, **kw: videos.ShowResult(
        warnings=["Dimension 20: 2 item(s) skipped (unavailable or unsupported)"]))
    monkeypatch.setattr(feeds, "download_feed", lambda show, **kw: feeds.FeedResult())
    monkeypatch.setattr(youtube_replace, "replace_pass", lambda *a, **kw: youtube_replace.ReplaceResult())
    assert run(env) == 0
    assert "failed 0, 1 item warning(s)." in capsys.readouterr().out
    assert env["alerts"] == []


def test_no_success_alert_when_nothing_new(env, monkeypatch):
    monkeypatch.setattr(feeds, "download_feed", lambda show, **kw: feeds.FeedResult())
    monkeypatch.setattr(youtube_replace, "replace_pass", lambda *a, **kw: youtube_replace.ReplaceResult())
    monkeypatch.setattr(albums, "download_audio_show", lambda *a, **kw: videos.ShowResult())
    assert run(env) == 0
    assert env["alerts"] == []


def test_crash_is_redacted_counted_and_run_continues(env, monkeypatch, capsys):
    def boom(show, **kw):
        if show.name == "One":
            raise RuntimeError(f"cannot fetch {TOKEN_URL}")
        return feeds.FeedResult(downloaded=["x.mp3"])

    monkeypatch.setattr(feeds, "download_feed", boom)
    assert run(env) == 1
    out = capsys.readouterr().out
    assert "SECRETTOKEN" not in out and "feeds.example.com" not in out
    assert "--- ERROR: One: " in out and "<feed url>" in out
    assert env["calls"]["audio"]  # later shows still ran
    assert len(env["alerts"]) == 1
    kind, message, program = env["alerts"][0]
    assert kind == "Error" and program == "Podcasts"
    assert "One: crashed: " in message and "SECRETTOKEN" not in message and "<feed url>" in message


def test_failures_alert_once_and_exit_1(env, monkeypatch):
    monkeypatch.setattr(feeds, "download_feed",
                        lambda show, **kw: feeds.FeedResult(downloaded=["a"], failed=[f"{show.name}: bad"]))
    assert run(env) == 1
    assert len(env["alerts"]) == 1 and env["alerts"][0][0] == "Error"
    assert "One: bad" in env["alerts"][0][1] and "Two: bad" in env["alerts"][0][1]


def test_ctrl_c_exits_130_without_alert(env, monkeypatch):
    def interrupt(show, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(feeds, "download_feed", interrupt)
    assert run(env) == 130
    assert env["alerts"] == []


def test_registered_with_lock():
    assert cli.COMMANDS["podcasts"] == (cli.cmd_podcasts, paths.PODCASTS_LOCK)
