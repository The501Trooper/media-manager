import pytest

from media_manager import alerts, cli, paths, run

ORDER = ["update", "sort", "podcasts", "download", "convert"]  # the converting steps last
LOCKS = {"update": paths.JOBS_LOCK, "sort": paths.LIBRARY_LOCK, "download": paths.DOWNLOAD_LOCK,
         "podcasts": paths.PODCASTS_LOCK, "convert": paths.CONVERT_LOCK}


class Env:
    def __init__(self):
        self.calls = []        # (step, args) in call order
        self.events = []       # ("acquire"/"release", lock) and ("run", step)
        self.held = set()      # locks another process holds
        self.sent = []         # (type, message, program) of the summary
        self.behaviour = {}    # step -> callable(args) -> exit code
        self.libraries = []    # library folders of the enabled shows

    def handler(self, step):
        def call(args):
            self.calls.append((step, args))
            self.events.append(("run", step))
            return self.behaviour.get(step, lambda a: 0)(args)
        return call

    def commands(self):
        return {step: (self.handler(step), LOCKS[step]) for step in ORDER}

    def acquire(self, path):
        if path in self.held:
            return None
        self.events.append(("acquire", path))
        return path

    def release(self, handle):
        self.events.append(("release", handle))

    def go(self, print_only=False):
        return run.run_all(print_only=print_only, commands=self.commands(), acquire=self.acquire,
                           release=self.release, send=lambda t, m, p: self.sent.append((t, m, p)),
                           libraries=lambda: self.libraries)


@pytest.fixture
def env():
    return Env()


def test_steps_run_in_order_with_defaults(env):
    assert env.go() == 0
    assert [s for s, _ in env.calls] == ORDER
    args = dict(env.calls)
    assert args["sort"].plex is True
    assert args["download"].print_only is False and args["download"].only is None
    assert args["download"].no_convert is False and args["download"].time_budget is True
    assert args["convert"].print_only is False
    assert args["convert"].time_budget is True  # only run's convert step has the time budget
    assert env.sent == []


def test_each_step_under_its_lock_released_right_after(env):
    env.go()
    expected = []
    for step in ORDER:
        expected += [("acquire", LOCKS[step]), ("run", step), ("release", LOCKS[step])]
    assert env.events == expected


def test_held_lock_skips_step_without_failing(env, capsys):
    env.held.add(paths.DOWNLOAD_LOCK)
    assert env.go() == 0
    assert [s for s, _ in env.calls] == ["update", "sort", "podcasts", "convert"]
    assert "--- download: another run holds download.lock; skipped" in capsys.readouterr().out
    assert env.sent == []


def test_unreachable_library_runs_only_update_and_alerts(env, tmp_path, capsys):
    gone = tmp_path / "gone"
    env.libraries = [tmp_path, gone]
    assert env.go() == 1
    assert [s for s, _ in env.calls] == ["update"]
    out = capsys.readouterr().out
    roots = f"{gone.anchor} (missing: {gone})"
    assert f"--- Library drive unreachable: {roots}" in out
    for step in ("sort", "download", "podcasts", "convert"):
        assert f"--- {step}: skipped, library drive unreachable" in out
    (type, message, program), = env.sent
    assert (type, program) == ("Error", "Media Manager - Library drive")
    assert message.splitlines()[0] == f"Unreachable: {roots}"


def test_each_distinct_library_is_checked_once(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(run.os.path, "isdir", lambda p: seen.append(p) or False)
    shared, other = tmp_path / "YouTube", tmp_path / "Podcasts"
    roots, missing = run.unreachable_roots([shared, shared, other, shared])
    assert seen == [str(shared), str(other)]
    assert missing == [str(shared), str(other)] and roots == [tmp_path.anchor]


def test_reachable_libraries_run_everything(env, tmp_path):
    env.libraries = [tmp_path]
    assert env.go() == 0
    assert [s for s, _ in env.calls] == ORDER


def test_unreachable_library_only_warns_in_print(env, tmp_path, capsys):
    env.libraries = [tmp_path / "gone"]
    assert env.go(print_only=True) == 0
    assert [s for s, _ in env.calls] == ["podcasts", "download", "convert"]
    assert "--- Library drive unreachable: " in capsys.readouterr().out
    assert env.sent == []


def test_headers_printed(env, capsys):
    env.go()
    out = capsys.readouterr().out
    for step in ORDER:
        assert f"===== {step} =====" in out


def test_crash_does_not_stop_later_steps(env, capsys):
    def boom(args):
        raise RuntimeError("yt-dlp exploded")
    env.behaviour["download"] = boom
    assert env.go() == 1
    assert [s for s, _ in env.calls] == ORDER
    assert ("release", paths.DOWNLOAD_LOCK) in env.events
    assert "Traceback" in capsys.readouterr().out
    assert env.sent == [("Error", "Crashed: yt-dlp exploded", "Media Manager - Download")]


def test_each_failing_step_sends_its_own_alert(env, monkeypatch):
    sent_directly = []
    monkeypatch.setattr(alerts, "ENABLED", True)
    monkeypatch.setattr(alerts, "TOPIC", "t")
    monkeypatch.setattr(alerts.urllib.request, "urlopen", lambda *a, **k: sent_directly.append(a))

    def podcasts(args):
        cli.notify("Error", alerts.listing("2 problem(s)", ["a", "b"]), "Podcasts")
        return 1

    def convert(args):
        cli.notify("Success", "Converted 3", "Convert")
        return 0
    env.behaviour.update(podcasts=podcasts, convert=convert, update=lambda a: 1)
    assert env.go() == 1
    assert sent_directly == []
    assert env.sent == [
        ("Error", "Exited with code 1; see the newest logs\\run-*.log", "Media Manager - Update"),
        ("Error", "2 problem(s):\n• a\n• b", "Media Manager - Podcasts"),
    ]


def test_two_error_alerts_in_one_step_share_its_alert(env):
    def download(args):
        cli.notify("Error", "first", "Download")
        cli.notify("Error", "second", "Download")
        return 1
    env.behaviour["download"] = download
    env.go()
    assert env.sent == [("Error", "first\n\nsecond", "Media Manager - Download")]


def test_success_and_warnings_send_nothing(env):
    env.behaviour["sort"] = lambda a: cli.notify("Success", "sorted", "YouTube Sorter") or 0
    env.behaviour["convert"] = lambda a: cli.notify("Warning", "meh", "Convert") or 0
    assert env.go() == 0
    assert env.sent == []


def test_nothing_happened_sends_nothing(env):
    assert env.go() == 0
    assert env.sent == []


def test_sort_auth_error_with_exit_zero_is_error(env):
    env.behaviour["sort"] = lambda a: cli.notify("Error", "Need to sign in to YouTube API") or 0
    assert env.go() == 0
    assert env.sent == [("Error", "Need to sign in to YouTube API", "Media Manager - Sort")]


def test_exit_code_is_max(env):
    env.behaviour["update"] = lambda a: 1
    env.behaviour["convert"] = lambda a: 2
    assert env.go() == 2
    assert [p for _, _, p in env.sent] == ["Media Manager - Update", "Media Manager - Convert"]


def test_held_lock_alone_sends_nothing(env):
    env.held.add(paths.CONVERT_LOCK)
    env.go()
    assert env.sent == []


def test_ctrl_c_exits_130_without_alert(env):
    def interrupt(args):
        raise KeyboardInterrupt
    env.behaviour["download"] = interrupt
    env.behaviour["sort"] = lambda a: cli.notify("Error", "x") or 0
    assert env.go() == 130
    assert [s for s, _ in env.calls] == ["update", "sort", "podcasts", "download"]
    assert ("release", paths.DOWNLOAD_LOCK) in env.events
    assert env.sent == []


def test_long_alert_is_truncated(env):
    def noisy(args):
        cli.notify("Error", alerts.listing("200 problem(s)", [f"problem number {i} " + "x" * 40
                                                               for i in range(200)]), "Podcasts")
        return 1
    env.behaviour["podcasts"] = noisy
    env.go()
    (_, message, _), = env.sent
    assert len(message) <= 3500
    assert message.splitlines()[-1].startswith("… (+")


def test_print_mode_previews_only(env, capsys):
    assert env.go(print_only=True) == 0
    assert [s for s, _ in env.calls] == ["podcasts", "download", "convert"]
    assert all(a.print_only for _, a in env.calls)
    assert [e for e in env.events if e[0] != "run"] == []
    assert "sort --plex: skipped in --print" in capsys.readouterr().out
    assert env.sent == []


def test_print_mode_sends_nothing_even_on_errors(env):
    env.behaviour["download"] = lambda a: cli.notify("Error", "x", "Download") or 1
    assert env.go(print_only=True) == 1
    assert env.sent == []


def test_cmd_run_registered_with_run_lock():
    handler, lock_path = cli.COMMANDS["run"]
    assert handler is cli.cmd_run and lock_path == paths.RUN_LOCK
    assert paths.RUN_LOCK == paths.LOCKS / "run.lock"
    assert cli.parse_args(["run", "--print"]).print_only is True
    assert cli.parse_args(["run"]).print_only is False
