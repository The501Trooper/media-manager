"""Login-cookie pre-check for shows on login-only sites (Floatplane).

yt-dlp's Floatplane extractor fails with "login required" unless the cookies file holds the
`sails.sid` cookie. This checks for its presence only; a cookie line or value is never read into a message.
The file is scanned line by line (not with MozillaCookieJar) so one malformed line does not hide a good
cookie, matching how yt-dlp's own jar skips bad lines.
"""

from __future__ import annotations

import functools
from urllib.parse import urlparse

import yt_dlp.cookies

from .. import paths
from ..shows import Show
from . import ytdlp

LOGIN_COOKIES = {"floatplane.com": "sails.sid"}

HTTPONLY = "#HttpOnly_"


def _needed(show: Show) -> dict[str, str]:
    """{site: cookie name} for every login-only site among the show's URLs."""
    needed = {}
    for item in show.urls:
        host = (urlparse(item["url"]).hostname or "").lower()
        for site, cookie in LOGIN_COOKIES.items():
            if host == site or host.endswith("." + site):
                needed[site] = cookie
    return needed


def _on_site(domain: str, site: str) -> bool:
    domain = domain.lstrip(".").lower()
    return domain == site or domain.endswith("." + site)


def _has_cookie(path, site: str, cookie: str) -> bool | None:
    """Whether the cookies file holds `cookie` for `site`; None when it cannot be read."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(HTTPONLY):
            line = line[len(HTTPONLY):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) == 7 and parts[5] == cookie and _on_site(parts[0], site):
            return True
    return False


@functools.cache
def _browser_cookies() -> frozenset[tuple[str, str]] | None:
    """(name, domain) of every cookie in the configured browser; None when it cannot be read.

    Read once per run. Values are never kept.
    """
    try:
        jar = yt_dlp.cookies.extract_cookies_from_browser(ytdlp.COOKIES_BROWSER, logger=ytdlp._QuietLogger())
        return frozenset((c.name, c.domain) for c in jar)
    except Exception:
        return None


def clear_browser_cache() -> None:
    _browser_cookies.cache_clear()


def _in_browser(site: str, cookie: str) -> bool:
    jar = _browser_cookies()
    return jar is not None and any(name == cookie and _on_site(domain, site) for name, domain in jar)


def login_problem(show: Show) -> str | None:
    """A message when the show needs a login cookie that is not available, else None."""
    needed = _needed(show)
    if not needed:
        return None
    setting = show.settings.get("cookies")
    if not setting:
        sites = ", ".join(needed)
        return f"{show.name}: no cookies file set; export your {sites} cookies and set cookies:"
    path = paths.resolve(setting, paths.ROOT)
    use_browser = show.settings.get("cookies_from_browser") is not False
    browser = ytdlp.COOKIES_BROWSER
    for site, cookie in needed.items():
        found = _has_cookie(path, site, cookie)
        if found:
            continue
        if not use_browser:
            if found is None:
                return f"{show.name}: {setting} not found; export your {site} cookies to it"
            return (f"{show.name}: {setting} has no {site} login ({cookie}); "
                    f"export your {site} cookies to it")
        if _in_browser(site, cookie):
            continue
        where = f"{setting} (not found)" if found is None else setting
        return (f"{show.name}: no {site} login ({cookie}) in {browser} cookies or {where}; "
                f"sign in to {site} in {browser} or export your cookies to {setting}")
    return None
