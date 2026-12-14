"""Download one show with yt-dlp and hand each finished file to the converter.

Replaces the per-show lines of Download.ps1. yt-dlp prints `MM-DONE <path>` after each file is
moved into place; those paths (and their subtitle files) are submitted to the ConvertWorker
while yt-dlp carries on with the next video.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .. import paths
from ..archive import archive_path
from ..convert.routing import SUB_EXTS
from ..shows import Show
from . import jobs, ytdlp

MARKER = "MM-DONE "
WOULD_MARKER = "MM-WOULD "
# yt-dlp output that suggests expired or missing login cookies (lowercase, matched case-insensitively).
LOGIN_PHRASES = ("login required", "sign in", "log in", "cookies are no longer valid",
                 "http error 401", "http error 403")
ERROR_PREFIX = "ERROR:"
ARCHIVED_PHRASE = "has already been recorded in the archive"
# yt-dlp errors that concern a single item (lowercase, matched case-insensitively): not a show failure.
ITEM_LEVEL_PATTERNS = ("http error 403: forbidden", "no suitable extractor", "requested format is not available",
                       "video unavailable", "this video is not available", "members-only", "join this channel",
                       "premieres in", "this live event will begin")


@dataclass
class ShowResult:
    downloaded: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _is_item_level(line: str) -> bool:
    lowered = line.lower()
    return any(pattern in lowered for pattern in ITEM_LEVEL_PATTERNS)


def item_level_only(error_lines: list[str]) -> bool:
    """True when there is at least one ERROR line and every one concerns a single item."""
    return bool(error_lines) and all(_is_item_level(line) for line in error_lines)


def output_dir(show: Show, staging: Path) -> Path:
    if show.convert:
        return staging
    return show.library_path / show.folder if show.folder else show.library_path


def first_cookie_mode(show: Show) -> str:
    """"browser" when the show's first attempt uses the browser's cookies (not yet checked as readable)."""
    if show.settings.get("cookies") and show.settings.get("cookies_from_browser") is not False:
        return "browser"
    return "file"


def ytdlp_command(show: Show, item: dict | None, out_dir: Path, simulate: bool = False,
                  cookie_mode: str = "file") -> list[str]:
    """The yt-dlp command; cookie_mode "browser" swaps `--cookies <file>` for `--cookies-from-browser <browser>`."""
    job ={**jobs.SETTINGS, **{k: v for k, v in show.settings.items() if k in jobs.SETTINGS}}
    marker = ["--simulate", "--print", f"{WOULD_MARKER}%(filename)s"] if simulate \
        else ["--print", f"after_move:{MARKER}%(filepath)s"]
    extra = [*job["extra_args"], "--encoding", "utf-8", "--no-quiet", *marker]
    if "--js-runtimes" not in job["extra_args"]:
        extra = ["--js-runtimes", "node", *extra]  # same as ytdlp.COMMON_ARGS: YouTube needs a JS runtime
    if not sys.stdout.isatty():
        extra.append("--no-progress")
    job.update(
        subs=show.subs,
        folder=out_dir.as_posix(),
        filename=(item or {}).get("filename") or show.settings.get("filename") or jobs.SETTINGS["filename"],
        archive=archive_path(show).relative_to(paths.ARCHIVES).as_posix(),
        url=item["url"] if item else None,
        extra_args=extra,
    )
    cmd = jobs.build_command(job)
    if cookie_mode == "browser" and job["cookies"]:
        i = cmd.index("--cookies")
        cmd[i:i + 2] = ["--cookies-from-browser", ytdlp.COOKIES_BROWSER]
    return cmd


def _subtitles(video: Path) -> list[Path]:
    try:
        names = sorted(p for p in video.parent.iterdir()
                       if p.name.startswith(video.stem + ".") and p.suffix.lower() in SUB_EXTS)
    except OSError:
        return []
    return names


def download_show(show: Show, out_dir: Path, worker=None, popen=subprocess.Popen,
                  simulate: bool = False) -> ShowResult:
    """Download the show; with `simulate` only report what would be downloaded (no files, no archive)."""
    if simulate:
        worker = None
    result = ShowResult()
    batch = show.settings.get("batch_file")
    if batch:
        if not jobs.has_urls(paths.resolve(batch, paths.ROOT)):
            print(f"== {show.name}: skipped, {batch} is empty or missing", flush=True)
            return result
        items: list[dict | None] = [None]
    else:
        items = list(show.urls)

    # Attempt 1 uses the browser's cookies when the show allows it and they can be read; the
    # cookies file is the backup (and the only attempt otherwise).
    modes = ["file"]
    if first_cookie_mode(show) == "browser" and ytdlp.browser_cookies_problem() is None:
        modes = ["browser", "file"]
    cookies_file = show.settings.get("cookies")

    for item in items:
        print(f"== {show.name}: {item['url'] if item else batch}", flush=True)
        seen: set[str] = set()  # files already reported for this URL, so a retry never repeats one
        for n, mode in enumerate(modes):
            last = n == len(modes) - 1
            cmd = ytdlp_command(show, item, out_dir, simulate, cookie_mode=mode)
            try:
                if not simulate:
                    # yt-dlp does not create the --download-archive file's folder.
                    archive_path(show).parent.mkdir(parents=True, exist_ok=True)
                proc = popen(cmd, cwd=paths.ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", bufsize=1)
            except OSError as e:
                result.failed.append(f"{show.name}: cannot start yt-dlp: {e}")
                break
            login_hint = False
            login_outside_items = False  # a login phrase on a line other than an item-level ERROR (403 is both)
            error_lines: list[str] = []  # only to classify the exit; never stored or shown
            progress_seen = False  # a finished file or an already-archived one: the login works
            try:
                for line in proc.stdout:
                    line = line.rstrip("\r\n")
                    lowered = line.lower()
                    if line.startswith((MARKER, WOULD_MARKER)) or ARCHIVED_PHRASE in lowered:
                        progress_seen = True
                    is_error = line.startswith(ERROR_PREFIX)
                    if is_error:
                        error_lines.append(line)
                    if any(phrase in lowered for phrase in LOGIN_PHRASES):
                        login_hint = True
                        if not (is_error and _is_item_level(line)):
                            login_outside_items = True
                    if simulate and line.startswith(WOULD_MARKER):
                        would = line[len(WOULD_MARKER):].strip()
                        if would not in seen:
                            seen.add(would)
                            name = Path(would).name
                            result.downloaded.append(name)
                            print(f"would download: {name}", flush=True)
                        continue
                    if not line.startswith(MARKER):
                        print(line, flush=True)
                        continue
                    done = line[len(MARKER):].strip()
                    if done in seen:
                        continue
                    seen.add(done)
                    video = Path(done)
                    result.downloaded.append(video.name)
                    if worker is not None and show.convert:
                        for sub in _subtitles(video):
                            worker.submit(sub)
                        worker.submit(video)
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                proc.stdout.close()
                raise
            code = proc.wait()
            proc.stdout.close()
            if code in jobs.OK_EXIT_CODES:
                break
            if last and progress_seen and not login_outside_items and item_level_only(error_lines):
                skipped = f"{show.name}: {len(error_lines)} item(s) skipped (unavailable or unsupported)"
                result.warnings.append(skipped)
                print(f"--- {skipped}; not a failure", flush=True)
            elif last:
                hint = " (login problem? re-export the cookies)" if login_hint else ""
                result.failed.append(f"{show.name}: yt-dlp exit {code}{hint}")
            else:
                print(f"--- {show.name}: {ytdlp.COOKIES_BROWSER} cookies failed (exit {code}); "
                      f"retrying with {cookies_file}", flush=True)
    return result
