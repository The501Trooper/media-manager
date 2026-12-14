import os

import pytest
import yt_dlp

from media_manager.download import ytdlp as yd

PUBLIC = {"id": "abcdefghijk", "availability": "public", "live_status": "not_live", "title": "T"}


def fake_ydl(info=None, error=None, create_files=()):
    class Fake:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download):
            if error:
                raise error
            match_filter = self.opts.get("match_filter")
            if match_filter and match_filter(info, incomplete=False):
                return info
            for name in create_files:
                staging = os.path.dirname(self.opts["outtmpl"]["default"])
                open(os.path.join(staging, name), "w").close()
            return info

    return Fake


def test_format_selector():
    selector = yd.format_selector(720)
    assert selector.count("height<=720") == 4
    assert selector.startswith("bv*[height<=720][vcodec^=avc1]+ba[acodec^=mp4a]")


def test_build_options(tmp_path):
    opts = yd.build_options(str(tmp_path), 1080)
    assert opts["outtmpl"]["default"] == os.path.join(str(tmp_path), "%(id)s.%(ext)s")
    assert opts["writeinfojson"] and opts["writethumbnail"] and opts["noplaylist"]
    assert opts["merge_output_format"] == "mp4/mkv"
    assert "node" in opts["js_runtimes"]
    assert opts["extractor_args"]["youtube"]["lang"] == ["en"]
    assert opts["quiet"] is True
    # yt-dlp's default 'only_download' swallows download errors (e.g. HTTP 403),
    # hiding the real message behind "no video file in staging".
    assert opts["ignoreerrors"] is False
    assert any(pp["key"] == "FFmpegThumbnailsConvertor" and pp["format"] == "jpg" for pp in opts["postprocessors"])


def test_download_success(tmp_path):
    fake = fake_ydl(PUBLIC, create_files=["abcdefghijk.mp4", "abcdefghijk.jpg", "abcdefghijk.info.json"])
    result = yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=fake)
    assert result.status == "downloaded"
    assert result.video_file == os.path.join(str(tmp_path), "abcdefghijk.mp4")
    assert result.thumbnail_file == os.path.join(str(tmp_path), "abcdefghijk.jpg")
    assert result.info is PUBLIC


def test_download_webm_without_thumbnail(tmp_path):
    fake = fake_ydl(PUBLIC, create_files=["abcdefghijk.webm"])
    result = yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=fake)
    assert result.status == "downloaded"
    assert result.video_file.endswith(".webm")
    assert result.thumbnail_file is None


def test_filter_skips_members_only(tmp_path):
    info = {**PUBLIC, "availability": "subscriber_only"}
    result = yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=fake_ydl(info, create_files=["abcdefghijk.mp4"]))
    assert (result.status, result.reason) == ("skipped", "members_only")
    assert not os.listdir(tmp_path)


def test_filter_skips_upcoming(tmp_path):
    info = {**PUBLIC, "live_status": "is_upcoming"}
    result = yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=fake_ydl(info))
    assert (result.status, result.reason) == ("skipped", "upcoming")


def test_classified_error_is_skip(tmp_path):
    error = yt_dlp.utils.DownloadError("ERROR: [youtube] x: Join this channel to get access to members-only content")
    result = yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=fake_ydl(error=error))
    assert (result.status, result.reason) == ("skipped", "members_only")


def test_unknown_error_is_failure(tmp_path):
    error = yt_dlp.utils.DownloadError("ERROR: HTTP Error 403: Forbidden")
    result = yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=fake_ydl(error=error))
    assert result.status == "failed"
    assert "403" in result.reason


def test_missing_file_is_failure(tmp_path):
    result = yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=fake_ydl(PUBLIC))
    assert result.status == "failed"
    assert "no video file" in result.reason


def test_build_options_cookies(tmp_path):
    assert yd.build_options(str(tmp_path), 1080).get("cookiesfrombrowser") is None
    assert yd.build_options(str(tmp_path), 1080, ["--cookies-from-browser", "firefox"])["cookiesfrombrowser"][0] == "firefox"
    assert yd.build_options(str(tmp_path), 1080, ["--cookies", "c.txt"])["cookiefile"] == "c.txt"


@pytest.fixture
def cookies_file(tmp_path, monkeypatch):
    path = tmp_path / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n")
    monkeypatch.setattr(yd, "COOKIES_FILE", str(path))
    return str(path)


REAL_BROWSER_COOKIES_PROBLEM = yd.browser_cookies_problem


@pytest.fixture(autouse=True)
def no_cookies_file(tmp_path, monkeypatch):
    """Keep tests away from the real cookies.txt and browser; tests opt in to either."""
    monkeypatch.setattr(yd, "COOKIES_FILE", str(tmp_path / "missing.txt"))
    monkeypatch.setattr(yd, "browser_cookies_problem", lambda: None)
    monkeypatch.setattr(yd, "_anonymous_blocked", False)
    monkeypatch.setattr(yd, "TRY_WITHOUT_COOKIES", True)


def recording_ydl(attempt_for_source):
    """A fake YoutubeDL class picking each attempt's fake by its cookie source ("file", "browser" or None)."""
    calls = []

    def make(opts):
        browser = opts.get("cookiesfrombrowser")
        source = "browser" if browser else ("file" if opts.get("cookiefile") else None)
        calls.append(source)
        return attempt_for_source(source)(opts)

    return make, calls


AGE_GATED = {**PUBLIC, "availability": "needs_auth", "age_limit": 18}
AGE_ERROR = yt_dlp.utils.DownloadError(
    "ERROR: [youtube] abcdefghijk: Sign in to confirm your age. This video may be inappropriate for some users.")


def staging_dir(tmp_path):
    path = tmp_path / "staging"
    path.mkdir()
    return str(path)


def test_public_video_uses_no_cookies(tmp_path, cookies_file):
    make, calls = recording_ydl(lambda source: fake_ydl(PUBLIC, create_files=["abcdefghijk.mp4"]))
    assert yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make).status == "downloaded"
    assert calls == [None]


def test_age_restricted_unlocked_by_browser(tmp_path, cookies_file):
    make, calls = recording_ydl(lambda source: fake_ydl(AGE_GATED, create_files=["abcdefghijk.mp4"] if source else ()))
    assert yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make).status == "downloaded"
    assert calls == [None, "browser"]


def test_age_gate_with_browser_falls_back_to_cookie_file(tmp_path, cookies_file):
    make, calls = recording_ydl(
        lambda source: fake_ydl(AGE_GATED, create_files=["abcdefghijk.mp4"]) if source == "file" else fake_ydl(error=AGE_ERROR))
    assert yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make).status == "downloaded"
    assert calls == [None, "browser", "file"]


def test_without_cookie_file_age_restricted_retries_with_browser(tmp_path, no_cookies_file):
    make, calls = recording_ydl(lambda source: fake_ydl(AGE_GATED, create_files=["abcdefghijk.mp4"] if source else ()))
    assert yd.download_video("abcdefghijk", str(tmp_path), 1080, youtube_dl=make).status == "downloaded"
    assert calls == [None, "browser"]


def test_age_gate_blocked_by_every_source_is_skip(tmp_path, cookies_file):
    make, calls = recording_ydl(lambda source: fake_ydl(error=AGE_ERROR))
    result = yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make)
    assert (result.status, result.reason) == ("skipped", "age_restricted")
    assert calls == [None, "browser", "file"]


def test_members_only_is_not_retried_with_cookies(tmp_path, cookies_file):
    make, calls = recording_ydl(lambda source: fake_ydl({**PUBLIC, "availability": "subscriber_only"}))
    assert yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make).reason == "members_only"
    assert calls == [None]


def test_cookie_export_is_never_modified(tmp_path, cookies_file):
    """yt-dlp writes its cookie jar back to the file it was given; that must be a copy."""
    original = open(cookies_file).read()
    seen = {}

    def make(opts):
        if not opts.get("cookiefile"):
            return fake_ydl(error=AGE_ERROR)(opts)
        seen["cookiefile"] = opts["cookiefile"]
        with open(opts["cookiefile"], "w") as f:
            f.write("signed-out cookies")
        return fake_ydl(PUBLIC, create_files=["abcdefghijk.mp4"])(opts)

    staging = staging_dir(tmp_path)
    assert yd.download_video("abcdefghijk", staging, 1080, youtube_dl=make).status == "downloaded"
    assert seen["cookiefile"] != cookies_file
    assert open(cookies_file).read() == original
    assert not os.path.exists(seen["cookiefile"])


def test_unreadable_browser_cookies_go_straight_to_cookie_file(tmp_path, cookies_file, monkeypatch):
    monkeypatch.setattr(yd, "browser_cookies_problem", lambda: "Could not copy Chrome cookie database")
    make, calls = recording_ydl(lambda source: fake_ydl(error=AGE_ERROR))
    result = yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make)
    assert (result.status, result.reason) == ("skipped", "age_restricted")
    assert calls == [None, "file"]


def test_browser_cookies_checked_once(monkeypatch, capsys):
    attempts = []

    def failing(browser, **kwargs):
        attempts.append(browser)
        raise yt_dlp.utils.DownloadError("Could not copy Chrome cookie database")

    monkeypatch.setattr(yt_dlp.cookies, "extract_cookies_from_browser", failing)
    REAL_BROWSER_COOKIES_PROBLEM.cache_clear()
    try:
        assert "Could not copy" in REAL_BROWSER_COOKIES_PROBLEM()
        assert "Could not copy" in REAL_BROWSER_COOKIES_PROBLEM()
    finally:
        REAL_BROWSER_COOKIES_PROBLEM.cache_clear()
    assert attempts == [yd.COOKIES_BROWSER]
    assert capsys.readouterr().out.count("WARNING") == 1


def netscape_cookies(tmp_path, *names):
    lines = ["# Netscape HTTP Cookie File"]
    lines += [f".youtube.com\tTRUE\t/\tTRUE\t4102444800\t{name}\tvalue" for name in names]
    path = tmp_path / "export.txt"
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def test_cookies_file_problem(tmp_path):
    assert yd.cookies_file_problem(netscape_cookies(tmp_path, "LOGIN_INFO", "SAPISID")) is None
    assert "not signed in" in yd.cookies_file_problem(netscape_cookies(tmp_path, "__Secure-3PSID"))
    assert yd.cookies_file_problem(str(tmp_path / "missing.txt")) is None


def test_pick_avatar_url():
    thumbs = [
        {"id": "0", "url": "banner", "width": 2560, "height": 424},
        {"id": "7", "url": "square900", "width": 900, "height": 900},
        {"id": "avatar_uncropped", "url": "avatar"},
    ]
    assert yd.pick_avatar_url(thumbs) == "avatar"
    assert yd.pick_avatar_url(thumbs[:2]) == "square900"
    assert yd.pick_avatar_url(thumbs[:1]) is None
    assert yd.pick_avatar_url([]) is None


def test_fetch_channel_info():
    info = {"description": "Tech news", "thumbnails": [{"id": "avatar_uncropped", "url": "avatar"}]}
    assert yd.fetch_channel_info("https://www.youtube.com/channel/UC1", youtube_dl=fake_ydl(info)) == ("Tech news", "avatar")


BOT_CHECK = yt_dlp.utils.DownloadError(
    "ERROR: [youtube] abcdefghijk: Sign in to confirm you’re not a bot. This helps protect our community.")


def warning_ydl(warnings, error):
    """A fake YoutubeDL that sends warnings to the configured logger, then fails."""
    class Fake:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download):
            for message in warnings:
                self.opts["logger"].warning(message)
            raise error

    return Fake


def test_bot_check_is_blocked_not_failed(tmp_path, cookies_file):
    result = yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=warning_ydl([], BOT_CHECK))
    assert result.status == "blocked"
    assert "bot check" in result.reason


def test_bot_check_with_rotated_cookies_says_to_reexport(tmp_path, cookies_file):
    rotated = "[youtube] The provided YouTube account cookies are no longer valid. They have likely been rotated"
    result = yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=warning_ydl([rotated], BOT_CHECK))
    assert result.status == "blocked"
    assert "cookies.txt has expired" in result.reason and "re-export" in result.reason


def test_bot_check_without_cookie_file_says_to_export(tmp_path, no_cookies_file):
    result = yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=warning_ydl([], BOT_CHECK))
    assert result.status == "blocked"
    assert "no cookies file" in result.reason


def test_bot_check_without_cookies_is_passed_with_browser(tmp_path, cookies_file):
    make, calls = recording_ydl(
        lambda source: fake_ydl(PUBLIC, create_files=["abcdefghijk.mp4"]) if source else warning_ydl([], BOT_CHECK))
    assert yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make).status == "downloaded"
    assert calls == [None, "browser"]


def test_bot_check_without_cookies_skips_that_attempt_for_the_rest_of_the_run(tmp_path, cookies_file):
    make, calls = recording_ydl(
        lambda source: fake_ydl(PUBLIC, create_files=["abcdefghijk.mp4"]) if source == "file" else warning_ydl([], BOT_CHECK))
    staging = staging_dir(tmp_path)
    assert yd.download_video("abcdefghijk", staging, 1080, youtube_dl=make).status == "downloaded"
    assert yd.download_video("abcdefghijk", staging, 1080, youtube_dl=make).status == "downloaded"
    assert calls == [None, "browser", "file", "browser", "file"]


def test_without_cookies_switched_off_starts_with_browser(tmp_path, cookies_file, monkeypatch):
    monkeypatch.setattr(yd, "TRY_WITHOUT_COOKIES", False)
    make, calls = recording_ydl(lambda source: fake_ydl(PUBLIC, create_files=["abcdefghijk.mp4"]))
    assert yd.download_video("abcdefghijk", staging_dir(tmp_path), 1080, youtube_dl=make).status == "downloaded"
    assert calls == ["browser"]
