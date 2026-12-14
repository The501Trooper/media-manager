"""Download the videos listed in a text file into the Plex library, with metadata, without any syncing.

Each line holds a video ID, a video URL, a playlist URL (youtube.com/playlist?list=...) or a
channel URL (youtube.com/@name, optionally ending /videos, /shorts or /streams; a bare channel
means its /videos tab). Playlists and channels expand to every video in them. A watch URL that
also carries &list= is just that one video. Blank lines and lines starting with # are ignored.
Videos land in Channel/Season YYYY with the same names, NFOs and channel art as a --plex
run, but are never recorded in data/plex_library.json, so the sync never recycles or deletes them.

The video file itself goes to the converter's to-do folder (downloads.convert_dir in
settings.yaml) under its library name, "<Channel folder> - SYYYYE... - ...", for the scheduled
converter to shrink and move into <root>\\<Channel folder>\\Season YYYY. Its NFO and
thumbnail go straight to that season folder. --no-convert puts the video there directly.

Each video placed in the library is recorded in a yt-dlp format download archive
(data/download_archive.txt by default), and videos already in it are skipped,
so a list can be re-run to pick up only what is new in its playlists and channels.

With no file given, lists/videos.txt is read.

Usage: media-manager library [videos.txt] [--root D:\\Plex\\YouTube]
           [--max-height 1080] [--archive download_archive.txt]
           [--convert-dir P:\\Videos\\Convert\\To-Do | --no-convert]
"""
import argparse
import os
import re
import shutil
from datetime import datetime

from .. import paths
from ..plex import sync as plex_sync
from . import ytdlp as ytdlp_download
from ..youtube import scan as ytdlp_scan

VIDEO_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/|/live/|/embed/)([A-Za-z0-9_-]{11})")
BARE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
DEFAULT_ARCHIVE = str(paths.LIBRARY_ARCHIVE)
DEFAULT_LIST = str(paths.LIBRARY_LIST)
DEFAULT_CONVERT_DIR = r"P:\Videos\Convert\To-Do"  # replaced by downloads.convert_dir by configure()


def configure(download_settings):
    global DEFAULT_CONVERT_DIR
    DEFAULT_CONVERT_DIR = download_settings["convert_dir"]
PLAYLIST_ID = re.compile(r"[?&]list=([A-Za-z0-9_-]+)")
CHANNEL = re.compile(r"youtube\.com/(@[^/?#]+|(?:channel|c|user)/[^/?#]+)(?:/(videos|shorts|streams)\b)?")


def video_id_from_line(line):
    if BARE_ID.fullmatch(line):
        return line
    match = VIDEO_ID.search(line)
    return match.group(1) if match else None


def list_url_from_line(line):
    """The canonical playlist or channel-tab URL a line points at, or None."""
    playlist = PLAYLIST_ID.search(line)
    if playlist:
        return f"https://www.youtube.com/playlist?list={playlist.group(1)}"
    channel = CHANNEL.search(line)
    if channel:
        return f"https://www.youtube.com/{channel.group(1)}/{channel.group(2) or 'videos'}"
    return None


def ids_from_lines(lines, expand_list=ytdlp_scan.list_video_ids):
    ids = []

    def add(video_id):
        if video_id not in ids:
            ids.append(video_id)

    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        video_id = video_id_from_line(line)
        if video_id is not None:
            add(video_id)
            continue
        list_url = list_url_from_line(line)
        if list_url is None:
            print(f"--- WARNING: line {number}: no video ID, playlist or channel in {line!r}")
            continue
        list_ids = expand_list(list_url)
        if not list_ids:
            print(f"--- WARNING: line {number}: no videos found in {list_url}")
        else:
            print(f"{list_url}: {len(list_ids)} videos")
        for video_id in list_ids:
            add(video_id)
    return ids


def read_video_ids(path, expand_list=ytdlp_scan.list_video_ids):
    with open(path, "r", encoding="utf-8-sig") as f:
        return ids_from_lines(f, expand_list)


def load_archive(path):
    """Video IDs in a yt-dlp download archive (lines of "youtube <id>")."""
    if not os.path.exists(path):
        return set()
    with open(path, "r", encoding="utf-8") as f:
        return {parts[1] for parts in (line.split() for line in f) if len(parts) == 2 and parts[0] == "youtube"}


def record_in_archive(path, video_id):
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"youtube {video_id}\n")


def default_root():
    try:
        return plex_sync.load_config()["library_root"]
    except plex_sync.ConfigError:
        return None


def add_arguments(parser):
    parser.add_argument("file", nargs="?", default=DEFAULT_LIST,
                        help="text file with one video ID, video URL, playlist URL or channel URL per line "
                             "(default: lists/videos.txt)")
    parser.add_argument("--root", default=None, help="library folder (default: plex.library_root in settings.yaml)")
    parser.add_argument("--max-height", type=int, default=plex_sync.DEFAULTS["max_height"])
    parser.add_argument("--archive", default=DEFAULT_ARCHIVE,
                        help="yt-dlp download archive of videos already placed (default: data/download_archive.txt)")
    parser.add_argument("--convert-dir", default=None,
                        help="folder the video files go to for conversion (default: downloads.convert_dir in settings.yaml)")
    parser.add_argument("--no-convert", action="store_true",
                        help="put video files straight into the library instead of the convert folder")


def run(args):
    """Returns the process exit code: 0 even when some videos fail, as before; 2 for bad arguments."""
    root = args.root or default_root()
    if not root:
        print("--- ERROR: --root is required when settings.yaml has no plex.library_root")
        return 2
    args.root = root
    video_dir = None if args.no_convert else (args.convert_dir or DEFAULT_CONVERT_DIR)

    cookies_problem = ytdlp_download.cookies_file_problem()
    if cookies_problem:
        print(f"--- WARNING: {cookies_problem}")
    archived = load_archive(args.archive)
    listed = read_video_ids(args.file)
    video_ids = [video_id for video_id in listed if video_id not in archived]
    print(f"{len(listed)} videos listed, {len(listed) - len(video_ids)} already in {args.archive}, {len(video_ids)} to download.")
    # A subfolder of .staging, so it stays hidden from Plex by the library's .plexignore
    # without colliding with the staging folder a scheduled --plex run empties.
    staging = os.path.join(args.root, plex_sync.STAGING_DIR, "manual")
    os.makedirs(staging, exist_ok=True)
    plexignore = os.path.join(args.root, ".plexignore")
    if not os.path.exists(plexignore):
        with open(plexignore, "w", encoding="utf-8", newline="\n") as f:
            f.write(plex_sync.PLEXIGNORE_CONTENT)

    state = {"version": 1, "videos": {}}  # throwaway: only used to fetch channel art below
    failed = []
    for n, video_id in enumerate(video_ids, 1):
        print(f"[{n}/{len(video_ids)}] {video_id}")
        result = ytdlp_download.download_video(video_id, staging, args.max_height)
        if result.status != "downloaded":
            print(f"    {result.status}: {result.reason}")
            failed.append(video_id)
            continue
        try:
            print(f"    -> {plex_sync.place_video(result, state, args.root, datetime.now(), video_dir)}")
        except Exception as e:
            print(f"    failed placing: {e}")
            failed.append(video_id)
            continue
        record_in_archive(args.archive, video_id)

    plex_sync.ensure_channel_assets(state, args.root, plex_sync.Summary())
    shutil.rmtree(staging, ignore_errors=True)
    print(f"Done: {len(video_ids) - len(failed)} downloaded, {len(failed)} not downloaded.")
    if failed:
        print("Not downloaded: " + " ".join(failed))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(parser)
    return run(parser.parse_args(argv))
