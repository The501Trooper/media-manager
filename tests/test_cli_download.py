import os
import shlex
from datetime import date
from pathlib import Path

import pytest

from media_manager import cli, lock, paths
from media_manager.archive import OTHER_ARCHIVE
from media_manager.convert import runner
from media_manager.download import cookies, library_shows, videos


def fwd(p):
    return str(p).replace("\\", "/")


class FakeWorker:
    instances = []

    def __init__(self, config, **kwargs):
        self.kwargs = kwargs
        self.events = []
        self.summary = runner.Summary()
        self.lock_free_at_close = None
        FakeWorker.instances.append(self)

    def submit(self, src, action=None):
        self.events.append(("submit", Path(src).name))
        self.actions = getattr(self, "actions", {})
        self.actions[Path(src).name] = action

    def stop(self):
        self.events.append(("stop",))

    def close(self):
        self.events.append(("close",))
        probe = lock.acquire(paths.CONVERT_LOCK)
        self.lock_free_at_close = probe is not None
        if probe is not None:
            lock.release(probe)
        return self.summary


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path / "archives")
    monkeypatch.setattr(paths, "LOCKS", tmp_path / "locks")
    monkeypatch.setattr(paths, "CONVERT_LOCK", tmp_path / "locks" / "convert.lock")
    (tmp_path / "locks").mkdir()
    staging = tmp_path / "staging"
    todo1, todo2 = tmp_path / "todo1", tmp_path / "todo2"
    todo1.mkdir()
    todo2.mkdir()
    media = tmp_path / "media.yaml"
    media.write_text(
        f"download:\n  staging_dir: '{fwd(staging)}'\n"
        f"convert:\n  todo_dirs: ['{fwd(todo1)}', '{fwd(todo2)}']\n  keep_source_dirs: []\n"
        f"  done_dir: '{fwd(tmp_path / 'done')}'\n  organize_script: '{fwd(tmp_path / 'none.ps1')}'\n"
        "sources:\n  library: {downloader: youtube_library}\n  podcasts: {downloader: podcast}\n"
        "  fp: {downloader: floatplane}\n  manual: {downloader: none}\n"
        f"video:\n  TV Shows:\n    path: '{fwd(tmp_path / 'tv')}'\n    shows:\n"
        "      - {name: Alpha, season: 1, url: 'https://example.com/a'}\n"
        "      - {name: Beta, season: 1, url: 'https://example.com/b', convert: false}\n"
        f"  YouTube:\n    path: '{fwd(tmp_path / 'yt')}'\n    source: library\n    shows:\n"
        "      - {name: Lib, url: 'https://www.youtube.com/watch?v=aaaaaaaaaaa'}\n"
        f"  Floatplane:\n    path: '{fwd(tmp_path / 'fp')}'\n    source: fp\n    shows: [FP Show]\n"
        f"  Manual:\n    path: '{fwd(tmp_path / 'man')}'\n    source: manual\n    shows: [Hand]\n"
        f"audio:\n  Podcasts:\n    path: '{fwd(tmp_path / 'pod')}'\n    source: podcasts\n    shows:\n"
        "      - {name: Pod, url: 'https://example.com/feed'}\n",
        encoding="utf-8")
    OTHER_ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    OTHER_ARCHIVE.touch()
    FakeWorker.instances = []
    calls = {"yt": [], "lib": [], "finish": [], "organize": []}
    alerts = []
    monkeypatch.setattr(cli, "notify", lambda type, message, program="": alerts.append((type, message, program)))
    monkeypatch.setattr(cli, "ConvertWorker", FakeWorker)

    def fake_yt(show, out_dir, worker=None, **kw):
        calls["yt"].append((show.name, Path(out_dir), worker))
        return videos.ShowResult(downloaded=[f"{show.name}.mp4"])

    def fake_lib(show, staging, worker, max_height, state, **kw):
        calls["lib"].append((show.name, Path(staging), worker, max_height))
        return videos.ShowResult(downloaded=["lib.mp4"])

    monkeypatch.setattr(videos, "download_show", fake_yt)
    monkeypatch.setattr(library_shows, "download_library_show", fake_lib)
    monkeypatch.setattr(library_shows, "finish_library", lambda state, roots: calls["finish"].append(roots))
    monkeypatch.setattr(runner, "organize_done", lambda config, **kw: calls["organize"].append(
        FakeWorker.instances[0].events[-1] if FakeWorker.instances else None))
    return {"media": media, "staging": staging, "todo1": todo1, "todo2": todo2, "calls": calls,
            "alerts": alerts, "tmp": tmp_path}


def run(env, *extra):
    return cli.cmd_download(cli.parse_args(["download", "--config", str(env["media"]), *extra]))


def put(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_print_touches_nothing(env, capsys):
    assert run(env, "--print") == 0
    out = capsys.readouterr().out
    assert "https://example.com/a" in out and "https://example.com/b" in out
    assert "aaaaaaaaaaa" in out
    assert str(paths.ARCHIVES / "YouTube" / "Lib.txt") in out or "Lib.txt" in out
    assert not env["staging"].exists()
    calls = env["calls"]
    assert calls["yt"] == [] and calls["lib"] == [] and FakeWorker.instances == [] and env["alerts"] == []
    show = cli.shows_config.load(env["media"]).shows[0]
    cmd = videos.ytdlp_command(show, show.urls[0], videos.output_dir(show, env["staging"]))
    assert shlex.join(cmd) in out


def test_print_shows_browser_attempt_and_file_backup(env, capsys, monkeypatch):
    monkeypatch.setattr(videos.ytdlp, "browser_cookies_problem", lambda: pytest.fail("touched the browser"))
    text = env["media"].read_text(encoding="utf-8")
    text = text.replace("{name: Alpha, season: 1,", "{name: Alpha, cookies: cookies/a.txt, season: 1,")
    text = text.replace("{name: Beta, season: 1,", "{name: Beta, cookies: cookies/b.txt, cookies_from_browser: false, season: 1,")
    env["media"].write_text(text, encoding="utf-8")
    assert run(env, "--print") == 0
    lines = capsys.readouterr().out.splitlines()
    alpha = next(i for i, line in enumerate(lines) if "--cookies-from-browser" in line)
    assert "--cookies-from-browser firefox" in lines[alpha] and " --cookies " not in lines[alpha]
    assert lines[alpha + 1] == "  (backup: --cookies cookies/a.txt)"
    beta = next(line for line in lines if "cookies/b.txt" in line)
    assert "--cookies cookies/b.txt" in beta and "--cookies-from-browser" not in beta
    assert sum("(backup:" in line for line in lines) == 1


def test_only_video_downloaders(env, capsys):
    assert run(env) == 0
    names = [c[0] for c in env["calls"]["yt"]] + [c[0] for c in env["calls"]["lib"]]
    assert names == ["Alpha", "Beta", "Lib"]
    capsys.readouterr()
    env["calls"]["yt"].clear()
    assert run(env, "--type", "audio") == 0
    assert "nothing to download" in capsys.readouterr().out
    assert env["calls"]["yt"] == []


def test_config_error_exit_2(env, tmp_path):
    env["media"].write_text("bogus: 1\n", encoding="utf-8")
    assert run(env) == 2
    assert [a[0] for a in env["alerts"]] == ["Error"]
    assert env["alerts"][0][2] == "Download" and "Download not run" in env["alerts"][0][1]


def test_unseeded_exit_2(env, capsys):
    OTHER_ARCHIVE.unlink()
    assert run(env) == 2
    assert [a[0] for a in env["alerts"]] == ["Error"] and env["calls"]["yt"] == []
    env["alerts"].clear()
    assert run(env, "--print") == 0
    assert "not seeded" in capsys.readouterr().out and env["alerts"] == []


def test_leftovers_submitted_first(env):
    put(env["staging"] / "left.mp4")
    put(env["staging"] / "_youtube" / "inner.mp4")
    put(env["staging"] / ".converting-x.mp4")
    put(env["staging"] / "half.mp4.part")
    assert run(env) == 0
    worker = FakeWorker.instances[0]
    assert [e for e in worker.events if e[0] == "submit"] == [("submit", "left.mp4")]
    assert env["calls"]["yt"][0][2] is worker


def test_fragments_and_noise_not_submitted(env):
    for name in ("x.f137.mp4", "x.f251.webm", "x.fhls-1234-720p.mp4", "x.temp.mp4", "x.jpg", "x.part-Frag3",
                 "x.info.json"):
        put(env["staging"] / name)
    put(env["staging"] / "Show - S01E01 - x.mp4")
    put(env["staging"] / "Show - S01E01 - x.en.vtt")
    put(env["staging"] / "Show - S01E02 - x.final.mp4")
    assert run(env) == 0
    submitted = sorted(e[1] for e in FakeWorker.instances[0].events if e[0] == "submit")
    assert submitted == ["Show - S01E01 - x.en.vtt", "Show - S01E01 - x.mp4", "Show - S01E02 - x.final.mp4"]


def test_library_retry_leftover_goes_back_to_its_folder(env):
    name = "Chan - S2026E091301 - 2026-09-13 - Title [aaaaaaaaaaa].mp4"
    season = env["tmp"] / "yt" / "Chan" / "Season 2026"
    put(season / (Path(name).stem + ".nfo"))
    put(env["staging"] / name)
    assert run(env) == 0
    action = FakeWorker.instances[0].actions[name]
    assert action.kind == "encode" and action.src == env["staging"] / name
    assert action.dest == season / name
    assert action.show.name == "Lib" and action.reason == "youtube library retry"
    assert action.archive == cli.show_archives.archive_path(action.show)


def test_library_looking_leftover_without_nfo_routes_by_name(env):
    name = "Chan - S2026E091301 - 2026-09-13 - Title [aaaaaaaaaaa].mp4"
    put(env["staging"] / name)
    put(env["staging"] / "plain.mp4")
    assert run(env) == 0
    actions = FakeWorker.instances[0].actions
    assert actions[name] is None and actions["plain.mp4"] is None


def test_youtube_scratch_folder_removed_after_run(env):
    put(env["staging"] / "_youtube" / "inner.mp4")
    assert run(env) == 0
    assert not (env["staging"] / "_youtube").exists()
    put(env["staging"] / "_youtube" / "inner.mp4")
    assert run(env, "--print") == 0
    assert (env["staging"] / "_youtube" / "inner.mp4").exists()


def test_todo_swept(env, monkeypatch):
    put(env["staging"] / "left.mp4")
    put(env["todo1"] / "one.mkv")
    put(env["todo2"] / "two.mkv")
    order = []

    def spy(show, out_dir, worker=None, **kw):
        order.append([e[1] for e in worker.events if e[0] == "submit"])
        return videos.ShowResult()

    monkeypatch.setattr(videos, "download_show", spy)
    assert run(env) == 0
    assert order[0] == ["left.mp4", "one.mkv", "two.mkv"]
    worker = FakeWorker.instances[0]
    assert worker.lock_free_at_close is False
    probe = lock.acquire(paths.CONVERT_LOCK)
    assert probe is not None
    lock.release(probe)


def set_convert(env, line):
    text = env["media"].read_text(encoding="utf-8")
    env["media"].write_text(text.replace("convert:\n", f"convert:\n  {line}\n", 1), encoding="utf-8")


def test_todo_sweep_limited_oldest_first(env, capsys):
    set_convert(env, "sweep_limit: 2")
    files = [put(env["todo1"] / "b.mkv"), put(env["todo2"] / "a.mkv"), put(env["todo1"] / "c.mkv")]
    for age, file in zip((300, 100, 200), files):  # b is oldest, then c, then a
        os.utime(file, (1_700_000_000 - age, 1_700_000_000 - age))
    assert run(env) == 0
    submitted = [e[1] for e in FakeWorker.instances[0].events if e[0] == "submit"]
    assert submitted == ["b.mkv", "c.mkv"]
    assert "--- To-Do sweep: 2 of 3 files queued (sweep_limit 2)" in capsys.readouterr().out


def test_todo_sweep_limit_zero_means_no_sweep(env, capsys):
    set_convert(env, "sweep_limit: 0")
    put(env["todo1"] / "one.mkv")
    assert run(env) == 0
    assert ("submit", "one.mkv") not in FakeWorker.instances[0].events
    assert "To-Do sweep" not in capsys.readouterr().out


def test_staging_action_none_while_library_root_unreachable(env):
    name = "Chan - S2026E091301 - 2026-09-13 - Title [aaaaaaaaaaa].mp4"
    config = cli.shows_config.load(env["media"])
    leftover = put(env["staging"] / name)  # the YouTube library folder (tmp/yt) does not exist
    assert cli._staging_action(leftover, config) is None
    action = cli.routing.plan_file(leftover, config.shows, config.convert, date(2026, 11, 30))
    assert action.kind == "skip" and action.reason == "library unavailable"  # never sent to Done


def test_todo_skipped_when_convert_running(env, capsys):
    put(env["todo1"] / "one.mkv")
    held = lock.acquire(paths.CONVERT_LOCK)
    try:
        assert run(env) == 0
    finally:
        lock.release(held)
    assert "--- convert is running; leaving the to-do folders to it" in capsys.readouterr().out
    assert ("submit", "one.mkv") not in FakeWorker.instances[0].events
    assert len(env["calls"]["yt"]) == 2


@pytest.mark.parametrize("extra", [["--only", "Alpha"], ["--no-convert"]])
def test_todo_skipped_when_narrowed(env, extra):
    put(env["todo1"] / "one.mkv")
    held = lock.acquire(paths.CONVERT_LOCK)  # would block the sweep: proves it is never taken
    try:
        assert run(env, *extra) == 0
    finally:
        lock.release(held)
    for w in FakeWorker.instances:
        assert ("submit", "one.mkv") not in w.events


def test_failures_alert_and_exit_1(env, monkeypatch):
    def failing(show, out_dir, worker=None, **kw):
        return videos.ShowResult(failed=[f"{show.name}: yt-dlp exit 1"])

    monkeypatch.setattr(videos, "download_show", failing)
    orig = FakeWorker.__init__

    def init(self, config, **kw):
        orig(self, config, **kw)
        self.summary.failed.append("bad.mkv (ffmpeg exit 1)")

    monkeypatch.setattr(FakeWorker, "__init__", init)
    assert run(env) == 1
    assert [a[0] for a in env["alerts"]] == ["Error"]
    text = env["alerts"][0][1]
    assert "Alpha: yt-dlp exit 1" in text and "bad.mkv" in text and env["alerts"][0][2] == "Download"


def test_success_alert(env, monkeypatch):
    assert run(env) == 0
    assert [a[0] for a in env["alerts"]] == ["Success"]
    assert "Downloaded 3" in env["alerts"][0][1] and env["alerts"][0][2] == "Download"
    env["alerts"].clear()
    monkeypatch.setattr(videos, "download_show", lambda *a, **k: videos.ShowResult())
    monkeypatch.setattr(library_shows, "download_library_show", lambda *a, **k: videos.ShowResult())
    assert run(env) == 0
    assert env["alerts"] == []


def test_warnings_are_counted_not_alerted_as_errors(env, monkeypatch, capsys):
    def warned(show, out_dir, worker=None, **kw):
        return videos.ShowResult(downloaded=["x.mp4"], warnings=[f"{show.name}: 1 item(s) skipped"])

    monkeypatch.setattr(videos, "download_show", warned)
    assert run(env) == 0
    assert "2 item warning(s)" in capsys.readouterr().out
    assert [a[0] for a in env["alerts"]] == ["Success"]
    assert "2 item warning(s)" in env["alerts"][0][1]


def test_warnings_alone_send_no_alert_and_exit_0(env, monkeypatch, capsys):
    warned = videos.ShowResult(warnings=["x: 1 item(s) skipped"])
    monkeypatch.setattr(videos, "download_show", lambda *a, **k: warned)
    monkeypatch.setattr(library_shows, "download_library_show", lambda *a, **k: videos.ShowResult())
    assert run(env) == 0
    assert env["alerts"] == []
    assert "2 item warning(s)" in capsys.readouterr().out


def test_cookie_problem_fails_that_show_only(env, monkeypatch):
    monkeypatch.setattr(cookies, "login_problem",
                        lambda show: f"{show.name}: no login" if show.name == "Alpha" else None)
    assert run(env) == 1
    assert [c[0] for c in env["calls"]["yt"]] == ["Beta"]
    assert [c[0] for c in env["calls"]["lib"]] == ["Lib"]
    assert env["alerts"][0][0] == "Error" and "Alpha: no login" in env["alerts"][0][1]


def test_cookie_problem_not_checked_by_print(env, monkeypatch):
    monkeypatch.setattr(cookies, "login_problem", lambda show: pytest.fail("checked"))
    assert run(env, "--print") == 0


@pytest.fixture
def sim(env, monkeypatch):
    seen = []

    def fake_yt(show, out_dir, worker=None, simulate=False, **kw):
        seen.append((show.name, Path(out_dir), worker, simulate))
        return videos.ShowResult(downloaded=[f"{show.name}.mp4"])

    monkeypatch.setattr(videos, "download_show", fake_yt)
    monkeypatch.setattr(library_shows, "simulate_library_show",
                        lambda show: (print(f"{show.name}: 2 new of 5 listed"),
                                      videos.ShowResult(downloaded=["a", "b"]))[1])
    monkeypatch.setattr(library_shows, "download_library_show",
                        lambda *a, **k: pytest.fail("library downloaded"))
    env["seen"] = seen
    return env


def test_simulate_changes_nothing(sim, capsys):
    (sim["tmp"] / "tv").mkdir()
    assert run(sim, "--simulate") == 0
    out = capsys.readouterr().out
    assert [(n, s) for n, _, w, s in sim["seen"]] == [("Alpha", True), ("Beta", True)]
    assert all(w is None for _, _, w, _ in sim["seen"])
    assert sim["seen"][0][1] == sim["staging"]
    assert not sim["staging"].exists()
    assert FakeWorker.instances == [] and not paths.CONVERT_LOCK.exists()
    assert sim["alerts"] == [] and sim["calls"]["finish"] == [] and sim["calls"]["organize"] == []
    assert "Lib: 2 new of 5 listed" in out
    assert "--- Simulate: 4 would download, 0 failed." in out


def test_simulate_failure_exit_1_no_alert(sim, monkeypatch, capsys):
    monkeypatch.setattr(cookies, "login_problem", lambda show: "Alpha: no login" if show.name == "Alpha" else None)
    assert run(sim, "--simulate") == 1
    assert [n for n, *_ in sim["seen"]] == ["Beta"]
    out = capsys.readouterr().out
    assert "Alpha: no login" in out and "1 failed" in out
    assert sim["alerts"] == []


def test_simulate_config_error_exit_2_no_alert(sim):
    sim["media"].write_text("bogus: 1\n", encoding="utf-8")
    assert run(sim, "--simulate") == 2
    assert sim["alerts"] == []


def test_simulate_unseeded_warns_and_carries_on(sim, capsys):
    OTHER_ARCHIVE.unlink()
    assert run(sim, "--simulate") == 0
    assert "not seeded" in capsys.readouterr().out
    assert sim["alerts"] == [] and [n for n, *_ in sim["seen"]] == ["Alpha", "Beta"]


def test_print_wins_over_simulate(sim, capsys):
    assert run(sim, "--print", "--simulate") == 0
    out = capsys.readouterr().out
    assert sim["seen"] == [] and "Simulate" not in out
    assert "https://example.com/a" in out


def test_no_convert(env):
    todo1 = env["todo1"]
    assert run(env, "--no-convert") == 0
    assert FakeWorker.instances == []
    yt = {name: (out, worker) for name, out, worker in env["calls"]["yt"]}
    assert yt["Alpha"] == (todo1, None)
    assert yt["Beta"][1] is None
    name, staging, worker, height = env["calls"]["lib"][0]
    assert staging == todo1 and worker is None and height == 1080


def test_time_budget_reaches_the_worker(env, monkeypatch):
    monkeypatch.setattr(cli, "_time_budget", lambda convert: 42.0)
    assert run(env) == 0
    assert FakeWorker.instances[-1].kwargs == {}  # a plain download converts everything
    assert run(env, "--time-budget") == 0
    assert FakeWorker.instances[-1].kwargs == {"deadline": 42.0}
    monkeypatch.setattr(cli, "_time_budget", lambda convert: None)  # no limit configured
    assert run(env, "--time-budget") == 0
    assert FakeWorker.instances[-1].kwargs == {}


def test_ctrl_c(env, monkeypatch):
    def boom(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(videos, "download_show", boom)
    assert run(env) == 130
    events = [e[0] for e in FakeWorker.instances[0].events]
    assert events == ["stop", "close"]
    assert env["calls"]["organize"] == []


def test_ctrl_c_during_final_drain(env, monkeypatch):
    original = FakeWorker.close
    state = {"n": 0}

    def close(self):
        state["n"] += 1
        self.events.append(("close",))
        if state["n"] == 1:
            raise KeyboardInterrupt
        return self.summary

    monkeypatch.setattr(FakeWorker, "close", close)
    assert run(env) == 130
    assert [e[0] for e in FakeWorker.instances[0].events if e[0] in ("stop", "close")] == ["close", "stop", "close"]
    assert env["calls"]["organize"] == []
    probe = lock.acquire(paths.CONVERT_LOCK)
    assert probe is not None
    lock.release(probe)


def test_cleanup_error_keeps_original_exception(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaput")

    def bad_close(self):
        raise OSError("cleanup broke")

    monkeypatch.setattr(videos, "download_show", boom)
    monkeypatch.setattr(FakeWorker, "close", bad_close)
    assert run(env) == 1
    assert "kaput" in env["alerts"][0][1]


def test_crash_alerts_exit_1(env, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaput")

    monkeypatch.setattr(videos, "download_show", boom)
    assert run(env) == 1
    assert env["alerts"][0][0] == "Error" and "Download crashed" in env["alerts"][0][1]


def test_organize_after_run(env):
    assert run(env) == 0
    assert len(env["calls"]["organize"]) == 1
    assert env["calls"]["organize"][0] == ("close",)
    assert len(env["calls"]["finish"]) == 1
