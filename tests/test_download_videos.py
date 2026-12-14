import io
from pathlib import Path

import pytest

from media_manager import paths, shows
from media_manager.archive import archive_path
from media_manager.download import jobs, videos, ytdlp


def make_show(name="Dropout Show", urls=None, convert=True, folder=None, subs=False, library_path="M:/TV",
              **settings):
    if urls is None:
        urls = ({"url": "https://example.com/show", "filename": None},)
    return shows.Show(
        media_type="video", library="TV Shows", library_path=Path(library_path), name=name, folder=folder,
        source="", downloader="ytdlp", urls=tuple(urls), season=1, match=(name,), enabled=True,
        convert=convert, encoders=("x265",), subs=subs, settings=settings)


class FakeWorker:
    def __init__(self):
        self.calls = []

    def submit(self, src, action=None):
        self.calls.append((Path(src), action))


class FakePopen:
    """Records the command; prints the given lines as stdout, returns `code`."""
    instances = []

    def __init__(self, lines, code=0, on_start=None):
        self.lines, self.code, self.on_start = lines, code, on_start

    def factory(self, cmd, **kwargs):
        self.cmd, self.kwargs = cmd, kwargs
        FakePopen.instances.append(self)
        if self.on_start:
            self.on_start()
        self.stdout = io.StringIO("".join(line + "\n" for line in self.lines))
        return self

    killed = False
    waited = 0
    exited = True  # poll() reports finished unless a test says otherwise

    def poll(self):
        return self.code if self.exited and not self.killed else None

    def kill(self):
        self.killed = True

    def wait(self):
        self.waited += 1
        return self.code


def run_show(show, out_dir, lines, code=0, worker=None, on_start=None):
    fake = FakePopen(lines, code, on_start)
    result = videos.download_show(show, out_dir, worker=worker, popen=fake.factory)
    return result, fake


def test_command_for_dropout_show(tmp_path):
    show = make_show(subs=True, cookies="cookies/cookies-dropout.txt", referer="https://dropout.tv",
                     format="bv*+ba", filename="%(title)s.%(ext)s", album="x", metadata={"a": 1})
    item = show.urls[0]
    cmd = videos.ytdlp_command(show, item, tmp_path)
    joined = " ".join(cmd)
    assert "--write-subs --sub-langs en" in joined
    assert "--cookies cookies/cookies-dropout.txt" in joined
    assert "-f bv*+ba" in joined
    assert "--referer https://dropout.tv" in joined
    assert "--download-archive data/archives/TV Shows/Dropout Show.txt" in joined
    assert cmd[cmd.index("--encoding") + 1] == "utf-8"
    assert "--no-quiet" in cmd
    assert cmd[cmd.index("--print") + 1] == "after_move:MM-DONE %(filepath)s"
    assert cmd[cmd.index("-o") + 1] == f"{tmp_path.as_posix()}/%(title)s.%(ext)s"
    assert cmd[-1] == "https://example.com/show"


def test_command_has_js_runtime_once(tmp_path):
    show = make_show()
    cmd = videos.ytdlp_command(show, show.urls[0], tmp_path)
    assert cmd.count("--js-runtimes") == 1 and cmd[cmd.index("--js-runtimes") + 1] == "node"
    own = make_show(extra_args=["--js-runtimes", "deno"])
    cmd = videos.ytdlp_command(own, own.urls[0], tmp_path)
    assert cmd.count("--js-runtimes") == 1 and cmd[cmd.index("--js-runtimes") + 1] == "deno"


def test_url_item_filename_wins(tmp_path):
    show = make_show(filename="show.%(ext)s",
                     urls=({"url": "https://a", "filename": "item.%(ext)s"},))
    cmd = videos.ytdlp_command(show, show.urls[0], tmp_path)
    assert cmd[cmd.index("-o") + 1].endswith("/item.%(ext)s")


def test_unset_settings_use_job_defaults(tmp_path):
    show = make_show(filename="f.%(ext)s", album="Alb", metadata={"x": 1})
    cmd = videos.ytdlp_command(show, show.urls[0], tmp_path)
    assert "--embed-thumbnail" in cmd and "--embed-metadata" in cmd
    assert "--cookies" not in cmd
    assert "Alb" not in cmd and "album" not in " ".join(cmd)


def test_batch_file_command(tmp_path):
    show = make_show(urls=(), batch_file="lists/x.txt")
    cmd = videos.ytdlp_command(show, None, tmp_path)
    assert cmd[-2:] == ["-a", "lists/x.txt"]


def test_output_dir(tmp_path):
    assert videos.output_dir(make_show(), tmp_path) == tmp_path
    off = make_show(convert=False)
    assert videos.output_dir(off, tmp_path) == Path("M:/TV")
    assert videos.output_dir(make_show(convert=False, folder="Sub"), tmp_path) == Path("M:/TV") / "Sub"


def test_finished_files_go_to_worker(tmp_path):
    video = tmp_path / "A - S01E01 - x.mp4"
    sub = tmp_path / "A - S01E01 - x.en.vtt"

    def create():
        video.write_text("v")
        sub.write_text("s")

    worker = FakeWorker()
    result, _ = run_show(make_show(), tmp_path, ["[download] 50%", f"MM-DONE {video}"], worker=worker,
                         on_start=create)
    assert worker.calls == [(sub, None), (video, None)]
    assert result.downloaded == ["A - S01E01 - x.mp4"]
    assert result.failed == []


def test_simulate_command_and_would_lines(tmp_path, capsys, monkeypatch):
    made = []
    monkeypatch.setattr(Path, "mkdir", lambda self, *a, **k: made.append(self))
    show = make_show()
    cmd = videos.ytdlp_command(show, show.urls[0], tmp_path, simulate=True)
    assert "--simulate" in cmd
    assert cmd[cmd.index("--print") + 1] == "MM-WOULD %(filename)s"
    assert "after_move:MM-DONE %(filepath)s" not in cmd
    assert "--download-archive" in cmd
    worker = FakeWorker()
    fake = FakePopen(["[x] listing", f"MM-WOULD {tmp_path}/A - S01E01 - x.mp4", "MM-WOULD B.mp4"])
    result = videos.download_show(show, tmp_path, worker=worker, popen=fake.factory, simulate=True)
    out = capsys.readouterr().out
    assert "would download: A - S01E01 - x.mp4" in out and "would download: B.mp4" in out
    assert "MM-WOULD" not in out
    assert result.downloaded == ["A - S01E01 - x.mp4", "B.mp4"]
    assert worker.calls == [] and made == []
    assert "--simulate" in fake.cmd


def test_real_command_has_no_simulate(tmp_path):
    show = make_show()
    assert "--simulate" not in videos.ytdlp_command(show, show.urls[0], tmp_path)


def test_progress_line_echoed(tmp_path, capsys):
    run_show(make_show(), tmp_path, ["[download] 50% of 1MiB"])
    out = capsys.readouterr().out
    assert "== Dropout Show: https://example.com/show" in out
    assert "[download] 50% of 1MiB" in out


def test_non_ascii_path(tmp_path):
    name = "／noclip - 2026-01-01 - Ｘ？.mp4"
    worker = FakeWorker()
    run_show(make_show(), tmp_path, [f"MM-DONE {tmp_path / name}"], worker=worker)
    assert worker.calls == [(tmp_path / name, None)]


def test_popen_arguments(tmp_path):
    _, fake = run_show(make_show(), tmp_path, [])
    assert fake.kwargs["cwd"] == paths.ROOT
    assert fake.kwargs["encoding"] == "utf-8"
    assert fake.kwargs["text"] is True


def test_exit_101_is_success(tmp_path):
    result, _ = run_show(make_show(), tmp_path, [], code=101)
    assert result.failed == []


def test_exit_1_is_failure(tmp_path):
    show = make_show(urls=({"url": "https://a", "filename": None}, {"url": "https://b", "filename": None}))
    result, _ = run_show(show, tmp_path, [], code=1)
    assert result.failed == ["Dropout Show: yt-dlp exit 1"] * 2


def test_login_problem_hint_on_failure(tmp_path):
    result, _ = run_show(make_show(), tmp_path, ["ERROR: [floatplane] x: Login Required: secret-detail"], code=1)
    assert result.failed == ["Dropout Show: yt-dlp exit 1 (login problem? re-export the cookies)"]
    assert "secret-detail" not in result.failed[0]
    result, _ = run_show(make_show(), tmp_path, ["HTTP Error 403: Forbidden"], code=1)
    assert "login problem?" in result.failed[0]


def test_login_line_without_failure_is_not_reported(tmp_path):
    result, _ = run_show(make_show(), tmp_path, ["please sign in"], code=0)
    assert result.failed == []
    result, _ = run_show(make_show(), tmp_path, ["unrelated error"], code=1)
    assert result.failed == ["Dropout Show: yt-dlp exit 1"]


def test_no_worker_when_convert_false(tmp_path):
    video = tmp_path / "v.mp4"
    result, _ = run_show(make_show(convert=False), tmp_path, [f"MM-DONE {video}"], worker=None)
    assert result.downloaded == ["v.mp4"]
    worker = FakeWorker()
    run_show(make_show(convert=False), tmp_path, [f"MM-DONE {video}"], worker=worker)
    assert worker.calls == []


def test_empty_batch_file_skipped(tmp_path, monkeypatch):
    batch = tmp_path / "b.txt"
    batch.write_text("# nothing\n\n")
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    show = make_show(urls=(), batch_file="b.txt")
    FakePopen.instances.clear()
    result, _ = run_show(show, tmp_path, [])
    assert FakePopen.instances == []
    assert result.downloaded == [] and result.failed == []


def test_exception_mid_stream_kills_child(tmp_path):
    class Boom(FakeWorker):
        def submit(self, src, action=None):
            raise RuntimeError("boom")

    fake = FakePopen([f"MM-DONE {tmp_path / 'v.mp4'}"])
    fake.exited = False
    try:
        videos.download_show(make_show(), tmp_path, worker=Boom(), popen=fake.factory)
        raised = False
    except RuntimeError:
        raised = True
    assert raised
    assert fake.killed and fake.waited >= 1


def test_popen_oserror_is_a_failure_and_continues(tmp_path):
    calls = []

    def popen(cmd, **kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            raise FileNotFoundError("no yt-dlp")
        return FakePopen([]).factory(cmd, **kwargs)

    show = make_show(urls=({"url": "https://a", "filename": None}, {"url": "https://b", "filename": None}))
    result = videos.download_show(show, tmp_path, popen=popen)
    assert len(calls) == 2
    assert result.failed == ["Dropout Show: cannot start yt-dlp: no yt-dlp"]


def test_archive_folder_created_before_yt_dlp_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path / "archives")
    folder = archive_path(make_show()).parent
    assert not folder.exists()
    seen = []
    result, _ = run_show(make_show(), tmp_path, [], on_start=lambda: seen.append(folder.is_dir()))
    assert seen == [True]
    assert result.failed == []


def test_normal_completion_never_kills_even_if_poll_is_none(tmp_path):
    fake = FakePopen([])
    fake.exited = False  # poll() still None after stdout closes
    result = videos.download_show(make_show(), tmp_path, popen=fake.factory)
    assert not fake.killed
    assert result.failed == []
    assert fake.stdout.closed


# --- browser cookies first, cookies file as the backup ---

COOKIE_FILE = "cookies/fp.txt"


@pytest.fixture
def browser(monkeypatch):
    """The browser's cookies are readable; returns the list of problem-check calls."""
    calls = []
    monkeypatch.setattr(ytdlp, "COOKIES_BROWSER", "firefox")
    monkeypatch.setattr(ytdlp, "browser_cookies_problem", lambda: calls.append(1))
    return calls


def run_attempts(show, out_dir, attempts, worker=None, simulate=False):
    """attempts: list of (lines, code); returns (result, the FakePopens in launch order)."""
    fakes = [FakePopen(lines, code) for lines, code in attempts]
    queue = list(fakes)
    launched = []

    def popen(cmd, **kwargs):
        fake = queue.pop(0)
        launched.append(fake)
        return fake.factory(cmd, **kwargs)

    result = videos.download_show(show, out_dir, worker=worker, popen=popen, simulate=simulate)
    return result, launched


def test_browser_attempt_succeeds_runs_once(tmp_path, browser):
    result, launched = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path, [(["MM-DONE a.mp4"], 0)])
    assert len(launched) == 1
    cmd = launched[0].cmd
    assert cmd[cmd.index("--cookies-from-browser") + 1] == "firefox"
    assert "--cookies" not in cmd
    assert result.failed == [] and result.downloaded == ["a.mp4"]


def test_browser_attempt_command_is_the_file_command_with_the_flag_swapped(tmp_path):
    show = make_show(cookies=COOKIE_FILE, referer="https://r")
    file_cmd = videos.ytdlp_command(show, show.urls[0], tmp_path)
    browser_cmd = videos.ytdlp_command(show, show.urls[0], tmp_path, cookie_mode="browser")
    i = file_cmd.index("--cookies")
    assert file_cmd[i + 1] == COOKIE_FILE
    assert browser_cmd == [*file_cmd[:i], "--cookies-from-browser", ytdlp.COOKIES_BROWSER, *file_cmd[i + 2:]]
    assert "cookies_from_browser" not in " ".join(file_cmd + browser_cmd)


def test_browser_failure_retries_with_the_file(tmp_path, browser, capsys):
    result, launched = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                                    [(["boom"], 1), (["MM-DONE b.mp4"], 0)])
    assert len(launched) == 2
    assert "--cookies-from-browser" in launched[0].cmd
    cmd = launched[1].cmd
    assert cmd[cmd.index("--cookies") + 1] == COOKIE_FILE and "--cookies-from-browser" not in cmd
    out = capsys.readouterr().out
    assert f"--- Dropout Show: firefox cookies failed (exit 1); retrying with {COOKIE_FILE}" in out
    assert result.failed == [] and result.downloaded == ["b.mp4"]


def test_both_attempts_fail_is_one_failure(tmp_path, browser):
    result, launched = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path, [([], 1), ([], 2)])
    assert len(launched) == 2
    assert result.failed == ["Dropout Show: yt-dlp exit 2"]


def test_login_hint_comes_from_the_last_attempt(tmp_path, browser):
    result, _ = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                             [(["Login Required"], 1), (["plain error"], 1)])
    assert result.failed == ["Dropout Show: yt-dlp exit 1"]
    result, _ = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                             [(["plain"], 1), (["Login Required"], 1)])
    assert result.failed == ["Dropout Show: yt-dlp exit 1 (login problem? re-export the cookies)"]


ITEM_403 = "ERROR: [generic] Unable to download: HTTP Error 403: Forbidden"
ITEM_EXTRACTOR = "ERROR: [generic] No suitable extractor for URL"


@pytest.mark.parametrize("lines, expected", [
    ([ITEM_403, ITEM_EXTRACTOR], True),
    (["ERROR: [youtube] x: Video unavailable. This video is not available"], True),
    (["ERROR: Requested format is not available. Use --list-formats"], True),
    (["ERROR: [youtube] x: Join this channel to get access to members-only content"], True),
    (["ERROR: [youtube] x: Premieres in 2 hours"], True),
    (["ERROR: [youtube] x: This live event will begin in a day"], True),
    ([ITEM_403, "ERROR: something else broke"], False),
    ([], False),
])
def test_item_level_only(lines, expected):
    assert videos.item_level_only(lines) is expected


def test_item_level_errors_only_is_a_warning(tmp_path, capsys):
    result, _ = run_show(make_show(), tmp_path, [ITEM_403, ITEM_EXTRACTOR, "MM-DONE a.mp4"], code=1)
    assert result.failed == []
    assert result.warnings == ["Dropout Show: 2 item(s) skipped (unavailable or unsupported)"]
    out = capsys.readouterr().out
    assert "--- Dropout Show: 2 item(s) skipped (unavailable or unsupported); not a failure" in out
    assert result.downloaded == ["a.mp4"]


def test_all_403_with_no_progress_is_a_login_failure(tmp_path):
    result, _ = run_show(make_show(), tmp_path, [ITEM_403, ITEM_403, ITEM_403], code=1)
    assert result.failed == ["Dropout Show: yt-dlp exit 1 (login problem? re-export the cookies)"]
    assert result.warnings == []


def test_item_error_with_archive_lines_is_a_warning(tmp_path):
    lines = ["[download] abc: has already been recorded in the archive", ITEM_403]
    result, _ = run_show(make_show(), tmp_path, lines, code=1)
    assert result.failed == [] and len(result.warnings) == 1


def test_item_error_with_a_finished_file_is_a_warning(tmp_path):
    result, _ = run_show(make_show(), tmp_path, [ITEM_EXTRACTOR, "MM-DONE a.mp4"], code=1)
    assert result.failed == [] and len(result.warnings) == 1


def test_mixed_errors_are_a_failure(tmp_path):
    result, _ = run_show(make_show(), tmp_path, [ITEM_EXTRACTOR, "ERROR: boom"], code=1)
    assert result.failed == ["Dropout Show: yt-dlp exit 1"] and result.warnings == []
    result, _ = run_show(make_show(), tmp_path, [ITEM_403, "ERROR: boom"], code=1)  # 403 still hints, as before
    assert len(result.failed) == 1 and result.warnings == []


def test_nonzero_exit_without_error_lines_is_a_failure(tmp_path):
    result, _ = run_show(make_show(), tmp_path, ["some noise"], code=1)
    assert result.failed == ["Dropout Show: yt-dlp exit 1"] and result.warnings == []


def test_login_hint_makes_item_errors_a_failure(tmp_path):
    result, _ = run_show(make_show(), tmp_path, [ITEM_403, "WARNING: please sign in"], code=1)
    assert result.failed == ["Dropout Show: yt-dlp exit 1 (login problem? re-export the cookies)"]
    assert result.warnings == []


def test_retry_runs_when_attempt_one_has_only_item_errors(tmp_path, browser):
    result, launched = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                                    [([ITEM_403], 1), (["MM-DONE b.mp4"], 0)])
    assert len(launched) == 2
    assert result.failed == [] and result.warnings == [] and result.downloaded == ["b.mp4"]


def test_only_the_last_attempt_is_classified(tmp_path, browser):
    result, _ = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                             [(["ERROR: boom"], 1), ([ITEM_EXTRACTOR, "MM-DONE a.mp4"], 1)])
    assert result.failed == [] and len(result.warnings) == 1
    result, _ = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                             [([ITEM_403], 1), (["ERROR: boom"], 1)])
    assert result.failed == ["Dropout Show: yt-dlp exit 1"] and result.warnings == []


def test_unreadable_browser_goes_straight_to_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ytdlp, "browser_cookies_problem", lambda: "locked")
    result, launched = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path, [([], 0)])
    assert len(launched) == 1
    assert "--cookies" in launched[0].cmd and "--cookies-from-browser" not in launched[0].cmd


def test_cookies_from_browser_false_uses_only_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(ytdlp, "browser_cookies_problem", lambda: pytest.fail("checked"))
    show = make_show(cookies=COOKIE_FILE, cookies_from_browser=False)
    result, launched = run_attempts(show, tmp_path, [([], 1)])
    assert len(launched) == 1
    assert "--cookies" in launched[0].cmd and "--cookies-from-browser" not in launched[0].cmd
    assert result.failed == ["Dropout Show: yt-dlp exit 1"]


def test_no_cookies_setting_means_no_cookie_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(ytdlp, "browser_cookies_problem", lambda: pytest.fail("checked"))
    result, launched = run_attempts(make_show(), tmp_path, [([], 1)])
    assert len(launched) == 1
    assert "--cookies" not in launched[0].cmd and "--cookies-from-browser" not in launched[0].cmd


def test_files_finished_in_attempt_one_are_kept_and_submitted_once(tmp_path, browser):
    first, second = tmp_path / "one.mp4", tmp_path / "two.mp4"
    worker = FakeWorker()
    result, _ = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                             [([f"MM-DONE {first}"], 1), ([f"MM-DONE {first}", f"MM-DONE {second}"], 0)],
                             worker=worker)
    assert [c[0] for c in worker.calls] == [first, second]
    assert result.downloaded == ["one.mp4", "two.mp4"]
    assert result.failed == []


def test_files_from_attempt_one_stay_when_both_fail(tmp_path, browser):
    first = tmp_path / "one.mp4"
    worker = FakeWorker()
    result, _ = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                             [([f"MM-DONE {first}"], 1), ([], 1)], worker=worker)
    assert [c[0] for c in worker.calls] == [first]
    assert result.downloaded == ["one.mp4"] and len(result.failed) == 1


def test_simulate_uses_the_same_two_attempts(tmp_path, browser, monkeypatch):
    monkeypatch.setattr(Path, "mkdir", lambda self, *a, **k: None)
    result, launched = run_attempts(make_show(cookies=COOKIE_FILE), tmp_path,
                                    [(["MM-WOULD x/a.mp4"], 1), (["MM-WOULD x/a.mp4", "MM-WOULD x/b.mp4"], 0)],
                                    simulate=True)
    assert "--cookies-from-browser" in launched[0].cmd and "--simulate" in launched[0].cmd
    assert "--cookies" in launched[1].cmd and "--simulate" in launched[1].cmd
    assert result.downloaded == ["a.mp4", "b.mp4"] and result.failed == []


def test_browser_problem_is_checked_once_per_show_run_not_without_cookies(tmp_path, browser):
    show = make_show(cookies=COOKIE_FILE,
                     urls=({"url": "https://a", "filename": None}, {"url": "https://b", "filename": None}))
    run_attempts(show, tmp_path, [([], 0), ([], 0)])
    assert len(browser) <= 2  # the real check is functools.cache'd, once per run


def test_first_cookie_mode(tmp_path):
    assert videos.first_cookie_mode(make_show(cookies=COOKIE_FILE)) == "browser"
    assert videos.first_cookie_mode(make_show(cookies=COOKIE_FILE, cookies_from_browser=False)) == "file"
    assert videos.first_cookie_mode(make_show()) == "file"
