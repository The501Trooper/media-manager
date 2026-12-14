"""plex_library.json: what has been downloaded, skipped or recycled, keyed by video ID."""
import json
import os
from datetime import datetime, timedelta

from .. import paths
from ..youtube import rules as video_rules

DEFAULT_PATH = paths.PLEX_STATE

ACTIVE = "active"
RECYCLE = "recycle"
SKIPPED = "skipped"
FAILED = "failed"
DOWNLOADED = {ACTIVE, RECYCLE}

DAILY_RETRY = timedelta(hours=24)
MAX_ERROR_LEN = 200


def _resolve(path):
    return str(paths.resolve(path, paths.DATA))


def _iso(now):
    return now.isoformat(timespec="seconds")


def load_state(path=DEFAULT_PATH):
    file_path = _resolve(path)
    if not os.path.exists(file_path):
        return {"version": 1, "videos": {}}
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(state, path=DEFAULT_PATH):
    """Write to a temp file then rename, so a crash never leaves half a file."""
    file_path = _resolve(path)
    tmp_path = file_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, file_path)


def apply_playlist_membership(state, playlist_ids, file_exists):
    """Update statuses from playlist membership (spec §9.2)."""
    in_playlist = set(playlist_ids)
    result = {"recycled": [], "restored": [], "removed": []}
    videos = state["videos"]
    for video_id, entry in list(videos.items()):
        status = entry["status"]
        if video_id in in_playlist:
            if status == RECYCLE:
                entry["status"] = ACTIVE
                result["restored"].append(video_id)
        elif status == ACTIVE:
            entry["status"] = RECYCLE
            result["recycled"].append(video_id)
        elif status in (SKIPPED, FAILED) or not file_exists(entry["video_path"]):
            del videos[video_id]
            result["removed"].append(video_id)
    return result


def _daily_retry_due(entry, now):
    last_checked = entry.get("last_checked")
    if not last_checked:
        return True
    return now - datetime.fromisoformat(last_checked) >= DAILY_RETRY


def select_downloads(state, playlist_ids, file_exists, now):
    """Playlist-ordered IDs that need a download attempt this run (spec §9.3)."""
    pending = []
    for video_id in dict.fromkeys(playlist_ids):
        entry = state["videos"].get(video_id)
        if entry is None:
            pending.append(video_id)
            continue
        status = entry["status"]
        if status in DOWNLOADED:
            if not file_exists(entry["video_path"]):
                pending.append(video_id)
        elif status == FAILED:
            pending.append(video_id)
        elif entry.get("reason") in video_rules.RETRY_EVERY_RUN or _daily_retry_due(entry, now):
            pending.append(video_id)
    return pending


def record_download(state, video_id, *, folder, channel, channel_id, title, upload_date,
                    timestamp, duration, season, episode, video_path, now):
    state["videos"][video_id] = {
        "status": ACTIVE,
        "reason": None,
        "folder": folder,
        "channel": channel,
        "channel_id": channel_id,
        "title": title,
        "upload_date": upload_date,
        "timestamp": timestamp,
        "duration": duration,
        "season": season,
        "episode": episode,
        "video_path": video_path,
        "downloaded_at": _iso(now),
        "last_checked": _iso(now),
        "fail_count": 0,
    }


def record_skip(state, video_id, reason, now):
    entry = state["videos"].setdefault(video_id, {"fail_count": 0})
    entry.update(status=SKIPPED, reason=reason, last_checked=_iso(now))


def record_failure(state, video_id, message, now):
    entry = state["videos"].setdefault(video_id, {"fail_count": 0})
    entry.update(status=FAILED, reason=f"error: {message[:MAX_ERROR_LEN]}", last_checked=_iso(now))
    entry["fail_count"] = entry.get("fail_count", 0) + 1
    return entry["fail_count"]


def used_episodes(state, folder, season):
    return {
        e["episode"] for e in state["videos"].values()
        if e["status"] in DOWNLOADED and e.get("folder") == folder and e.get("season") == season
    }


def count_status(state, status, video_ids):
    videos = state["videos"]
    return sum(1 for video_id in set(video_ids) if videos.get(video_id, {}).get("status") == status)
