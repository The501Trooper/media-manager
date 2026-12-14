import dataclasses
import os
import shutil
import time

import pytest

from media_manager import cli
from media_manager.convert import claims, helper, routing
from test_convert_runner import FakeRun, TODAY, env, make_show, no_temp_files, put, clean_state  # noqa: F401

@pytest.fixture(autouse=True)
def tmp_staging(env):
    """Never look at the real staging folder."""
    env["config"].download["staging_dir"] = str(env["tmp"] / "staging")


CINE = "Cinemassacre - S2006E040801 - 2006-04-08 - The Karate Kid (NES) - AVGN [9DfdRdOM_B0]"


def test_takes_only_final_numbered_files_newest_first(env):
    a = put(env["todo"] / "Show - S01E03 - A.webm")
    b = put(env["todo"] / "Show - S01E04 - B.webm")
    e = put(env["todo"] / "Show - S01E__ - New.webm")
    run = FakeRun()
    summary = helper.run_helper(env["config"], run=run, today=TODAY)
    assert summary.converted == [b.name, a.name]  # newest (highest name) first
    assert e.exists()  # E__ left for MEDIA-PC
    assert not a.exists() and not b.exists()
    assert (env["season"] / "Show - S01E04 - B.mkv").exists()


def test_review_dir_and_unmatched_files_are_left(env):
    unmatched = put(env["todo"] / "Nobody - S01E01 - X.webm")
    no_number = put(env["todo"] / "Show - Some Title.webm")  # matched show, no episode number
    dated = put(env["todo"] / "Show - 2024-01-01 - Title.webm")
    summary = helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert unmatched.exists() and no_number.exists() and dated.exists()
    assert summary.converted == [] and summary.failed == []


def test_keep_source_dir_is_left(env):
    f = put(env["keep"] / "Show - S01E05 - K.webm")
    summary = helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert f.exists() and summary.converted == []


def test_eligible_rules(env):
    show = env["show"]
    good = routing.Action("encode", env["todo"] / "Show - S01E03 - A.webm", env["season"] / "Show - S01E03 - A.mkv",
                          None, show, "")
    assert helper.eligible(good, env["config"])
    for bad in (
        dataclasses.replace(good, kind="move"),
        dataclasses.replace(good, show=None),
        dataclasses.replace(good, src=env["todo"] / "Show - S01E__ - A.webm"),
        dataclasses.replace(good, src=env["todo"] / "Show - S01E03 - A.srt"),
        dataclasses.replace(good, dest=env["tmp"] / "Review" / "x.mkv"),
        dataclasses.replace(good, dest=env["tmp"] / "Done" / "x.mkv"),
        dataclasses.replace(good, src=env["keep"] / "Show - S01E03 - A.webm"),
    ):
        assert not helper.eligible(bad, env["config"]), bad


def test_failed_file_not_retried_and_loop_ends(env):
    a = put(env["todo"] / "Show - S01E03 - A.webm")
    run = FakeRun(fail={"libx265"})
    summary = helper.run_helper(env["config"], run=run, today=TODAY)
    assert len(summary.failed) == 1 and a.name in summary.failed[0]
    assert a.exists()
    assert len([c for c in run.encodes]) == 1
    assert no_temp_files(env["tmp"])


def test_claimed_file_left_for_the_other_machine(env):
    a = put(env["todo"] / "Show - S01E03 - A.webm")
    b = put(env["todo"] / "Show - S01E04 - B.webm")
    handle = claims.take(b)
    assert handle is not None
    summary = helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert b.exists() and not a.exists()
    assert summary.converted == [a.name]
    claims.give_back(handle)


def test_staging_library_video_lands_beside_its_nfo(env):
    yt = env["tmp"] / "YouTube"
    lib = dataclasses.replace(make_show("Cine Lib", yt, season="auto_year"),
                              library="YouTube", downloader="youtube_library", convert=False)
    env["config"].shows.append(lib)
    season = yt / "Cinemassacre" / "Season 2006"
    put(season / (CINE + ".nfo"), 5)
    staging = env["tmp"] / "staging"
    video = put(staging / (CINE + ".mp4"))
    os.utime(video, (time.time() - 3600,) * 2)  # settled: not still being post-processed
    put(staging / (CINE + ".en.srt"))  # a subtitle: not the helper's
    put(staging / (CINE + ".f137.mp4"))  # a fragment: not finished
    summary = helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert summary.converted == [video.name]
    assert (season / (CINE + ".mkv")).exists() or (season / (CINE + ".mp4")).exists()
    assert not video.exists()
    assert (staging / (CINE + ".en.srt")).exists() and (staging / (CINE + ".f137.mp4")).exists()


def test_ctrl_c_releases_claim_and_keeps_source(env):
    a = put(env["todo"] / "Show - S01E03 - A.webm")

    def run(cmd, **kwargs):
        if cmd[0] == "ffmpeg" and cmd[-1] != "-":
            raise KeyboardInterrupt
        return FakeRun()(cmd, **kwargs)

    with pytest.raises(KeyboardInterrupt):
        helper.run_helper(env["config"], run=run, today=TODAY)
    handle = claims.take(a)
    assert handle is not None
    claims.give_back(handle)
    assert a.exists()
    assert no_temp_files(env["tmp"])


def test_already_small_left_for_cd_cinema(env):
    a = put(env["todo"] / "Show - S01E03 - A.webm")
    summary = helper.run_helper(env["config"], run=FakeRun(bitrate=300_000), today=TODAY)
    assert a.exists()
    assert summary.converted == [] and summary.moved == []
    assert not list(env["season"].glob("*")) if env["season"].exists() else True


def test_staging_files_selection_and_cli_wrapper(tmp_path):
    for n in ("a.mp4", "b.srt", "c.f137.mp4", "d.part", ".e.mp4", "f.jpg", "g.temp.mp4"):
        put(tmp_path / n, 1)
    names = [p.name for p in helper.staging_files(tmp_path)]
    assert names == ["a.mp4", "b.srt"]
    assert cli._staging_leftovers(tmp_path) == helper.staging_files(tmp_path)
    assert helper.staging_files(tmp_path / "missing") == []


def test_claim_error_skips_file_and_helper_continues(env, monkeypatch):
    a = put(env["todo"] / "Show - S01E03 - A.webm")
    b = put(env["todo"] / "Show - S01E04 - B.webm")
    real = claims.take

    def take(p):
        if p.name == b.name:
            raise PermissionError("pending deletion")
        return real(p)

    monkeypatch.setattr(claims, "take", take)
    summary = helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert summary.converted == [a.name] and b.exists()


def test_helper_claims_before_lock_check(env, monkeypatch):
    put(env["todo"] / "Show - S01E03 - A.webm")
    order = []
    real = claims.take
    monkeypatch.setattr(claims, "take", lambda p: (order.append("take"), real(p))[1])
    monkeypatch.setattr(helper.enc, "is_locked", lambda p: (order.append("lock"), True)[1])
    helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert order == ["take", "lock"]


def test_fresh_staging_file_is_left_alone_old_one_taken(env):
    staging = env["tmp"] / "staging"
    yt = env["tmp"] / "YouTube"
    env["config"].shows.append(dataclasses.replace(make_show("Cine Lib", yt, season="auto_year"),
                               library="YouTube", downloader="youtube_library", convert=False))
    put(yt / "Cinemassacre" / "Season 2006" / (CINE + ".nfo"), 5)
    video = put(staging / (CINE + ".mp4"))
    summary = helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert video.exists() and summary.converted == []
    old = time.time() - helper.STAGING_MIN_AGE - 60
    os.utime(video, (old, old))
    summary = helper.run_helper(env["config"], run=FakeRun(), today=TODAY)
    assert summary.converted == [video.name]


def test_staging_age_uses_injected_clock(env):
    video = put(env["tmp"] / "staging" / (CINE + ".mp4"))
    later = time.time() + helper.STAGING_MIN_AGE + 60
    found = helper._candidates(env["config"], now=later)
    assert [f for f, staged in found if staged] == [video]
    assert [f for f, staged in helper._candidates(env["config"]) if staged] == []


# --- start-up checks and the CLI ----------------------------------------------------------------

from media_manager import archive as show_archives  # noqa: E402
from media_manager import cli, lock, paths  # noqa: E402
from media_manager.convert import encoders as enc  # noqa: E402


@pytest.fixture
def cli_env(env, monkeypatch, tmp_path):
    """env with reachable folders, seeded archives, the config injected and notify recorded."""
    (env["tmp"] / "staging").mkdir()
    other = tmp_path / "_other.txt"
    other.touch()
    monkeypatch.setattr(show_archives, "OTHER_ARCHIVE", other)
    monkeypatch.setattr(cli.shows_config, "load", lambda path: env["config"])
    monkeypatch.setattr(cli, "configure", lambda path=None: {})
    alerts = []
    monkeypatch.setattr(cli, "notify", lambda *a, **k: alerts.append(a))
    env["alerts"] = alerts
    return env


def _helper_args(*extra):
    return cli.parse_args(["convert", "--helper", *extra])


def test_missing_folders_lists_unreachable_in_order_without_keep_dirs_or_duplicates(env):
    env["config"].download["staging_dir"] = str(env["tmp"] / "staging")  # does not exist
    env["config"].convert["todo_dirs"] = [str(env["todo"]), str(env["tmp"] / "Gone"), str(env["keep"])]
    shutil.rmtree(env["keep"])  # a keep_source_dirs folder: never needed, not reported
    dup = dataclasses.replace(env["show"], name="Second")  # same library_path: reported once
    gone_show = dataclasses.replace(env["show"], name="Third", library_path=env["tmp"] / "Lib")
    off = dataclasses.replace(env["show"], name="Off", enabled=False, library_path=env["tmp"] / "OffLib")
    config = dataclasses.replace(env["config"], shows=[env["show"], dup, gone_show, off])
    env["tv"].rmdir()
    assert helper.missing_folders(config) == [
        str(env["tmp"] / "Gone"), str(env["tmp"] / "staging"), str(env["tv"]), str(env["tmp"] / "Lib")]


def test_missing_folders_empty_when_everything_exists(cli_env):
    assert helper.missing_folders(cli_env["config"]) == []


def test_pick_encoder_probes_x265_too(env):
    config = dataclasses.replace(env["config"], priority=["amf", "x265"])
    seen = []

    def nothing(name, encoder):
        seen.append(name)
        return False

    assert helper.pick_encoder(config, probe=nothing) is None
    assert seen == ["amf", "x265"]
    assert helper.pick_encoder(config, probe=lambda name, encoder: name == "x265") == "x265"
    assert helper.pick_encoder(config, probe=lambda name, encoder: True) == "amf"


def test_helper_rejects_narrowing_flags(cli_env, capsys):
    for flag, value in (("--only", "X"), ("--dir", "D"), ("--type", "video"), ("--library", "L")):
        assert cli.cmd_convert(_helper_args(flag, value)) == 2
        assert f"--helper cannot be combined with {flag}" in capsys.readouterr().out
    assert cli.cmd_convert(_helper_args("--print")) == 2
    assert "--helper cannot be combined with --print" in capsys.readouterr().out
    assert cli.cmd_convert(_helper_args("--time-budget")) == 2
    assert "--helper cannot be combined with --time-budget" in capsys.readouterr().out
    assert cli_env["alerts"] == []


def test_helper_unseeded_archives_error_without_alert(cli_env, monkeypatch, capsys):
    monkeypatch.setattr(show_archives, "OTHER_ARCHIVE", cli_env["tmp"] / "nope.txt")
    assert cli.cmd_convert(_helper_args()) == 2
    assert "not seeded" in capsys.readouterr().out
    assert cli_env["alerts"] == []


def test_helper_refuses_when_folders_missing_before_probing(cli_env, monkeypatch, capsys):
    cli_env["tv"].rmdir()
    monkeypatch.setattr(helper, "pick_encoder", lambda *a, **k: pytest.fail("probed"))
    monkeypatch.setattr(helper, "run_helper", lambda *a, **k: pytest.fail("ran"))
    assert cli.cmd_convert(_helper_args()) == 2
    out = capsys.readouterr().out
    assert f"--- ERROR: not reachable from this PC: {cli_env['tv']} " in out
    assert r"(map P: to \\MEDIA-PC\Share and M: to \\NAS\Media)" in out
    assert cli_env["alerts"] == []


def test_helper_refuses_without_working_encoder(cli_env, monkeypatch, capsys):
    config = dataclasses.replace(cli_env["config"], priority=["amf", "x265"])
    monkeypatch.setattr(cli.shows_config, "load", lambda path: config)
    monkeypatch.setattr(helper, "pick_encoder", lambda *a, **k: None)
    monkeypatch.setattr(helper, "run_helper", lambda *a, **k: pytest.fail("ran"))
    assert cli.cmd_convert(_helper_args()) == 2
    assert "--- ERROR: no working encoder among amf, x265; check ffmpeg on PATH" in capsys.readouterr().out
    assert cli_env["alerts"] == []


def test_helper_prints_encoder_and_runs(cli_env, monkeypatch, capsys):
    monkeypatch.setattr(helper, "pick_encoder", lambda *a, **k: "amf")
    monkeypatch.setattr(helper.socket, "gethostname", lambda: "HELPER-PC")
    got = []
    monkeypatch.setattr(helper, "run_helper", lambda config, **k: got.append(config) or helper.runner.Summary())
    assert cli.cmd_convert(_helper_args()) == 0
    assert got == [cli_env["config"]]
    assert "--- Helper on HELPER-PC: encoding with amf" in capsys.readouterr().out


def test_helper_sends_no_alerts_and_exits_1_on_failure(cli_env, monkeypatch):
    summary = helper.runner.Summary()
    summary.failed.append("a.webm (boom)")
    monkeypatch.setattr(helper, "pick_encoder", lambda *a, **k: "x265")
    monkeypatch.setattr(helper, "run_helper", lambda *a, **k: summary)
    assert cli.cmd_convert(_helper_args()) == 1
    assert cli_env["alerts"] == []


def test_helper_ctrl_c_exits_130(cli_env, monkeypatch, capsys):
    monkeypatch.setattr(helper, "pick_encoder", lambda *a, **k: "x265")

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(helper, "run_helper", interrupted)
    assert cli.cmd_convert(_helper_args()) == 130
    assert "--- Interrupted" in capsys.readouterr().out


def test_helper_runs_while_convert_lock_is_held(cli_env, monkeypatch):
    lock_path = cli_env["tmp"] / "locks" / "convert.lock"
    monkeypatch.setitem(cli.COMMANDS, "convert", (cli.cmd_convert, lock_path))
    monkeypatch.setattr(helper, "pick_encoder", lambda *a, **k: "x265")
    ran = []
    monkeypatch.setattr(helper, "run_helper", lambda *a, **k: ran.append(1) or helper.runner.Summary())
    lock_path.parent.mkdir(parents=True)
    handle = lock.acquire(lock_path)
    assert handle is not None
    try:
        assert cli.main(_helper_args()) == 0
        assert ran == [1]
        # a normal convert still refuses while the lock is held
        monkeypatch.setattr(cli, "cmd_convert", lambda a: pytest.fail("ran"))
        monkeypatch.setitem(cli.COMMANDS, "convert", (cli.cmd_convert, lock_path))
        assert cli.main(cli.parse_args(["convert"])) == 0
    finally:
        lock.release(handle)
