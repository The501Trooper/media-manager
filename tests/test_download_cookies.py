from pathlib import Path

import pytest

from media_manager import shows
from media_manager.download import cookies, ytdlp


@pytest.fixture(autouse=True)
def browser_jar(monkeypatch):
    """The browser holds no cookies unless a test sets `jar`; never touches a real profile."""
    jar = {"cookies": None}
    monkeypatch.setattr(ytdlp, "COOKIES_BROWSER", "firefox")
    monkeypatch.setattr(cookies, "_browser_cookies", lambda: jar["cookies"])
    return jar


HEADER = "# Netscape HTTP Cookie File\n"
SECRET = "s%3Asupersecretvalue123"


def make_show(url="https://www.floatplane.com/channel/linustechtips/home/fpexclusive", **settings):
    return shows.Show(
        media_type="video", library="Floatplane", library_path=Path("M:/FP"), name="FP", folder=None,
        source="", downloader="ytdlp", urls=({"url": url, "filename": None},), season=1, match=("FP",),
        enabled=True, convert=True, encoders=("x265",), subs=False, settings=settings)


def cookie_file(tmp_path, *lines):
    path = tmp_path / "cookies.txt"
    path.write_text(HEADER + "".join(line + "\n" for line in lines), encoding="utf-8")
    return str(path)


def fields(domain, name, value=SECRET, prefix=""):
    flag = "TRUE" if domain.startswith(".") else "FALSE"
    return "\t".join([prefix + domain, flag, "/", "TRUE", "0", name, value])


def test_other_site_needs_no_login():
    assert cookies.login_problem(make_show("https://example.com/x")) is None


def test_no_cookies_setting():
    assert cookies.login_problem(make_show()) == (
        "FP: no cookies file set; export your floatplane.com cookies and set cookies:")


def test_missing_file(tmp_path):
    path = str(tmp_path / "nope.txt")
    assert cookies.login_problem(make_show(cookies=path, cookies_from_browser=False)) == (
        f"FP: {path} not found; export your floatplane.com cookies to it")


def test_file_without_the_cookie(tmp_path):
    path = cookie_file(tmp_path, fields(".floatplane.com", "other"), fields(".example.com", "sails.sid"))
    problem = cookies.login_problem(make_show(cookies=path, cookies_from_browser=False))
    assert problem == (f"FP: {path} has no floatplane.com login (sails.sid); "
                       "export your floatplane.com cookies to it")
    assert SECRET not in problem


def test_malformed_line_does_not_hide_a_good_cookie(tmp_path):
    path = cookie_file(tmp_path, "this line is garbage", "a\tb\tc", fields(".floatplane.com", "sails.sid"))
    assert cookies.login_problem(make_show(cookies=path)) is None


def test_cookie_present(tmp_path):
    path = cookie_file(tmp_path, fields(".floatplane.com", "sails.sid"))
    assert cookies.login_problem(make_show(cookies=path)) is None


def test_httponly_prefix_is_read(tmp_path):
    path = cookie_file(tmp_path, fields(".floatplane.com", "sails.sid", prefix="#HttpOnly_"))
    assert cookies.login_problem(make_show(cookies=path)) is None


def test_expired_cookie_still_counts(tmp_path):
    line = "\t".join([".floatplane.com", "TRUE", "/", "TRUE", "1000", "sails.sid", SECRET])
    assert cookies.login_problem(make_show(cookies=cookie_file(tmp_path, line))) is None


def test_garbage_file_is_a_problem_not_a_crash(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("not a cookie file\n", encoding="utf-8")
    assert "no floatplane.com login" in cookies.login_problem(make_show(cookies=str(path)))


def test_undecodable_bytes_are_a_problem_not_a_crash(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_bytes(b"\x81\x8d\x8f\x90\n")
    problem = cookies.login_problem(make_show(cookies=str(path)))
    assert "no floatplane.com login (sails.sid)" in problem
    assert "\x81" not in problem


def test_lookalike_domain_does_not_count(tmp_path):
    path = cookie_file(tmp_path, fields(".evilfloatplane.com", "sails.sid"))
    assert "no floatplane.com login" in cookies.login_problem(make_show(cookies=path))


def test_subdomain_counts(tmp_path):
    path = cookie_file(tmp_path, fields("www.floatplane.com", "sails.sid"))
    assert cookies.login_problem(make_show(cookies=path)) is None


def test_login_in_the_browser_only(tmp_path, browser_jar):
    browser_jar["cookies"] = frozenset({("sails.sid", ".floatplane.com")})
    assert cookies.login_problem(make_show(cookies=str(tmp_path / "missing.txt"))) is None
    path = cookie_file(tmp_path, fields(".example.com", "x"))
    assert cookies.login_problem(make_show(cookies=path)) is None


def test_login_in_the_file_only(tmp_path, browser_jar):
    browser_jar["cookies"] = frozenset({("other", ".floatplane.com"), ("sails.sid", ".example.com")})
    path = cookie_file(tmp_path, fields(".floatplane.com", "sails.sid"))
    assert cookies.login_problem(make_show(cookies=path)) is None


def test_login_in_neither_names_both(tmp_path):
    path = cookie_file(tmp_path, fields(".floatplane.com", "other", value=SECRET))
    problem = cookies.login_problem(make_show(cookies=path))
    assert problem == (f"FP: no floatplane.com login (sails.sid) in firefox cookies or {path}; "
                       f"sign in to floatplane.com in firefox or export your cookies to {path}")
    assert SECRET not in problem


def test_missing_file_and_no_browser_login(tmp_path):
    path = str(tmp_path / "nope.txt")
    assert cookies.login_problem(make_show(cookies=path)) == (
        f"FP: no floatplane.com login (sails.sid) in firefox cookies or {path} (not found); "
        f"sign in to floatplane.com in firefox or export your cookies to {path}")


def test_browser_is_ignored_when_disabled(tmp_path, browser_jar):
    browser_jar["cookies"] = frozenset({("sails.sid", ".floatplane.com")})
    path = cookie_file(tmp_path, fields(".floatplane.com", "other"))
    problem = cookies.login_problem(make_show(cookies=path, cookies_from_browser=False))
    assert problem == f"FP: {path} has no floatplane.com login (sails.sid); export your floatplane.com cookies to it"


def test_browser_not_read_when_the_file_has_the_login(tmp_path, monkeypatch):
    monkeypatch.setattr(cookies, "_browser_cookies", lambda: pytest.fail("read the browser"))
    path = cookie_file(tmp_path, fields(".floatplane.com", "sails.sid"))
    assert cookies.login_problem(make_show(cookies=path)) is None


def test_browser_jar_read_once_and_failures_mean_not_available(monkeypatch):
    class Cookie:
        def __init__(self, name, domain):
            self.name, self.domain, self.value = name, domain, SECRET

    reads = []

    def extract(browser, logger=None):
        reads.append(browser)
        return [Cookie("sails.sid", ".floatplane.com")]

    monkeypatch.undo()  # drop the autouse stub so the real helper runs
    monkeypatch.setattr(ytdlp, "COOKIES_BROWSER", "firefox")
    monkeypatch.setattr(cookies.yt_dlp.cookies, "extract_cookies_from_browser", extract)
    cookies.clear_browser_cache()
    try:
        assert cookies._browser_cookies() == frozenset({("sails.sid", ".floatplane.com")})
        cookies._browser_cookies()
        assert reads == ["firefox"]
        cookies.clear_browser_cache()

        def boom(browser, logger=None):
            raise RuntimeError("locked")

        monkeypatch.setattr(cookies.yt_dlp.cookies, "extract_cookies_from_browser", boom)
        assert cookies._browser_cookies() is None
    finally:
        cookies.clear_browser_cache()


def test_relative_cookies_path_resolves_against_root(tmp_path, monkeypatch):
    from media_manager import paths
    monkeypatch.setattr(paths, "ROOT", tmp_path)
    cookie_file(tmp_path, fields(".floatplane.com", "sails.sid"))
    assert cookies.login_problem(make_show(cookies="cookies.txt")) is None
