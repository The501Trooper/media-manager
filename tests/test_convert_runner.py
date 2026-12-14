import functools
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

from media_manager import cli, paths, shows
from media_manager.archive import OTHER_ARCHIVE, Archive, archive_path
from media_manager.convert import encoders as enc
from media_manager.convert import routing
from media_manager.convert import claims, runner

TODAY = date(2026, 11, 30)
SRC_SIZE = 1000


class CP:
    def __init__(self, returncode, stdout=""):
        self.returncode = returncode
        self.stdout = stdout


class FakeRun:
    """ffmpeg stand-in: writes `size` bytes to the output path, or exits 1 for a failing codec.

    ffprobe reports `bitrate` bits/s (None: "N/A", unknown; "fail": exit 1)."""

    def __init__(self, fail=(), size=100, probe_fail=(), bitrate=None):
        self.fail, self.size, self.probe_fail = set(fail), size, set(probe_fail)
        self.bitrate = bitrate
        self.calls = []

    def __call__(self, cmd, **kwargs):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        if cmd[0] == "ffprobe":
            if self.bitrate == "fail":
                return CP(1)
            return CP(0, "N/A\n" if self.bitrate is None else f"{self.bitrate}\n")
        codec = cmd[cmd.index("-c:v") + 1] if "-c:v" in cmd else None
        if cmd[-1] == "-":  # a probe
            return CP(1 if codec in self.probe_fail else 0)
        if cmd[0] != "ffmpeg":
            return CP(0)
        if codec in self.fail:
            Path(cmd[-1]).write_bytes(b"partial")
            return CP(1)
        Path(cmd[-1]).write_bytes(b"e" * self.size)
        return CP(0)

    @property
    def encodes(self):
        return [c for c in self.calls if c[0] == "ffmpeg" and c[-1] != "-"]


def make_show(name, library_path, season=1, encoders=("x265",), match=(), folder=None, subs=False):
    return shows.Show(media_type="video", library="TV Shows", library_path=Path(library_path), name=name,
                      folder=folder, source="s", downloader="none", urls=(), season=season,
                      match=tuple(match) or (name,), enabled=True, convert=True, encoders=tuple(encoders),
                      subs=subs, settings={})


def put(path, size=SRC_SIZE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"s" * size)
    return path


@pytest.fixture(autouse=True)
def clean_state(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CLAIMS", tmp_path / "claims")
    assert Path(tempfile.gettempdir()).resolve() in paths.ARCHIVES.resolve().parents
    shutil.rmtree(paths.ARCHIVES, ignore_errors=True)
    enc.clear_probe_cache()
    yield
    shutil.rmtree(paths.ARCHIVES, ignore_errors=True)
    enc.clear_probe_cache()


@pytest.fixture
def env(tmp_path):
    todo, keep = tmp_path / "To-Do", tmp_path / "Floatplane" / "To-Do"
    todo.mkdir()
    keep.mkdir(parents=True)
    tv = tmp_path / "TV"
    tv.mkdir()
    convert = {"todo_dirs": [str(todo), str(keep)], "keep_source_dirs": [str(keep).replace("\\", "/")],
               "done_dir": str(tmp_path / "Done"), "review_dir": str(tmp_path / "Review"),
               "organize_script": str(tmp_path / "missing.ps1"), "passes": 3, "max_size_ratio": 0.85,
               "skip_below_kbps": 600}
    show = make_show("Show", tv)
    config = shows.MediaConfig(shows=[show], encoders={k: dict(v) for k, v in enc.BUILTIN_ENCODERS.items()},
                               convert=convert, priority=["x265"])
    return {"tmp": tmp_path, "todo": todo, "keep": keep, "tv": tv, "show": show, "config": config,
            "season": tv / "Show" / "Season 01", "done": tmp_path / "Done"}


def convert(env, run, **kwargs):
    config = kwargs.pop("config", env["config"])
    return runner.convert_all(config, kwargs.pop("shows", config.shows), run=run, today=TODAY, **kwargs)


def no_temp_files(root):
    return not [p for p in Path(root).rglob(".converting-*")]


# --- encoders -----------------------------------------------------------------------------------

class _Tty:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


def test_ffmpeg_command_stats_only_on_a_console(monkeypatch):
    monkeypatch.setattr(enc.sys, "stdout", _Tty(True))
    assert enc.ffmpeg_command(Path("a"), Path("b"), enc.BUILTIN_ENCODERS["x265"])[:6] == \
        ["ffmpeg", "-nostdin", "-y", "-v", "quiet", "-stats"]
    monkeypatch.setattr(enc.sys, "stdout", _Tty(False))
    assert enc.ffmpeg_command(Path("a"), Path("b"), enc.BUILTIN_ENCODERS["x265"])[:6] == \
        ["ffmpeg", "-nostdin", "-y", "-v", "quiet", "-nostats"]
    monkeypatch.setattr(enc.sys, "stdout", None)  # pythonw / detached: no console at all
    assert "-nostats" in enc.ffmpeg_command(Path("a"), Path("b"), enc.BUILTIN_ENCODERS["x265"])


def test_ffmpeg_command_order(monkeypatch):
    monkeypatch.setattr(enc.sys, "stdout", _Tty(False))
    cmd = enc.ffmpeg_command(Path("in.webm"), Path("out.mkv"), enc.BUILTIN_ENCODERS["nvenc"])
    assert cmd[:6] == ["ffmpeg", "-nostdin", "-y", "-v", "quiet", "-nostats"]
    assert cmd.index("-hwaccel") < cmd.index("-i")
    assert cmd[cmd.index("-i") + 1] == "in.webm"
    assert cmd.index("hevc_nvenc") > cmd.index("-i")
    assert cmd[-1] == "out.mkv"


def test_probe_command_and_result():
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return CP(0)

    assert enc.probe("nvenc", enc.BUILTIN_ENCODERS["nvenc"], run=run) is True
    cmd = seen[0]
    assert cmd[:3] == ["ffmpeg", "-v", "error"]
    assert "testsrc2=size=1280x720:rate=30" in cmd
    assert cmd[-3:] == ["-f", "null", "-"]
    assert enc.probe("x", {"input": [], "output": []}, run=lambda c, **k: CP(1)) is False


def test_probe_missing_ffmpeg_is_unusable():
    def run(cmd, **kwargs):
        raise FileNotFoundError("ffmpeg")

    assert enc.probe("nvenc", enc.BUILTIN_ENCODERS["nvenc"], run=run) is False


def test_priority_picks_first_working():
    probed = []

    def probe(name, encoder):
        probed.append(name)
        return name != "qsv"

    order = enc.pick_encoders(["qsv", "nvenc", "x265"], enc.BUILTIN_ENCODERS, probe=probe)
    assert order == ["nvenc", "x265"]
    assert enc.pick_encoders(["qsv", "nvenc", "x265"], enc.BUILTIN_ENCODERS, probe=probe) == ["nvenc", "x265"]
    assert sorted(probed) == ["nvenc", "qsv"]  # once each per process; x265 is never probed


def test_x265_always_last_resort():
    assert enc.pick_encoders(["nvenc"], enc.BUILTIN_ENCODERS, probe=lambda n, e: False) == ["x265"]
    enc.clear_probe_cache()
    assert enc.pick_encoders(["nvenc"], enc.BUILTIN_ENCODERS, probe=lambda n, e: True) == ["nvenc", "x265"]
    assert enc.pick_encoders(["x265", "nvenc"], enc.BUILTIN_ENCODERS, probe=lambda n, e: True) == ["x265", "nvenc"]


def test_is_locked(tmp_path):
    path = put(tmp_path / "a.mkv")
    assert enc.is_locked(path) is False
    with open(path, "ab"):
        if os.name == "nt":
            assert enc.is_locked(path) is True
    assert enc.is_locked(path) is False


def test_load_exposes_host_priority(tmp_path, monkeypatch):
    path = tmp_path / "media.yaml"
    path.write_text("encoders:\n  priority: {HELPER-PC: [amf], default: [nvenc, x265]}\n", encoding="utf-8")
    monkeypatch.setattr(shows.socket, "gethostname", lambda: "helper-pc")
    assert shows.load(path).priority == ["amf"]
    monkeypatch.setattr(shows.socket, "gethostname", lambda: "elsewhere")
    assert shows.load(path).priority == ["nvenc", "x265"]


# --- routing listing errors ---------------------------------------------------------------------

def test_visible_files_missing_is_empty_other_errors_raise(tmp_path):
    assert routing._visible_files(tmp_path / "nope") == []
    not_a_dir = put(tmp_path / "file")
    with pytest.raises(OSError):
        routing._visible_files(not_a_dir)


# --- convert_all --------------------------------------------------------------------------------

def test_encode_success_archives_and_removes_source(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    run = FakeRun()
    summary = convert(env, run)
    dest = env["season"] / "Show - S01E03 - Pilot.mkv"
    assert dest.read_bytes() == b"e" * 100
    assert not src.exists()
    assert Archive(archive_path(env["show"])).has_name(src.name)
    assert summary.converted == [src.name]
    assert summary.failed == []
    assert no_temp_files(env["tmp"])
    assert len(run.encodes) == 1
    assert run.encodes[0][-1].endswith(".converting-Show - S01E03 - Pilot.mkv")


def test_failed_encode_cleans_up(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    run = FakeRun(fail={"libx265"})
    summary = convert(env, run)
    assert src.exists()
    assert not (env["season"] / src.name).exists()
    assert no_temp_files(env["tmp"])
    assert not archive_path(env["show"]).exists()
    assert len(summary.failed) == 1 and src.name in summary.failed[0]
    assert len(run.encodes) == 1  # not retried on later passes


def test_source_kbps_command_and_failures():
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd)
        return CP(0, "1234567\n")

    assert runner.source_kbps(Path("a.mkv"), run=run) == 1234
    assert seen[0] == ["ffprobe", "-v", "error", "-show_entries", "format=bit_rate", "-of",
                       "default=nw=1:nk=1", "a.mkv"]
    assert runner.source_kbps(Path("a"), run=lambda c, **k: CP(0, "N/A\n")) is None
    assert runner.source_kbps(Path("a"), run=lambda c, **k: CP(1, "5\n")) is None
    assert runner.source_kbps(Path("a"), run=lambda c, **k: CP(0, "")) is None

    def missing(cmd, **kwargs):
        raise FileNotFoundError("ffprobe")

    assert runner.source_kbps(Path("a"), run=missing) is None


def test_already_small_source_is_filed_as_original(env, capsys):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    run = FakeRun(bitrate=500_000)  # 500 kbps < 600
    summary = convert(env, run)
    kept = env["season"] / "Show - S01E03 - Pilot.webm"
    assert kept.read_bytes() == b"s" * SRC_SIZE and not src.exists()
    assert Archive(archive_path(env["show"])).has_name(src.name)
    assert summary.moved == [src.name] and summary.converted == []
    assert run.encodes == [] and no_temp_files(env["tmp"])
    assert "--- Already small (500 kbps); filing the original" in capsys.readouterr().out


def test_above_limit_or_unknown_bitrate_is_encoded(env):
    put(env["todo"] / "Show - S01E01 - A.mkv")
    put(env["todo"] / "Show - S01E02 - B.mkv")
    put(env["todo"] / "Show - S01E03 - C.mkv")
    for bitrate in (600_000, None, "fail"):
        run = FakeRun(bitrate=bitrate)
        runner.execute(routing.plan_file(next(env["todo"].iterdir()), env["config"].shows, env["config"].convert,
                                         TODAY, {}), env["config"], run, lambda n, e: True)
        assert len(run.encodes) == 1, bitrate


def test_skip_below_zero_always_encodes(env):
    put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    env["config"].convert["skip_below_kbps"] = 0
    run = FakeRun(bitrate=1000)
    summary = convert(env, run)
    assert summary.converted == ["Show - S01E03 - Pilot.mkv"] and len(run.encodes) == 1
    assert not any(c[0] == "ffprobe" for c in run.calls)


def test_already_small_in_keep_source_dir_is_copied(env):
    src = put(env["keep"] / "Show - S01E03 - Pilot.webm")
    run = FakeRun(bitrate=100_000)
    summary = convert(env, run)
    assert src.exists() and (env["season"] / src.name).read_bytes() == b"s" * SRC_SIZE
    assert summary.moved == [src.name] and run.encodes == []
    assert Archive(archive_path(env["show"])).has_name(src.name)


def test_print_shows_already_small_move(env, capsys):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    run = FakeRun(bitrate=500_000)
    convert(env, run, print_only=True)
    out = capsys.readouterr().out
    kept = env["season"] / "Show - S01E03 - Pilot.webm"
    assert f"move  {src} -> {kept}  (already small (500 kbps))" in out
    assert "Would encode 0, move 1" in out and src.exists() and run.encodes == []


class Clock:
    """Fake monotonic clock; every encode takes 10 'seconds'."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def ticking(run, clock):
    def wrapped(cmd, **kwargs):
        result = run(cmd, **kwargs)
        if [str(c) for c in cmd][0] == "ffmpeg" and str(cmd[-1]) != "-":
            clock.now += 10
        return result
    return wrapped


def test_deadline_stops_starting_new_files(env, capsys):
    for n in (1, 2, 3):
        put(env["todo"] / f"Show - S01E0{n} - T.mkv")
    clock = Clock()
    run = FakeRun()
    summary = convert(env, ticking(run, clock), deadline=5.0, clock=clock)
    assert len(run.encodes) == 1 and len(summary.converted) == 1
    assert "--- Convert: time budget reached; 2 file(s) left for the next run" in capsys.readouterr().out
    assert len([p for p in env["todo"].iterdir()]) == 2  # the rest wait for the next run


def test_deadline_not_reached_converts_everything(env, capsys):
    for n in (1, 2):
        put(env["todo"] / f"Show - S01E0{n} - T.mkv")
    clock = Clock()
    summary = convert(env, ticking(FakeRun(), clock), deadline=1000.0, clock=clock)
    assert len(summary.converted) == 2
    assert "time budget" not in capsys.readouterr().out


def test_no_deadline_is_unlimited_and_print_ignores_it(env, capsys):
    for n in (1, 2):
        put(env["todo"] / f"Show - S01E0{n} - T.mkv")
    clock = Clock()
    clock.now = 99.0
    convert(env, FakeRun(), deadline=5.0, clock=clock, print_only=True)
    out = capsys.readouterr().out
    assert "time budget" not in out and out.count("encode") >= 2
    assert len(convert(env, FakeRun()).converted) == 2


def write_media(env, tmp_path):
    media = tmp_path / "media.yaml"
    tv = str(env["tv"]).replace("\\", "/")
    media.write_text(
        f"convert:\n  todo_dirs: ['{str(env['todo']).replace(chr(92), '/')}']\n"
        f"  keep_source_dirs: []\n  done_dir: '{str(env['done']).replace(chr(92), '/')}'\n"
        f"  organize_script: '{str(tmp_path / 'none.ps1').replace(chr(92), '/')}'\n"
        f"video:\n  TV Shows:\n    path: '{tv}'\n    shows:\n      - {{name: Show, season: 1, url: u}}\n",
        encoding="utf-8")
    return media


def seed_archives():
    OTHER_ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    OTHER_ARCHIVE.touch()


def capture_alerts(monkeypatch):
    alerts = []
    monkeypatch.setattr(cli, "notify", lambda type, message, program="": alerts.append((type, message, program)))
    return alerts


def test_cmd_convert_failure_alerts_and_exits_1(env, monkeypatch, tmp_path):
    media = write_media(env, tmp_path)
    seed_archives()
    put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    alerts = capture_alerts(monkeypatch)
    real = runner.convert_all
    monkeypatch.setattr(cli.convert_runner, "convert_all",
                        functools.partial(real, run=FakeRun(fail={"libx265"}), today=TODAY))
    args = cli.parse_args(["convert", "--config", str(media)])
    assert cli.cmd_convert(args) == 1
    assert len(alerts) == 1
    assert alerts[0][0] == "Error" and alerts[0][2] == "Convert"
    assert "1 file(s) failed to convert" in alerts[0][1] and "Pilot" in alerts[0][1]

    alerts.clear()
    monkeypatch.setattr(cli.convert_runner, "convert_all", functools.partial(real, run=FakeRun(), today=TODAY))
    assert cli.cmd_convert(args) == 0
    assert [a[0] for a in alerts] == ["Success"]


def test_cmd_convert_deadline_only_with_time_budget_flag(env, monkeypatch, tmp_path):
    media = write_media(env, tmp_path)
    seed_archives()
    capture_alerts(monkeypatch)
    seen = []
    monkeypatch.setattr(cli.convert_runner, "convert_all",
                        lambda config, chosen, **kw: seen.append(kw) or runner.Summary())
    monkeypatch.setattr(cli.time, "monotonic", lambda: 1000.0)
    monkeypatch.setattr(cli.schedule, "next_run", lambda: None)  # next scheduled run unknown
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 0
    assert "deadline" not in seen[-1]  # standalone convert is unlimited
    assert cli.cmd_convert(cli.parse_args(["convert", "--time-budget", "--config", str(media)])) == 0
    assert seen[-1]["deadline"] == 1000.0 + 120 * 60  # run_minutes default
    media.write_text(media.read_text(encoding="utf-8").replace("convert:\n", "convert:\n  run_minutes: 0\n", 1),
                     encoding="utf-8")
    assert cli.cmd_convert(cli.parse_args(["convert", "--time-budget", "--config", str(media)])) == 0
    assert "deadline" not in seen[-1]  # 0 = no limit


def test_cmd_convert_deadline_from_next_scheduled_run(env, monkeypatch, tmp_path, capsys):
    media = write_media(env, tmp_path)
    seed_archives()
    capture_alerts(monkeypatch)
    seen = []
    monkeypatch.setattr(cli.convert_runner, "convert_all",
                        lambda config, chosen, **kw: seen.append(kw) or runner.Summary())
    monkeypatch.setattr(cli.time, "monotonic", lambda: 1000.0)
    upcoming = cli.datetime.datetime.now().astimezone() + cli.datetime.timedelta(hours=3)
    monkeypatch.setattr(cli.schedule, "next_run", lambda: upcoming)
    assert cli.cmd_convert(cli.parse_args(["convert", "--time-budget", "--config", str(media)])) == 0
    # next_run_margin_minutes default 60: stop starting files 2 hours from now (run_minutes is ignored)
    assert abs(seen[-1]["deadline"] - (1000.0 + 2 * 3600)) < 5
    assert "next run" in capsys.readouterr().out

    media.write_text(media.read_text(encoding="utf-8").replace(
        "convert:\n", "convert:\n  next_run_margin_minutes: 240\n", 1), encoding="utf-8")
    assert cli.cmd_convert(cli.parse_args(["convert", "--time-budget", "--config", str(media)])) == 0
    assert seen[-1]["deadline"] == 1000.0  # next run too close: start nothing

    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 0
    assert "deadline" not in seen[-1]  # standalone convert still unlimited


def test_cmd_convert_config_error_exits_2_and_alerts(tmp_path, monkeypatch):
    alerts = capture_alerts(monkeypatch)
    media = tmp_path / "media.yaml"
    media.write_text("bogus: 1\n", encoding="utf-8")
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 2
    assert len(alerts) == 1
    assert alerts[0][0] == "Error" and alerts[0][2] == "Convert"
    assert alerts[0][1].startswith("Convert not run: ") and "bogus" in alerts[0][1]


def test_cmd_convert_undecodable_config_exits_2_and_alerts(tmp_path, monkeypatch):
    alerts = capture_alerts(monkeypatch)
    media = tmp_path / "media.yaml"
    media.write_bytes(b"video:\n  TV: \xff\xfe\x81\n")
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 2
    assert [a[0] for a in alerts] == ["Error"] and "Convert not run" in alerts[0][1]
    alerts.clear()
    assert cli.cmd_convert(cli.parse_args(["convert", "--print", "--config", str(media)])) == 2
    assert alerts == []  # --print is interactive: no alert


def test_cmd_convert_missing_config_exits_2_touches_nothing(env, tmp_path, monkeypatch, capsys):
    alerts = capture_alerts(monkeypatch)
    seed_archives()
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    called = []
    monkeypatch.setattr(cli.convert_runner, "convert_all", lambda *a, **k: called.append(1))
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(tmp_path / "nope.yaml")])) == 2
    assert called == [] and src.exists()
    assert "nope.yaml" in capsys.readouterr().out
    assert [a[0] for a in alerts] == ["Error"] and "nope.yaml" in alerts[0][1]


def test_cmd_convert_refuses_unseeded_archives(env, tmp_path, monkeypatch, capsys):
    alerts = capture_alerts(monkeypatch)
    media = write_media(env, tmp_path)
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    called = []
    monkeypatch.setattr(cli.convert_runner, "convert_all", lambda *a, **k: called.append(1) or runner.Summary())
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 2
    assert called == [] and src.exists()
    assert "--- ERROR: per-show archives not seeded; run migrate-archives first" in capsys.readouterr().out
    assert [a[0] for a in alerts] == ["Error"] and "migrate-archives" in alerts[0][1]
    alerts.clear()
    assert cli.cmd_convert(cli.parse_args(["convert", "--print", "--config", str(media)])) == 0
    assert called == [1] and alerts == []
    assert "--- WARNING: per-show archives not seeded" in capsys.readouterr().out


def test_cmd_convert_planning_errors_alert_and_exit_1(monkeypatch, tmp_path):
    alerts = capture_alerts(monkeypatch)
    media = tmp_path / "media.yaml"
    media.write_text("", encoding="utf-8")
    seed_archives()
    monkeypatch.setattr(cli.convert_runner, "convert_all",
                        lambda *a, **k: runner.Summary(failed=["A.mkv (boom)"], unplanned=["B.mkv (cannot list)"]))
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 1
    assert len(alerts) == 1 and alerts[0][0] == "Error"
    assert alerts[0][1] == ("1 file(s) failed to convert, 1 could not be planned:\n"
                            "• A.mkv (boom)\n• B.mkv (cannot list)")
    alerts.clear()
    monkeypatch.setattr(cli.convert_runner, "convert_all",
                        lambda *a, **k: runner.Summary(unplanned=["B.mkv (cannot list)"]))
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 1
    assert alerts[0][1] == "1 file(s) could not be planned:\n• B.mkv (cannot list)"


def test_locked_file_skipped(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    run = FakeRun()
    with open(src, "ab"):
        summary = convert(env, run)
    if os.name == "nt":
        assert run.calls == []
        assert summary.skipped == 1
        assert src.exists()


def test_keep_source_dir_keeps_source(env):
    src = put(env["keep"] / "Show - S01E03 - Pilot.mkv")
    summary = convert(env, FakeRun())
    assert src.exists()
    assert (env["season"] / src.name).exists()
    assert Archive(archive_path(env["show"])).has_name(src.name)
    assert summary.converted == [src.name]
    # the next run sees it archived and leaves it alone
    run = FakeRun()
    summary = convert(env, run)
    assert run.calls == [] and src.exists() and summary.skipped == 1


def test_keep_source_dir_copies_moves(env):
    show = make_show("Show", env["tv"], subs=True)
    config = shows.MediaConfig([show], env["config"].encoders, env["config"].convert, ["x265"])
    sub = put(env["keep"] / "Show - S01E03 - Pilot.en.srt")
    summary = convert(env, FakeRun(), config=config)
    assert sub.exists()
    assert (env["season"] / sub.name).exists()
    assert summary.moved == [sub.name]


def test_unmatched_subtitle_in_keep_dir_placed_once(env):
    sub = put(env["keep"] / "Loose Thing.en.srt")
    first = convert(env, FakeRun())
    assert first.moved == [sub.name] and first.failed == []
    assert sub.exists() and (env["done"] / sub.name).exists()
    assert Archive(OTHER_ARCHIVE).has_name(sub.name)
    second = convert(env, FakeRun())
    assert second.moved == [] and second.failed == [] and second.skipped == 1
    assert [p.name for p in env["done"].iterdir()] == [sub.name]


def test_no_subs_show_subtitle_in_keep_dir_placed_once(env):
    # env's show has subs=False, so its subtitles go to done_dir like unmatched ones
    sub = put(env["keep"] / "Show - S01E03 - Pilot.en.srt")
    assert convert(env, FakeRun()).moved == [sub.name]
    second = convert(env, FakeRun())
    assert second.moved == [] and second.failed == [] and second.skipped == 1
    assert [p.name for p in env["done"].iterdir()] == [sub.name]


def test_unmatched_subtitle_outside_keep_dir_not_archived(env):
    sub = put(env["todo"] / "Loose Thing.en.srt")
    assert convert(env, FakeRun()).moved == [sub.name]
    assert not sub.exists()
    assert not Archive(OTHER_ARCHIVE).has_name(sub.name)


def test_cmd_convert_crash_alerts_and_exits_1(env, monkeypatch, tmp_path, capsys):
    media = tmp_path / "media.yaml"
    media.write_text("", encoding="utf-8")
    seed_archives()
    alerts = capture_alerts(monkeypatch)

    def boom(*args, **kwargs):
        raise KeyError("done_dir")

    monkeypatch.setattr(cli.convert_runner, "convert_all", boom)
    assert cli.cmd_convert(cli.parse_args(["convert", "--config", str(media)])) == 1
    assert len(alerts) == 1
    assert alerts[0][0] == "Error" and alerts[0][2] == "Convert" and "crashed" in alerts[0][1]
    assert "Traceback" in capsys.readouterr().out


def test_print_only_runs_nothing(env, capsys):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    run = FakeRun()
    summary = convert(env, run, print_only=True)
    out = capsys.readouterr().out
    assert f"encode  {src} -> {env['season'] / 'Show - S01E03 - Pilot.mkv'}  [x265]" in out
    assert run.encodes == [] and all(c[0] == "ffprobe" for c in run.calls)  # only the read-only probe
    assert src.exists()
    assert not env["season"].exists()
    assert not archive_path(env["show"]).exists()
    assert summary.converted == [] and summary.failed == []


def test_fallback_after_mid_file_failure(env):
    show = make_show("Show", env["tv"], encoders=("nvenc", "x265"))
    config = shows.MediaConfig([show], env["config"].encoders, env["config"].convert, ["x265"])
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    run = FakeRun(fail={"hevc_nvenc"})
    summary = convert(env, run, config=config)
    codecs = [c[c.index("-c:v") + 1] for c in run.encodes]
    assert codecs == ["hevc_nvenc", "libx265"]
    assert (env["season"] / src.name).exists() and not src.exists()
    assert no_temp_files(env["tmp"])
    assert summary.converted == [src.name] and summary.failed == []
    lines = archive_path(show).read_text(encoding="utf-8").splitlines()
    assert lines == [src.name]


def test_every_encoder_failing_is_failed(env):
    show = make_show("Show", env["tv"], encoders=("nvenc", "x265"))
    config = shows.MediaConfig([show], env["config"].encoders, env["config"].convert, ["x265"])
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    run = FakeRun(fail={"hevc_nvenc", "libx265"})
    summary = convert(env, run, config=config)
    assert len(run.encodes) == 2
    assert len(summary.failed) == 1 and src.exists() and no_temp_files(env["tmp"])


def test_unavailable_encoder_not_used(env):
    show = make_show("Show", env["tv"], encoders=("qsv", "x265"))
    config = shows.MediaConfig([show], env["config"].encoders, env["config"].convert, ["x265"])
    put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    run = FakeRun(probe_fail={"hevc_qsv"})
    convert(env, run, config=config)
    assert [c[c.index("-c:v") + 1] for c in run.encodes] == ["libx265"]


def test_unmatched_file_uses_top_level_priority(env):
    config = shows.MediaConfig(env["config"].shows, env["config"].encoders, env["config"].convert, ["nvenc"])
    src = put(env["todo"] / "Random Video.webm")
    run = FakeRun()
    summary = convert(env, run, config=config)
    assert [c[c.index("-c:v") + 1] for c in run.encodes] == ["hevc_nvenc"]
    assert (env["done"] / "Random Video.mkv").exists()
    assert Archive(OTHER_ARCHIVE).has_name(src.name)
    assert summary.converted == [src.name]


def test_keeps_original_when_not_smaller(env):
    src = put(env["todo"] / "Show - S01E__ - Pilot.webm")
    run = FakeRun(size=900)
    summary = convert(env, run)
    kept = env["season"] / "Show - S01E01 - Pilot.webm"  # the clean name, original container
    assert kept.read_bytes() == b"s" * SRC_SIZE
    assert not (env["season"] / "Show - S01E01 - Pilot.mkv").exists()
    assert not src.exists()
    assert no_temp_files(env["tmp"])
    assert archive_path(env["show"]).read_text(encoding="utf-8").splitlines() == [src.name]
    assert summary.moved == [src.name] and summary.converted == []


def test_size_guard_copies_from_keep_source_dir(env):
    src = put(env["keep"] / "Show - S01E03 - Pilot.webm")
    convert(env, FakeRun(size=900))
    assert src.exists()
    assert (env["season"] / "Show - S01E03 - Pilot.webm").read_bytes() == b"s" * SRC_SIZE


def test_size_guard_never_overwrites(env):
    existing = put(env["season"] / "Show - S01E03 - Pilot.webm", size=5)
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    summary = convert(env, FakeRun(size=900))
    assert existing.read_bytes() == b"s" * 5
    assert src.exists()
    assert not (env["season"] / "Show - S01E03 - Pilot.mkv").exists()
    assert no_temp_files(env["tmp"])
    assert not archive_path(env["show"]).exists()
    assert "destination exists" in summary.failed[0]


def test_never_overwrites_existing_dest(env):
    existing = put(env["season"] / "Show - S01E03 - Pilot.mkv", size=5)
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    run = FakeRun()
    summary = convert(env, run)
    assert run.encodes == []
    assert existing.read_bytes() == b"s" * 5
    assert src.exists()
    assert not archive_path(env["show"]).exists()
    assert len(summary.failed) == 1 and "destination exists" in summary.failed[0]


def test_move_never_overwrites(env):
    existing = put(env["done"] / "Other.srt", size=5)
    src = put(env["todo"] / "Other.srt")
    summary = convert(env, FakeRun())
    assert existing.read_bytes() == b"s" * 5 and src.exists()
    assert "destination exists" in summary.failed[0]


def test_episode_numbers_assigned_one_at_a_time(env):
    for n in range(1, 5):
        put(env["season"] / f"Show - S01E{n:02d} - Old {n}.mkv")
    a = put(env["todo"] / "Show - S01E__ - Alpha.mkv")
    b = put(env["todo"] / "Show - S01E__ - Beta.mkv")
    summary = convert(env, FakeRun())
    assert (env["season"] / "Show - S01E05 - Alpha.mkv").exists()
    assert (env["season"] / "Show - S01E06 - Beta.mkv").exists()
    assert not a.exists() and not b.exists()
    assert summary.converted == [a.name, b.name]


def test_season_listing_error_warns_and_skips(env, capsys):
    put(env["tv"] / "Show" / "Season 01")  # a file where the season folder should be
    bad = put(env["todo"] / "Show - S01E__ - Alpha.mkv")
    good = put(env["todo"] / "Zed.webm")
    run = FakeRun()
    summary = convert(env, run)
    out = capsys.readouterr().out
    assert f"--- WARNING: {bad}" in out
    assert bad.exists()
    assert summary.skipped == 1
    assert summary.converted == [good.name]
    assert len(summary.unplanned) == 1 and summary.unplanned[0].startswith(bad.name + " (")


def test_archived_file_deleted(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    Archive(archive_path(env["show"])).add(src.name)
    run = FakeRun()
    summary = convert(env, run)
    assert not src.exists() and run.calls == []
    assert summary.deleted == [src.name]


def organize_config(env):
    script = put(env["tmp"] / "organize.ps1")
    convert_cfg = {**env["config"].convert, "organize_script": str(script)}
    return script, shows.MediaConfig(env["config"].shows, env["config"].encoders, convert_cfg, ["x265"])


def test_organize_runs_when_done_already_holds_files(env):
    script, config = organize_config(env)
    put(env["done"] / "Leftover - S01E01.mkv")
    run = FakeRun()
    convert(env, run, config=config)
    assert [c for c in run.calls if c[0] == "powershell"] == [
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]]


def test_organize_skipped_when_done_empty_or_print(env):
    script, config = organize_config(env)
    put(env["done"] / f"{runner.TEMP_PREFIX}x.mkv")  # a partial copy is not a file to organize
    run = FakeRun()
    convert(env, run, config=config)
    assert [c for c in run.calls if c[0] == "powershell"] == []
    put(env["done"] / "Leftover - S01E01.mkv")
    run = FakeRun()
    convert(env, run, config=config, print_only=True)
    assert run.calls == []


def test_organize_script_once_per_pass_and_passes_stop(env):
    script = put(env["tmp"] / "organize.ps1")
    convert_cfg = {**env["config"].convert, "organize_script": str(script)}
    config = shows.MediaConfig(env["config"].shows, env["config"].encoders, convert_cfg, ["x265"])
    put(env["todo"] / "One.webm")
    put(env["todo"] / "Two.webm")
    run = FakeRun()
    summary = convert(env, run, config=config)
    organize = [c for c in run.calls if c[0] == "powershell"]
    assert organize == [["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]]
    assert len(summary.converted) == 2


def test_selection_leaves_other_files_alone(env):
    other = make_show("Other", env["tv"])
    config = shows.MediaConfig([env["show"], other], env["config"].encoders, env["config"].convert, ["x265"])
    mine = put(env["todo"] / "Show - S01E03 - Pilot.mkv")
    theirs = put(env["todo"] / "Other - S01E01 - X.mkv")
    loose = put(env["todo"] / "Loose.mkv")
    summary = convert(env, FakeRun(), config=config, shows=[env["show"]])
    assert not mine.exists()
    assert theirs.exists() and loose.exists()
    assert summary.converted == [mine.name]


def test_dirs_replace_todo_dirs(env, tmp_path):
    other_dir = tmp_path / "Elsewhere"
    src = put(other_dir / "Show - S01E03 - Pilot.mkv")
    ignored = put(env["todo"] / "Show - S01E04 - Next.mkv")
    convert(env, FakeRun(), dirs=[other_dir])
    assert not src.exists() and ignored.exists()


# --- console encoding ---------------------------------------------------------------------------

def test_stdout_is_utf8_when_piped(tmp_path):
    media = tmp_path / "media.yaml"
    media.write_text("video:\n  YouTube:\n    path: P:/YT\n    shows:\n      - {name: \"／noclip ？\", url: u}\n",
                     encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    root = Path(__file__).resolve().parent.parent
    proc = subprocess.run([sys.executable, "-m", "media_manager", "shows", "--config", str(media)],
                          cwd=root, env=env, capture_output=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "／noclip ？".encode("utf-8") in proc.stdout


def _flaky_add(monkeypatch, failures):
    real = Archive.add
    state = {"n": 0}

    def add(self, line):
        state["n"] += 1
        if failures is None or state["n"] <= failures:
            raise PermissionError("archive locked")
        return real(self, line)

    monkeypatch.setattr(Archive, "add", add)
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    return state


def test_archive_write_retried_when_locked_once(env, monkeypatch):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    state = _flaky_add(monkeypatch, 1)
    summary = convert(env, FakeRun())
    assert summary.converted == [src.name] and summary.failed == []
    assert state["n"] == 2
    assert not src.exists() and (env["season"] / "Show - S01E03 - Pilot.mkv").exists()
    assert Archive(archive_path(env["show"])).has_name(src.name)


def test_unwritable_archive_warns_but_file_counts_as_converted(env, monkeypatch, capsys):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    _flaky_add(monkeypatch, None)
    summary = convert(env, FakeRun())
    assert summary.converted == [src.name] and summary.failed == []
    assert not src.exists() and (env["season"] / "Show - S01E03 - Pilot.mkv").exists()
    out = capsys.readouterr().out
    assert f"--- WARNING: could not record {src.name} in {archive_path(env['show'])}: archive locked" in out


# --- claims -------------------------------------------------------------------------------------

def test_claimed_file_is_skipped_and_left(env, capsys):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    held = claims.take(src)
    try:
        summary = convert(env, FakeRun())
    finally:
        claims.give_back(held)
    assert src.exists() and summary.converted == [] and summary.failed == []
    assert "--- Skipped (claimed by another converter): Show - S01E03 - Pilot.webm" in capsys.readouterr().out


def test_source_gone_after_claim_is_skipped_quietly(env, monkeypatch):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    real = claims.take
    monkeypatch.setattr(runner.claims, "take", lambda p: (src.unlink(), real(p))[1])
    summary = convert(env, FakeRun())
    assert summary.failed == [] and summary.unplanned == [] and summary.converted == []


def test_claim_error_skips_file_and_run_continues(env, monkeypatch, capsys):
    script, config = organize_config(env)
    bad = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    good = put(env["todo"] / "Show - S01E04 - Next.webm")
    put(env["done"] / "Leftover - S01E01.mkv")
    real = claims.take

    def take(p):
        if p.name == bad.name:
            raise PermissionError("claim file pending deletion")
        return real(p)

    monkeypatch.setattr(runner.claims, "take", take)
    run = FakeRun()
    summary = convert(env, run, config=config)
    assert summary.converted == [good.name] and bad.exists() and summary.skipped == 1
    assert f"--- Skipped (claim error): {bad.name}: claim file pending deletion" in capsys.readouterr().out
    assert [c for c in run.calls if c[0] == "powershell"]  # organize still ran


def test_claim_is_taken_before_the_lock_check(env, monkeypatch):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    order = []
    real = claims.take
    monkeypatch.setattr(runner.claims, "take", lambda p: (order.append("take"), real(p))[1])
    monkeypatch.setattr(runner.enc, "is_locked", lambda p: (order.append("lock"), True)[1])
    summary = convert(env, FakeRun())
    assert order == ["take", "lock"] and src.exists() and summary.skipped == 1


def test_stale_converting_temp_does_not_block(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    env["season"].mkdir(parents=True, exist_ok=True)
    (env["season"] / ".converting-Show - S01E03 - Pilot.mkv").write_bytes(b"old")
    summary = convert(env, FakeRun())
    assert summary.converted == [src.name]


def test_print_mode_takes_no_claims(env, monkeypatch):
    put(env["todo"] / "Show - S01E03 - Pilot.webm")
    monkeypatch.setattr(runner.claims, "take", lambda p: pytest.fail("claimed in print mode"))
    convert(env, FakeRun(), print_only=True)


def test_claim_is_given_back_after_convert(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    convert(env, FakeRun())
    again = claims.take(src)
    assert again is not None
    claims.give_back(again)


def test_e_placeholder_renumbered_if_an_episode_landed_during_encode(env, capsys):
    for n in (1, 2):
        put(env["season"] / f"Show - S01E{n:02d} - Old {n}.mkv")
    src = put(env["todo"] / "Show - S01E__ - New.webm")

    class HelperLands(FakeRun):
        def __call__(self, cmd, **kwargs):
            result = super().__call__(cmd, **kwargs)
            if cmd[0] == "ffmpeg" and str(cmd[-1]) != "-":
                put(env["season"] / "Show - S01E03 - Other.mkv")  # the helper filed E03 meanwhile
            return result

    summary = convert(env, HelperLands())
    assert (env["season"] / "Show - S01E04 - New.mkv").exists()
    assert (env["season"] / "Show - S01E03 - Other.mkv").stat().st_size == SRC_SIZE
    assert "--- Renumbered: Show - S01E03 - New.mkv -> Show - S01E04 - New.mkv" in capsys.readouterr().out
    assert archive_path(env["show"]).read_text(encoding="utf-8").splitlines() == [src.name]
    assert summary.converted == [src.name]
    assert no_temp_files(env["tmp"])


def test_kept_original_renumbered_if_an_episode_landed_during_encode(env, capsys):
    for n in (1, 2):
        put(env["season"] / f"Show - S01E{n:02d} - Old {n}.mkv")
    src = put(env["todo"] / "Show - S01E__ - New.webm")

    class HelperLands(FakeRun):
        def __call__(self, cmd, **kwargs):
            result = super().__call__(cmd, **kwargs)
            if cmd[0] == "ffmpeg" and str(cmd[-1]) != "-":
                put(env["season"] / "Show - S01E03 - Other.mkv")
            return result

    summary = convert(env, HelperLands(size=SRC_SIZE * 2))  # bigger than the source: keep the original
    kept = env["season"] / "Show - S01E04 - New.webm"
    assert kept.read_bytes() == b"s" * SRC_SIZE
    assert not (env["season"] / "Show - S01E03 - New.webm").exists()
    assert (env["season"] / "Show - S01E03 - Other.mkv").stat().st_size == SRC_SIZE
    assert "--- Renumbered: Show - S01E03 - New.webm -> Show - S01E04 - New.webm" in capsys.readouterr().out
    assert archive_path(env["show"]).read_text(encoding="utf-8").splitlines() == [src.name]
    assert summary.moved == [src.name]
    assert no_temp_files(env["tmp"])
