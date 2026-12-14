"""Download single YouTube videos and channel avatars with the yt-dlp Python API."""
import functools
import os
import shutil
import subprocess
import urllib.request
from dataclasses import dataclass

import yt_dlp
import yt_dlp.cookies
from yt_dlp.cookies import YoutubeDLCookieJar

from .. import paths
from ..youtube import rules as video_rules

VIDEO_EXTENSIONS = (".mp4", ".mkv", ".webm")
COMMON_ARGS = ["--ignore-config", "--js-runtimes", "node", "--extractor-args", "youtube:lang=en"]
# Downloads go out without cookies first. A video that needs a signed-in session (an
# age gate, or YouTube's bot check) is retried with COOKIES_BROWSER's cookies, then with
# the exported COOKIES_FILE.
# All three are set from the "downloads" section of settings.yaml by configure().
COOKIES_FILE = str(paths.COOKIES / "youtube-library.txt")
COOKIES_BROWSER = "firefox"
EXPIRED = "expired"
# Off while YouTube bot-checks every cookieless request from this IP (since 2026-10-26).
# Turn back on to try each video without cookies first once that block lifts.
TRY_WITHOUT_COOKIES = False


def configure(download_settings):
    global COOKIES_FILE, COOKIES_BROWSER, TRY_WITHOUT_COOKIES
    COOKIES_FILE = str(paths.resolve(download_settings["cookies_file"]))
    COOKIES_BROWSER = download_settings["cookies_browser"]
    TRY_WITHOUT_COOKIES = download_settings["try_without_cookies"]

# Set once YouTube shows the bot check to a download without cookies. It applies to this
# machine, not the video, so later videos in the run go straight to the cookie backups
# instead of sending YouTube another request it will refuse.
_anonymous_blocked = False


@dataclass
class DownloadResult:
    status: str  # "downloaded" | "skipped" | "failed" | "blocked" (YouTube's bot check)
    reason: str | None = None
    info: dict | None = None
    video_file: str | None = None
    thumbnail_file: str | None = None


def format_selector(max_height):
    h = int(max_height)
    return (
        f"bv*[height<={h}][vcodec^=avc1]+ba[acodec^=mp4a]"
        f"/b[height<={h}][ext=mp4]"
        f"/bv*[height<={h}]+ba"
        f"/b[height<={h}]"
    )


def build_options(staging_dir, max_height, cookie_args=()):
    """yt-dlp options built from CLI flags, so option names always match the installed yt-dlp."""
    args = [
        *COMMON_ARGS,
        *cookie_args,
        "--no-playlist",
        "--write-info-json",
        "--write-thumbnail", "--convert-thumbnails", "jpg",
        "--merge-output-format", "mp4/mkv",
        "-f", format_selector(max_height),
        "-o", os.path.join(staging_dir, "%(id)s.%(ext)s"),
    ]
    opts = yt_dlp.parse_options(args).ydl_opts
    # ignoreerrors=False: the CLI default ('only_download') swallows download errors,
    # so a 403 would surface only as a missing file instead of a classifiable message.
    opts.update(quiet=True, no_warnings=True, noprogress=True, ignoreerrors=False)
    return opts


def _find_file(staging_dir, video_id, extensions):
    for ext in extensions:
        path = os.path.join(staging_dir, video_id + ext)
        if os.path.exists(path):
            return path
    return None


def download_video(video_id, staging_dir, max_height, youtube_dl=yt_dlp.YoutubeDL):
    """Download one video into staging, refusing members-only/upcoming/live videos.

    Tries without cookies (when TRY_WITHOUT_COOKIES is on), then COOKIES_BROWSER's cookies, then COOKIES_FILE, moving on only
    while the video needs a signed-in session (age-restricted, or YouTube's bot check).
    Each cookie source is only read when needed.
    """
    global _anonymous_blocked
    notes = []  # why each source couldn't get past a bot check, for the final message
    result = None

    if not TRY_WITHOUT_COOKIES:
        notes.append("no cookies: not tried (TRY_WITHOUT_COOKIES is off)")
    elif _anonymous_blocked:
        notes.append("no cookies: bot check")
    else:
        result = _download(video_id, staging_dir, max_height, youtube_dl, [])
        if not _needs_cookies(result):
            return result
        if result.status == "blocked":
            _anonymous_blocked = True
            notes.append("no cookies: bot check")

    if browser_cookies_problem() is not None:
        notes.append(f"{COOKIES_BROWSER} cookies can't be read")
    else:
        if result is not None:
            print(f"    {_why(result)}, retrying with {COOKIES_BROWSER} cookies")
        result = _download(video_id, staging_dir, max_height, youtube_dl, ["--cookies-from-browser", COOKIES_BROWSER])
        if not _needs_cookies(result):
            return result
        if result.status == "blocked":
            notes.append(f"{COOKIES_BROWSER} cookies: " + (
                "expired" if result.reason == EXPIRED else "bot check"))

    if not os.path.exists(COOKIES_FILE):
        notes.append(f"no cookies file at {COOKIES_FILE}; export one")
    else:
        print(f"    {_why(result)}, retrying with {os.path.basename(COOKIES_FILE)}")
        result = _download_with_cookie_file(video_id, staging_dir, max_height, youtube_dl)
        if not _needs_cookies(result):
            return result
        if result.status == "blocked":
            notes.append(_cookie_file_note(result.reason))

    if result is None or result.status == "blocked":
        return DownloadResult("blocked", reason="bot check failed with every cookie source: " + "; ".join(notes))
    return result


def _needs_cookies(result):
    return result.status == "blocked" or (result.status == "skipped" and result.reason == "age_restricted")


def _why(result):
    if result is None or result.status == "blocked":
        return "bot check"
    return "age-restricted"


def _cookie_file_note(reason):
    if reason == EXPIRED:
        return (f"{COOKIES_FILE} has expired (YouTube rotated it); "
                "re-export it from a private browser window and close that window")
    problem = cookies_file_problem()
    if problem:
        return problem
    return f"{COOKIES_FILE} hit it too; re-export it, or wait for YouTube to lift the block"


def _download_with_cookie_file(video_id, staging_dir, max_height, youtube_dl):
    # yt-dlp saves its cookie jar back over the file it read, which would replace the
    # export with whatever YouTube last sent (signed-out cookies, once a session is
    # revoked). Each attempt reads a fresh copy instead, so the export is never modified.
    copy = os.path.join(staging_dir, "cookies.txt")
    shutil.copyfile(COOKIES_FILE, copy)
    try:
        return _download(video_id, staging_dir, max_height, youtube_dl, ["--cookies", copy])
    finally:
        if os.path.exists(copy):
            os.remove(copy)


def cookies_file_problem(path=None):
    """Why COOKIES_FILE can't sign in to YouTube, or None if it looks signed in or is absent."""
    path = path or COOKIES_FILE
    if not os.path.exists(path):
        return None
    try:
        jar = YoutubeDLCookieJar(path)
        jar.load(ignore_discard=True, ignore_expires=True)
    except Exception as e:
        return f"{path} can't be read: {e}"
    # yt-dlp only treats a session as signed in when LOGIN_INFO is present.
    if not any(c.name == "LOGIN_INFO" and c.domain.endswith("youtube.com") for c in jar):
        return f"{path} is not signed in to YouTube (no LOGIN_INFO cookie); re-export it"
    return None


@functools.cache
def browser_cookies_problem():
    """Why COOKIES_BROWSER's cookies can't be read, or None. Checked once per run, since
    the causes (the browser holding its cookie database open, or cookie encryption yt-dlp
    can't undo) apply to every video alike."""
    try:
        yt_dlp.cookies.extract_cookies_from_browser(COOKIES_BROWSER, logger=_QuietLogger())
    except Exception as e:
        print(f"--- WARNING: can't read {COOKIES_BROWSER} cookies, so they won't be used as a download backup: {e}")
        return str(e)
    return None


class _QuietLogger:
    def debug(self, message):
        pass

    info = warning = error = debug


class _WarningRecorder(_QuietLogger):
    """Keeps yt-dlp's warnings out of the log but available for explaining a failure."""
    def __init__(self):
        self.warnings = []

    def warning(self, message):
        self.warnings.append(message)


def _download(video_id, staging_dir, max_height, youtube_dl, cookie_args):
    rejected = {}

    def match_filter(info, *, incomplete):
        availability = info.get("availability")
        if video_rules.is_age_restricted(info):
            if not cookie_args:
                rejected["reason"] = "age_restricted"
                return "skipping: age_restricted"
            # With cookies the age gate is passed; "needs_auth" only reflects the 18+ rating.
            if availability == "needs_auth":
                availability = None
        reason = video_rules.skip_reason(availability, info.get("live_status"))
        if reason:
            rejected["reason"] = reason
            return f"skipping: {reason}"
        return None

    opts = build_options(staging_dir, max_height, cookie_args)
    opts["match_filter"] = match_filter
    recorder = _WarningRecorder()
    opts.update(logger=recorder, no_warnings=False)
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        with youtube_dl(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as e:
        message = str(e)
        if video_rules.is_bot_check(message):
            expired = any("cookies are no longer valid" in w for w in recorder.warnings)
            return DownloadResult("blocked", reason=EXPIRED if expired else None)
        reason = video_rules.classify_error(message)
        if reason:
            return DownloadResult("skipped", reason=reason)
        return DownloadResult("failed", reason=message)

    if "reason" in rejected:
        return DownloadResult("skipped", reason=rejected["reason"], info=info)
    video_file = _find_file(staging_dir, video_id, VIDEO_EXTENSIONS)
    if video_file is None:
        return DownloadResult("failed", reason="download finished but no video file in staging", info=info)
    return DownloadResult(
        "downloaded", info=info, video_file=video_file,
        thumbnail_file=_find_file(staging_dir, video_id, (".jpg",)),
    )


def pick_avatar_url(thumbnails):
    for thumb in thumbnails:
        if thumb.get("id") == "avatar_uncropped" and thumb.get("url"):
            return thumb["url"]
    squares = [t for t in thumbnails if t.get("url") and t.get("width") and t.get("width") == t.get("height")]
    if squares:
        return max(squares, key=lambda t: t["width"])["url"]
    return None


def fetch_channel_info(channel_url, youtube_dl=yt_dlp.YoutubeDL):
    """(description, avatar_url) from a flat extraction that lists zero channel videos."""
    opts = yt_dlp.parse_options([*COMMON_ARGS, "--flat-playlist", "--playlist-items", "0"]).ydl_opts
    opts.update(quiet=True, no_warnings=True)
    with youtube_dl(opts) as ydl:
        info = ydl.extract_info(channel_url, download=False)
    return info.get("description"), pick_avatar_url(info.get("thumbnails") or [])


def save_image_as_jpg(url, dest_path):
    """Download an image and convert it to JPEG with ffmpeg (avatars may be PNG or WebP)."""
    tmp_path = dest_path + ".download"
    try:
        with urllib.request.urlopen(url, timeout=60) as response, open(tmp_path, "wb") as f:
            shutil.copyfileobj(response, f)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", tmp_path, "-frames:v", "1", "-update", "1", dest_path],
            check=True, capture_output=True,
        )
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
