"""media-manager command line: one entry point for the sorter, the Plex library and yt-dlp jobs.

    media-manager sort [--plex]     sort the YouTube queue playlist; --plex then mirrors it into Plex
    media-manager library [FILE]    download a list of videos/playlists/channels into the Plex library
    media-manager jobs [FILE]       run the yt-dlp download jobs in config/jobs.yaml
    media-manager shows [--type T]  list the shows in media.yaml
    media-manager convert [--print] encode the to-do folders to HEVC and file them (replaces convert.ps1)
    media-manager download [--print|--simulate] download the video shows, converting each file as it arrives
    media-manager podcasts [--print] download the podcasts (RSS, YouTube replacement) and audio shows
    media-manager bench FILE        time and VMAF-score each encoder on a clip of FILE
    media-manager migrate-archives [--print]  seed per-show archives from the old projects
    media-manager run [--print]     update, sort --plex, download, podcasts, convert; one summary alert
    media-manager update            upgrade yt-dlp, yt-dlp-ejs and pyyaml
    media-manager auth              sign in to the YouTube Data API (interactive, opens a browser)

Add --log (before or after the command) to write all output to logs/<command>-<date>-<time>.log
(one file per run, newest 5 kept per command), for scheduled runs.
"""
import argparse
import dataclasses
import datetime
import os
import re
import shlex
import shutil
import sys
import time
import traceback
from pathlib import Path

import yaml

from . import alerts, lock, paths, schedule, settings
from . import run as run_module
from . import archive as show_archives
from . import shows as shows_config
from .convert import bench as bench_module
from .convert import runner as convert_runner
from .convert import helper, routing
from .convert.encoders import BUILTIN_ENCODERS
from .convert.worker import ConvertWorker
from .download import cookies, jobs, library_list, library_shows, videos
from .migrate import archives as migrate_archives
from .download import ytdlp as ytdlp_download
from .plex import sync as plex_sync
from .podcasts import albums, feeds, youtube_replace
from .youtube import api as youtube_api
from .youtube import archive as archive_module
from .youtube import priority as config
from .youtube import sorter
from .youtube.sorter import AuthError, make_youtube_client  # noqa: F401  (re-exported for callers/tests)

SORT_PROGRAM = "YouTube Sorter"  # the ntfy title prefix for sort runs
JOBS_PROGRAM = "yt-dlp Jobs"
CONVERT_PROGRAM = "Convert"


def notify(type, message, program=SORT_PROGRAM):
    alerts.notify(type, message, program)


def configure(path=None):
    """Load settings.yaml and hand each module its section. Raises settings.ConfigError."""
    loaded = settings.load(path)
    sorter.configure(loaded["youtube"])
    ytdlp_download.configure(loaded["downloads"])
    library_list.configure(loaded["downloads"])
    alerts.configure(loaded["alerts"])
    return loaded


# --- sort ---------------------------------------------------------------------------------

def run_plex(target):
    """Run the Plex stage for the sorted order; returns a summary line for the final alert.

    The sort has already finished and been written to YouTube by the time this runs, so no
    Plex, network or disk failure here is allowed to abort the program: it is reported and
    the run still ends successfully.
    """
    try:
        plex_config = plex_sync.load_config()
    except plex_sync.ConfigError as e:
        print(f"--- ERROR: Plex sync skipped: {e}")
        notify("Error", f"Plex sync skipped: {e}")
        return "Plex sync skipped."
    try:
        summary = plex_sync.sync([v['video_id'] for v in target], plex_config)
    except Exception as e:
        message = f"Plex sync failed: {e}"
        print(f"--- ERROR: {message}")
        notify("Error", message)
        return message
    if summary.blocked:
        notify("Error", f"YouTube is blocking downloads: {summary.blocked}")
    if summary.repeated_failures:
        notify("Error", alerts.listing(
            f"{len(summary.repeated_failures)} video(s) failed to download "
            f"{plex_sync.ALERT_AT_FAILURES} times in a row",
            [f"{video_id} ({reason})" for video_id, reason in summary.repeated_failures]))
    return summary.text()


def cmd_sort(args):
    if not os.path.exists(paths.TOKEN):
        print(f"--- ERROR: {paths.TOKEN} not found. Run `media-manager auth` first.")
        notify("Error", "Need to sign in to YouTube API")
        return 0
    get_youtube = make_youtube_client()
    channels_config = config.load_channels()
    archive = archive_module.load_archive()
    try:
        target = sorter.run(get_youtube, channels_config, archive)
    except AuthError as e:
        print(f"--- ERROR: Failed to authenticate with YouTube API: {e}")
        notify("Error", "Need to sign in to YouTube API")
        return 0
    message = "YouTube Sorter finished successfully."
    if args.plex:
        message += " " + run_plex(target)
    print("--- Done ---")
    notify("Success", message)
    return 0


# --- jobs / library / update / auth -----------------------------------------------------

def cmd_jobs(args):
    try:
        failed = jobs.run(args)
    except jobs.UnknownJob as e:
        print(f"--- ERROR: {e}")
        return 2
    except (ValueError, OSError, yaml.YAMLError) as e:
        print(f"--- ERROR: {e}")
        if not args.print_only:
            notify("Error", f"Jobs not run: {e}", JOBS_PROGRAM)
        return 2
    if failed:
        notify("Error", alerts.listing(f"{len(failed)} job(s) failed", failed), JOBS_PROGRAM)
        return 1
    return 0


def cmd_shows(args):
    try:
        config = shows_config.load(paths.resolve(args.config))
        chosen = shows_config.select(config.shows, args.type, args.library, args.only)
    except (shows_config.ConfigError, OSError) as e:
        print(f"--- ERROR: {e}")
        return 2
    for show in chosen:
        print(f"{show.media_type}/{show.library}/{show.name}  {show.downloader}  "
              f"season {show.season}  enc {show.encoders[0]}")
    return 0


def _convert_alert_text(summary):
    """The Error alert for a run with failed or unplanned files, or None when there were none."""
    counts = []
    if summary.failed:
        counts.append(f"{len(summary.failed)} file(s) failed to convert")
    if summary.unplanned:
        counts.append(f"{len(summary.unplanned)} could not be planned" if summary.failed
                      else f"{len(summary.unplanned)} file(s) could not be planned")
    if not counts:
        return None
    return alerts.listing(", ".join(counts), summary.failed + summary.unplanned)


def _time_budget(convert):
    """The `time.monotonic()` time after which run's converting steps (download's worker, convert)
    start no new file, or None for no limit.

    `convert.next_run_margin_minutes` before the scheduled task's next start, so the file in progress
    can finish before that run begins; `convert.run_minutes` from now (0 = no limit) when the next
    start is unknown (task missing or disabled).
    """
    upcoming = schedule.next_run()
    if upcoming is not None:
        margin = int(convert.get("next_run_margin_minutes", 60))
        stop = upcoming - datetime.timedelta(minutes=margin)
        seconds = max(0.0, (stop - datetime.datetime.now(upcoming.tzinfo)).total_seconds())
        print(f"--- Convert: starting new files until {stop:%Y-%m-%d %H:%M} "
              f"(next run {upcoming:%H:%M} minus {margin} min)", flush=True)
        return time.monotonic() + seconds
    minutes = int(convert.get("run_minutes", 0))
    if minutes <= 0:
        return None
    print(f"--- Convert: next scheduled run unknown; starting new files for {minutes} min", flush=True)
    return time.monotonic() + minutes * 60


def _helper_conflict(args):
    for flag, used in (("--print", args.print_only), ("--dir", args.dir), ("--type", args.type),
                       ("--library", args.library), ("--only", args.only),
                       ("--time-budget", args.time_budget)):
        if used:
            return flag
    return None


def _convert_helper(args, config):
    """`convert --helper`: start-up checks, then help MEDIA-PC's queue. Sends no alerts."""
    if not show_archives.OTHER_ARCHIVE.exists():
        print("--- ERROR: per-show archives not seeded; run migrate-archives first")
        return 2
    missing = helper.missing_folders(config)
    if missing:
        print(f"--- ERROR: not reachable from this PC: {', '.join(missing)} "
              r"(map P: to \\MEDIA-PC\Share and M: to \\NAS\Media)")
        return 2
    name = helper.pick_encoder(config)
    if name is None:
        print(f"--- ERROR: no working encoder among {', '.join(config.priority)}; check ffmpeg on PATH")
        return 2
    print(f"--- Helper on {helper.socket.gethostname()}: encoding with {name}", flush=True)
    try:
        summary = helper.run_helper(config)
    except KeyboardInterrupt:
        print("--- Interrupted")
        return 130
    return 1 if summary.failed else 0


def cmd_convert(args):
    if args.helper:
        flag = _helper_conflict(args)
        if flag:
            print(f"--- ERROR: --helper cannot be combined with {flag}")
            return 2
    try:
        config = shows_config.load(paths.resolve(args.config))
        narrowed = args.type or args.library or args.only
        chosen = shows_config.select(config.shows, args.type, args.library, args.only) if narrowed else config.shows
    except (shows_config.ConfigError, OSError) as e:
        print(f"--- ERROR: {e}")
        if not args.print_only:
            notify("Error", f"Convert not run: {e}", CONVERT_PROGRAM)
        return 2
    if args.helper:
        return _convert_helper(args, config)
    if not show_archives.OTHER_ARCHIVE.exists():
        # Without the seeded archives every file converted before would be converted again.
        message = "per-show archives not seeded; run migrate-archives first"
        if args.print_only:
            print(f"--- WARNING: {message} (a real run refuses to start; files converted before show as encodes)")
        else:
            print(f"--- ERROR: {message}")
            notify("Error", f"Convert not run: {message}", CONVERT_PROGRAM)
            return 2
    dirs = [paths.resolve(d) for d in args.dir] if args.dir else None
    extra = {}
    if args.time_budget:
        deadline = _time_budget(config.convert)
        if deadline is not None:
            extra["deadline"] = deadline
    try:
        summary = convert_runner.convert_all(config, chosen, print_only=args.print_only, dirs=dirs, **extra)
    except Exception as e:  # a scheduled run must never fail silently
        traceback.print_exc(file=sys.stdout)
        if not args.print_only:
            notify("Error", f"Convert crashed: {e!r}", CONVERT_PROGRAM)
        return 1
    if args.print_only:
        return 0
    print(f"--- {summary.text()}")
    problem = _convert_alert_text(summary)
    if problem:
        notify("Error", problem, CONVERT_PROGRAM)
        return 1
    if summary.converted or summary.moved:
        notify("Success", summary.text(), CONVERT_PROGRAM)
    return 0


DOWNLOAD_PROGRAM = "Download"
def _staging_leftovers(staging):
    """Finished videos and subtitles directly in the staging folder (see helper.staging_files)."""
    return helper.staging_files(staging)


def _staging_action(path, config):
    """The Action for a staged leftover that must go to a known folder, else None (route by name).

    A YouTube library video whose encode failed waits in staging with its NFO and thumbnail already
    in `<library>/<channel>/Season <year>/`; the retry must encode it back into that folder.
    """
    action = routing.library_target(path, config.shows)
    if action is None or action.kind == "skip":
        return None  # plan_file decides (and skips while the library is offline)
    return dataclasses.replace(action, reason="youtube library retry")


def _print_downloads(chosen, out_staging):
    for show in chosen:
        if show.downloader == "youtube_library":
            print(f"== {show.name}: library show, archive {show_archives.archive_path(show)}")
            for item in show.urls:
                print(f"   {item['url']}")
            continue
        out_dir = videos.output_dir(show, out_staging)
        batch = show.settings.get("batch_file")
        if batch and not jobs.has_urls(paths.resolve(batch, paths.ROOT)):
            print(f"== {show.name}: skipped, {batch} is empty or missing")
            continue
        for item in ([None] if batch else show.urls):
            # Assume the browser attempt is used; checking it would touch the browser's profile.
            mode = videos.first_cookie_mode(show)
            print(shlex.join(videos.ytdlp_command(show, item, out_dir, cookie_mode=mode)))
            if mode == "browser":
                print(f"  (backup: --cookies {show.settings['cookies']})")


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _run_downloads(config, chosen, staging, out_staging, worker, sweep, simulate=False):
    """Download every chosen show (`sweep`: whether to submit the to-do folders); returns (count, failures).

    `simulate` only reports what would download (no worker, no files, no archive writes).
    """
    downloaded, failed, warnings = 0, [], []
    state = {"version": 1, "videos": {}}
    library_roots = set()
    try:
        if worker is not None:
            for leftover in _staging_leftovers(staging):
                worker.submit(leftover, _staging_action(leftover, config))
            limit = int(config.convert.get("sweep_limit", 20))
            if sweep and limit > 0:
                files = [file for folder in config.convert["todo_dirs"]
                         for file in convert_runner._todo_files(Path(paths.resolve(folder)))]
                files.sort(key=_mtime)  # oldest first
                for file in files[:limit]:
                    worker.submit(file)
                print(f"--- To-Do sweep: {min(limit, len(files))} of {len(files)} files queued (sweep_limit {limit})",
                      flush=True)
        for show in chosen:
            print(f"== {show.name}", flush=True)
            if show.downloader == "youtube_library":
                if simulate:
                    result = library_shows.simulate_library_show(show)
                else:
                    result = library_shows.download_library_show(
                        show, out_staging, worker, plex_sync.DEFAULTS["max_height"], state)
                    library_roots.add(show.library_path)
            else:
                problem = cookies.login_problem(show)
                if problem:
                    print(f"--- {problem}", flush=True)
                    failed.append(problem)
                    continue
                out_dir = videos.output_dir(show, out_staging)
                if simulate:
                    result = videos.download_show(show, out_dir, worker=None, simulate=True)
                else:
                    result = videos.download_show(show, out_dir, worker=worker)
            downloaded += len(result.downloaded)
            failed += result.failed
            warnings += result.warnings
        if library_roots:
            library_shows.finish_library(state, library_roots)
    except BaseException:
        if worker is not None:
            try:
                worker.stop()
                worker.close()
            except Exception as cleanup_error:  # the original exception must still propagate
                print(f"--- WARNING: converter cleanup failed: {cleanup_error!r}")
        raise
    return downloaded, failed, warnings


def cmd_download(args):
    try:
        config = shows_config.load(paths.resolve(args.config))
        chosen = shows_config.select(config.shows, args.type, args.library, args.only)
    except (shows_config.ConfigError, OSError) as e:
        print(f"--- ERROR: {e}")
        if not (args.print_only or args.simulate):
            notify("Error", f"Download not run: {e}", DOWNLOAD_PROGRAM)
        return 2
    chosen = [s for s in chosen if s.media_type == "video" and s.downloader in ("ytdlp", "youtube_library")]
    if not show_archives.OTHER_ARCHIVE.exists():
        message = "per-show archives not seeded; run migrate-archives first"
        if args.print_only or args.simulate:
            print(f"--- WARNING: {message} (a real run refuses to start)")
        else:
            print(f"--- ERROR: {message}")
            notify("Error", f"Download not run: {message}", DOWNLOAD_PROGRAM)
            return 2
    if not chosen:
        print("--- nothing to download")
        return 0
    staging = Path(paths.resolve(config.download["staging_dir"]))
    todo_dirs = [Path(paths.resolve(d)) for d in config.convert["todo_dirs"]]
    # Without a worker nothing converts, so files go straight to the first to-do folder.
    out_staging = todo_dirs[0] if args.no_convert else staging
    if args.print_only:
        _print_downloads(chosen, out_staging)
        return 0
    if args.simulate:
        try:
            count, failed, _warnings = _run_downloads(config, chosen, staging, out_staging, None, False, simulate=True)
        except KeyboardInterrupt:
            print("--- Interrupted")
            return 130
        print(f"--- Simulate: {count} would download, {len(failed)} failed.")
        for problem in failed:
            print(f"    failed: {problem}")
        return 1 if failed else 0

    narrowed = bool(args.type or args.library or args.only)
    handle = None
    try:
        os.makedirs(out_staging, exist_ok=True)
        budget = {}
        if args.time_budget and not args.no_convert:
            deadline = _time_budget(config.convert)
            if deadline is not None:
                budget["deadline"] = deadline
        worker = None if args.no_convert else ConvertWorker(config, **budget)
        if worker is not None and not narrowed:
            # The to-do folders are the convert command's: sweep them only while it is not running.
            os.makedirs(paths.CONVERT_LOCK.parent, exist_ok=True)
            handle = lock.acquire(paths.CONVERT_LOCK)
            if handle is None:
                print("--- convert is running; leaving the to-do folders to it")
        try:
            downloaded, failed, warnings = _run_downloads(
                config, chosen, staging, out_staging, worker, handle is not None)
            if worker is None:
                summary = convert_runner.Summary()
            else:
                try:
                    summary = worker.close()
                except KeyboardInterrupt:
                    # Ctrl+C while the last files encode: drop the queue, let the running one clean up.
                    worker.stop()
                    worker.close()
                    raise
                convert_runner.organize_done(config)
        finally:
            if handle is not None:
                lock.release(handle)
    except KeyboardInterrupt:
        print("--- Interrupted")
        return 130
    except Exception as e:  # a scheduled run must never fail silently
        traceback.print_exc(file=sys.stdout)
        notify("Error", f"Download crashed: {e!r}", DOWNLOAD_PROGRAM)
        return 1
    finally:
        # Scratch folder of the YouTube library downloads (as library_list did with its staging folder).
        shutil.rmtree(Path(out_staging) / "_youtube", ignore_errors=True)
    warned = f", {len(warnings)} item warning(s)" if warnings else ""
    print(f"--- Downloaded {downloaded}, failed {len(failed)}{warned}. "
          f"{summary.text() if worker is not None else ''}".rstrip())
    if worker is not None and getattr(worker, "left", None):
        print(f"--- {len(worker.left)} file(s) not converted (time budget); the next run converts them")
    problems = []
    if failed:
        problems.append(alerts.listing(f"{len(failed)} download(s) failed", failed))
    convert_problem = _convert_alert_text(summary)
    if convert_problem:
        problems.append(convert_problem)
    if problems:
        notify("Error", "\n\n".join(problems), DOWNLOAD_PROGRAM)
        return 1
    if downloaded or summary.converted or summary.moved:
        notify("Success", f"Downloaded {downloaded}, failed 0{warned}. "
               f"{summary.text() if worker is not None else ''}".rstrip(), DOWNLOAD_PROGRAM)
    return 0


PODCASTS_PROGRAM = "Podcasts"
_URL = re.compile(r"https?://\S+")


def _print_podcasts(chosen, staging):
    for show in chosen:
        folder = feeds.show_dir(show)
        if show.downloader == "podcast":
            line = f"{show.name}: rss -> {folder}"
            replace = show.settings.get("youtube_replace") or {}
            if replace.get("enabled"):
                line += f" (+ YouTube replacement from {replace.get('youtube_dir')})"
            print(line)
        elif show.settings.get("album"):
            work = Path(staging) / "_audio" / feeds.sanitize_title(show.name)
            print(f"{show.name}: yt-dlp audio -> {work} -> {folder / show.settings['album']}")
            command = shlex.join(videos.ytdlp_command(show, show.urls[0] if show.urls else None, work))
            print("   " + _URL.sub("<url>", command))
        else:
            print(f"{show.name}: yt-dlp -> {albums.plain_out_dir(show)}")


def cmd_podcasts(args):
    try:
        config = shows_config.load(paths.resolve(args.config))
        chosen = shows_config.select(config.shows, ["audio"], args.library, args.only)
    except (shows_config.ConfigError, OSError) as e:
        print(f"--- ERROR: {e}")
        if not args.print_only:
            notify("Error", f"Podcasts not run: {e}", PODCASTS_PROGRAM)
        return 2
    chosen = [s for s in chosen if s.downloader in ("podcast", "ytdlp")]
    if not show_archives.OTHER_ARCHIVE.exists():
        message = "per-show archives not seeded; run migrate-archives first"
        if args.print_only:
            print(f"--- WARNING: {message} (a real run refuses to start)")
        else:
            print(f"--- ERROR: {message}")
            notify("Error", f"Podcasts not run: {message}", PODCASTS_PROGRAM)
            return 2
    staging = Path(paths.resolve(config.download["staging_dir"]))
    if args.print_only:
        _print_podcasts(chosen, staging)
        return 0
    if not chosen:
        print("--- nothing to download")
        return 0
    downloaded = replaced = 0
    failed = []
    warnings = []
    try:
        for show in chosen:
            print(f"\n== {show.name}", flush=True)
            try:
                if show.downloader == "podcast":
                    result = feeds.download_feed(show)
                    downloaded += len(result.downloaded)
                    failed += result.failed
                    replace_cfg = show.settings.get("youtube_replace")
                    if replace_cfg and replace_cfg.get("enabled"):
                        swap = youtube_replace.replace_pass(show, feeds.show_dir(show), replace_cfg)
                        replaced += len(swap.replaced)
                        failed += swap.failed
                else:
                    result = albums.download_audio_show(show, staging)
                    downloaded += len(result.downloaded)
                    failed += result.failed
                    warnings += result.warnings
            except Exception as e:  # one show must not stop the others
                message = feeds.redact(str(e), show)
                print(f"--- ERROR: {show.name}: {message}")
                print(feeds.redact(traceback.format_exc(), show))
                failed.append(f"{show.name}: crashed: {message}")
    except KeyboardInterrupt:
        print("--- Interrupted")
        return 130
    warned = f", {len(warnings)} item warning(s)" if warnings else ""
    summary = f"Podcasts: downloaded {downloaded}, replaced {replaced}, failed {len(failed)}{warned}."
    print(f"--- {summary}")
    if failed:
        notify("Error", alerts.listing(f"{len(failed)} problem(s)", failed), PODCASTS_PROGRAM)
        return 1
    if downloaded or replaced:
        notify("Success", summary, PODCASTS_PROGRAM)
    return 0


def cmd_bench(args):
    from pathlib import Path

    try:
        definitions = shows_config.load(paths.resolve(args.config)).encoders
    except (shows_config.ConfigError, OSError):
        definitions = BUILTIN_ENCODERS  # no usable media.yaml: the built-ins
    names = args.encoders or list(definitions)
    unknown = [n for n in names if n not in definitions]
    if unknown:
        print(f"--- ERROR: unknown encoder(s): {', '.join(unknown)} (defined: {', '.join(definitions)})")
        return 2
    src = Path(args.file)
    if not src.is_file():
        print(f"--- ERROR: {src} not found")
        return 2
    try:
        results = bench_module.bench(src, {n: definitions[n] for n in names}, args.seconds)
    except (RuntimeError, OSError, ValueError) as e:
        print(f"--- ERROR: {e}")
        return 1
    print(bench_module.format_table(results))
    return 0


def cmd_migrate_archives(args):
    return migrate_archives.run(args)


def cmd_library(args):
    return library_list.run(args)


def cmd_update(args):
    failed = jobs.update()
    for item in failed:
        print(f"--- WARNING: update: {item}")
    if failed:
        notify("Error", alerts.listing("Update failed", failed), "Update")
        return 1
    return 0


def cmd_run(args):
    return run_module.run_all(print_only=args.print_only)


def cmd_auth(args):
    youtube_api.get_authenticated_service()
    print(f"--- Signed in; credentials saved to {paths.TOKEN}")
    return 0


# Commands that share the Plex library's .staging folder and state hold the same lock.
COMMANDS = {
    "sort": (cmd_sort, paths.LIBRARY_LOCK),
    "library": (cmd_library, paths.LIBRARY_LOCK),
    "jobs": (cmd_jobs, paths.JOBS_LOCK),
    "shows": (cmd_shows, None),
    "update": (cmd_update, paths.JOBS_LOCK),
    "auth": (cmd_auth, None),
    "migrate-archives": (cmd_migrate_archives, paths.CONVERT_LOCK),
    "convert": (cmd_convert, paths.CONVERT_LOCK),
    "download": (cmd_download, paths.DOWNLOAD_LOCK),
    "podcasts": (cmd_podcasts, paths.PODCASTS_LOCK),
    "bench": (cmd_bench, paths.CONVERT_LOCK),
    "run": (cmd_run, paths.RUN_LOCK),
}


# --- plumbing ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(prog="media-manager", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--log", action="store_true",
                        help="write all output to logs/<command>-<date>-<time>.log (newest 5 kept per command)")
    parser.add_argument("--settings", default=None, help="settings file (default: config/settings.yaml)")
    # Repeated on each command (SUPPRESS keeps it from resetting a --log given before the command).
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--log", action="store_true", default=argparse.SUPPRESS,
                        help="write all output to logs/<command>-<date>-<time>.log (newest 5 kept per command)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("sort", parents=[common], help="sort the YouTube queue playlist")
    p.add_argument("--plex", action="store_true",
                   help="after sorting, download the playlist into the Plex YouTube library and mirror it in Plex")
    p = sub.add_parser("library", parents=[common], help="download a list of videos into the Plex library",
                       description=library_list.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    library_list.add_arguments(p)
    p = sub.add_parser("jobs", parents=[common], help="run the yt-dlp jobs in config/jobs.yaml",
                       description=jobs.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    jobs.add_arguments(p)
    p = sub.add_parser("shows", parents=[common], help="list the shows in media.yaml")
    p.add_argument("--type", nargs="+", choices=shows_config.MEDIA_TYPES, help="only these media types")
    p.add_argument("--library", nargs="+", metavar="NAME", help="only these libraries")
    p.add_argument("--only", nargs="+", metavar="NAME", help="only these shows, even if disabled")
    p.add_argument("--config", default=str(paths.MEDIA), help="show config (default: media.yaml)")
    p = sub.add_parser("convert", parents=[common], help="encode the to-do folders to HEVC and file them",
                       description=convert_runner.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--type", nargs="+", choices=shows_config.MEDIA_TYPES, help="only these media types' shows")
    p.add_argument("--library", nargs="+", metavar="NAME", help="only these libraries' shows")
    p.add_argument("--only", nargs="+", metavar="NAME", help="only these shows, even if disabled")
    p.add_argument("--print", dest="print_only", action="store_true",
                   help="show what each file would do; touch nothing")
    p.add_argument("--dir", action="append", metavar="DIR", help="to-do folder (repeatable; replaces convert.todo_dirs)")
    p.add_argument("--time-budget", action="store_true", help=argparse.SUPPRESS)  # used by `run`: convert.run_minutes
    p.add_argument("--helper", action="store_true",
                   help="work on MEDIA-PC's queue from another PC: takes only files with a final episode number, "
                        "no convert.lock, no alerts")
    p.add_argument("--config", default=str(paths.MEDIA), help="show config (default: media.yaml)")
    p = sub.add_parser("download", parents=[common], help="download the video shows and convert them as they arrive")
    p.add_argument("--type", nargs="+", choices=shows_config.MEDIA_TYPES, help="only these media types' shows")
    p.add_argument("--library", nargs="+", metavar="NAME", help="only these libraries' shows")
    p.add_argument("--only", nargs="+", metavar="NAME", help="only these shows, even if disabled")
    p.add_argument("--print", dest="print_only", action="store_true", help="show the commands; download nothing")
    p.add_argument("--simulate", action="store_true",
                   help="run yt-dlp with --simulate and list what would download; changes nothing (--print wins)")
    p.add_argument("--no-convert", action="store_true", help="no conversion: files go straight to the first to-do folder")
    p.add_argument("--time-budget", action="store_true", help=argparse.SUPPRESS)  # used by `run`: see _time_budget
    p.add_argument("--config", default=str(paths.MEDIA), help="show config (default: media.yaml)")
    p = sub.add_parser("podcasts", parents=[common], help="download the podcasts and audio shows")
    p.add_argument("--library", nargs="+", metavar="NAME", help="only these libraries' shows")
    p.add_argument("--only", nargs="+", metavar="NAME", help="only these shows, even if disabled")
    p.add_argument("--print", dest="print_only", action="store_true", help="show what each show would do; touch nothing")
    p.add_argument("--config", default=str(paths.MEDIA), help="show config (default: media.yaml)")
    p = sub.add_parser("bench", parents=[common], help="time and score each encoder on a clip of one file",
                       description=bench_module.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", metavar="FILE", help="video to take the clip from (only read)")
    p.add_argument("--seconds", type=int, default=60, help="clip length (default: 60)")
    p.add_argument("--encoders", nargs="+", metavar="NAME", help="encoders to test (default: every defined one)")
    p.add_argument("--config", default=str(paths.MEDIA), help="show config (default: media.yaml)")
    p = sub.add_parser("migrate-archives", parents=[common], help="seed the per-show archives from the old projects",
                       description=migrate_archives.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--print", dest="print_only", action="store_true", help="show what would be added; write nothing")
    p.add_argument("--config", default=str(paths.MEDIA), help="show config (default: media.yaml)")
    p.add_argument("--ffmpeg-archive", default=str(migrate_archives.FFMPEG_ARCHIVE), help="ffmpeg's archive.txt")
    p.add_argument("--floatplane-db", metavar="FILE", help="float.exe's attachments.json "
                   "(default: migration.yaml floatplane.db, else the floatplane-downloader project's)")
    p.add_argument("--library-archive", action="append", metavar="FILE",
                   help="old library download archive (repeatable; default: the old YouTube downloader's and data/download_archive.txt)")
    p = sub.add_parser("run", parents=[common], help="update, sort, download, podcasts, convert: one summary alert",
                       description=run_module.__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--print", dest="print_only", action="store_true",
                   help="preview download, podcasts and convert; run nothing, send no alert")
    sub.add_parser("update", parents=[common], help="upgrade yt-dlp, yt-dlp-ejs and pyyaml")
    sub.add_parser("auth", parents=[common], help="sign in to the YouTube Data API (interactive)")
    return parser


def parse_args(argv=None):
    return build_parser().parse_args(argv)


def log_path(command, now):
    """logs/<command>-<YYYYMMDD-HHMMSS>.log; a second start in the same second gets -2, -3, ..."""
    base = f"{command}-{now:%Y%m%d-%H%M%S}"
    path = paths.LOGS / f"{base}.log"
    n = 2
    while path.exists():
        path = paths.LOGS / f"{base}-{n}.log"
        n += 1
    return path


def prune_logs(command, keep, current):
    """Delete all but the newest `keep` logs of `command` next to `current`; never `current`.

    Names sort chronologically (zero-padded stamp; a -N suffix sorts after the bare stamp
    once ".log" is dropped). A file that cannot be deleted (still in use) is skipped.
    """
    pattern = re.compile(rf"{re.escape(command)}-\d{{8}}-\d{{6}}(-\d+)?\.log")
    folder = Path(current).parent
    try:
        found = [p for p in folder.iterdir() if pattern.fullmatch(p.name)]
    except OSError:
        return
    found.sort(key=lambda p: p.stem)
    for old in found[:max(len(found) - keep, 0)]:
        if old.name == Path(current).name:
            continue
        try:
            old.unlink()
        except OSError:
            pass


class Tee:
    """Text stream that writes to the log and, while it works, to the console as well."""

    def __init__(self, log, console):
        self.log = log
        self.console = console

    def write(self, text):
        self.log.write(text)
        if self.console is not None:
            try:
                self.console.write(text)
            except (OSError, ValueError):  # no console attached (or it went away): keep logging
                self.console = None
        return len(text)

    def flush(self):
        self.log.flush()
        if self.console is not None:
            try:
                self.console.flush()
            except (OSError, ValueError):
                self.console = None

    def isatty(self):
        return False  # keeps console-only progress output out of the log

    def reconfigure(self, **kwargs):
        pass


def console_stream(fd):
    """A UTF-8 text stream on a duplicate of the original console fd, or None if there is none."""
    try:
        return open(os.dup(fd), "w", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        return None


def log_to_file(path):
    """Write everything (including tracebacks) to a log, and still to the console if there is one.

    Redirects the OS-level stdout/stderr to the log so output from child processes (PowerShell
    alerts, yt-dlp, ffmpeg) lands in the log; Python's own output is teed to the original console.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    log = open(path, "w", encoding="utf-8", errors="replace", buffering=1)
    out, err = console_stream(1), console_stream(2)
    os.dup2(log.fileno(), 1)
    os.dup2(log.fileno(), 2)
    sys.stdout = Tee(log, out)
    sys.stderr = Tee(log, err)


def main(args):
    try:
        configure(args.settings)
    except settings.ConfigError as e:
        print(f"--- ERROR: {e}")
        return 2
    handler, lock_path = COMMANDS[args.command]
    handle = None
    if args.command == "convert" and getattr(args, "helper", False):
        lock_path = None  # runs beside MEDIA-PC's convert; files are guarded by claims instead
    if lock_path is not None:
        os.makedirs(lock_path.parent, exist_ok=True)
        handle = lock.acquire(lock_path)
        if handle is None:
            print(f"--- Another media-manager run holding {lock_path.name} is in progress. Exiting.")
            return 0
    try:
        print(f"--- media-manager {args.command}: started {datetime.datetime.now():%Y-%m-%d %H:%M:%S} ---")
        return handler(args)
    finally:
        if handle is not None:
            lock.release(handle)


def use_utf8_output():
    """Piped output defaults to the ANSI code page on Windows, which cannot print "／" or "？"."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def entry_point(argv=None):
    use_utf8_output()
    args = parse_args(argv)
    if args.log:
        current = log_path(args.command, datetime.datetime.now())
        log_to_file(current)
        prune_logs(args.command, paths.KEEP_LOGS, current)
    exit_code = 1
    try:
        exit_code = main(args)
    except KeyboardInterrupt:
        exit_code = 130
    except BaseException:
        traceback.print_exc()
        exit_code = 1
    if args.log:
        # Without this a failed run leaves no trace: Task Scheduler only records an exit code.
        print(f"[{datetime.datetime.now():%a %m/%d/%Y %H:%M:%S}] {args.command} exit code: {exit_code}")
    sys.exit(exit_code)
