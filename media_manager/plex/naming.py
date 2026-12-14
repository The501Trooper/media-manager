"""Windows-safe file and folder names for the Plex YouTube library."""
import os
import re
from datetime import datetime, timezone

ILLEGAL_MAP = str.maketrans({
    "<": "＜", ">": "＞", ":": "：", '"': "＂", "/": "／",
    "\\": "＼", "|": "｜", "?": "？", "*": "＊",
})
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
WHITESPACE = re.compile(r"\s+")
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
EPISODE_IN_NAME = re.compile(r" - S(\d{4})E(\d{8}|\d{6}) - ")
MAX_COUNTER = 999

MAX_FOLDER_LEN = 60
MAX_PATH_LEN = 240
MAX_EXT_LEN = len(".webm")
ELLIPSIS = "…"


def _finish(name, fallback):
    name = name.strip().rstrip(". ")
    if not name:
        return fallback
    if name.upper() in RESERVED:
        name += "_"
    return name


def sanitize(name, fallback):
    """Replace characters Windows forbids, drop control chars, tidy whitespace."""
    name = CONTROL_CHARS.sub(" ", name or "")
    name = name.translate(ILLEGAL_MAP)
    name = WHITESPACE.sub(" ", name)
    return _finish(name, fallback)


def channel_folder(channel):
    fallback = "Unknown Channel"
    return _finish(sanitize(channel, fallback)[:MAX_FOLDER_LEN], fallback)


def upload_date_from_info(info):
    """'YYYY-MM-DD' from yt-dlp's upload_date, else from the UTC timestamp, else None."""
    raw = info.get("upload_date")
    if raw and len(raw) == 8:
        return f"{raw[0:4]}-{raw[4:6]}-{raw[6:8]}"
    timestamp = info.get("timestamp")
    if timestamp:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d")
    return None


def episode_number(upload_date, counter):
    """MMDD + 2-digit counter, or past 99 videos on a day, 1 + MMDD + 3-digit counter.

    The leading 1 keeps those 8-digit numbers apart from the 6-digit ones: without it,
    Jan 1's 105th video (0101105) would equal Oct 11's 5th (101105).
    """
    mmdd = f"{upload_date[5:7]}{upload_date[8:10]}"
    if counter < 100:
        return int(f"{mmdd}{counter:02d}")
    return int(f"1{mmdd}{counter:03d}")


def episode_code(season, episode):
    return f"S{season}E{episode:06d}"


def episodes_in_filenames(filenames, season):
    """Episode numbers already used by files in a season folder."""
    found = set()
    for filename in filenames:
        match = EPISODE_IN_NAME.search(filename)
        if match and int(match.group(1)) == season:
            found.add(int(match.group(2)))
    return found


def next_counter(upload_date, used_episodes):
    """Next free counter for this date, given episode numbers already taken in the season."""
    taken = [c for c in range(1, MAX_COUNTER + 1) if episode_number(upload_date, c) in used_episodes]
    counter = max(taken, default=0) + 1
    if counter > MAX_COUNTER:
        raise ValueError(f"more than {MAX_COUNTER} episodes on {upload_date}")
    return counter


def episode_basename(library_root, folder, season, episode, upload_date, title, video_id):
    """Basename (no extension) whose full path stays within MAX_PATH_LEN; only the title is shortened."""
    prefix = f"{folder} - {episode_code(season, episode)} - {upload_date} - "
    suffix = f" [{video_id}]"
    season_dir = os.path.join(library_root, folder, f"Season {season}")
    budget = MAX_PATH_LEN - (len(season_dir) + 1 + len(prefix) + len(suffix) + MAX_EXT_LEN)
    clean = sanitize(title, "Untitled")
    if len(clean) > budget:
        clean = clean[:budget - 1].rstrip(". ") + ELLIPSIS
    return prefix + clean + suffix
