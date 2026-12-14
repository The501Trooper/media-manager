"""The --plex stage: download the playlist into the Plex library and mirror it in Plex."""
import os
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from .. import paths, settings
from . import naming
from . import nfo
from . import client as plex_client
from . import state as plex_state
from . import recycle as recycle_cleanup
from ..download import ytdlp as ytdlp_download

REQUIRED_KEYS = ("server_url", "token", "library_section_id", "library_root")
DEFAULTS = {
    "playlist_name": "YouTube Queue",
    "recycle_label": "Recycle",
    "max_height": 1080,
    "scan_timeout_seconds": 600,
    "max_downloads_per_run": None,
}
STAGING_DIR = ".staging"
PLEXIGNORE_CONTENT = ".staging/*\n"
ALERT_AT_FAILURES = 3
ALERT_REASON_LEN = 120


ConfigError = settings.ConfigError


def load_config(path=None):
    """The "plex" section of settings.yaml, with defaults filled in."""
    name = os.path.basename(str(path or paths.SETTINGS))
    if not paths.resolve(path or paths.SETTINGS).exists():
        raise ConfigError(f"{name} not found")
    data = settings.load(path)["plex"]
    if not data:
        raise ConfigError(f"{name} has no plex section")
    unknown = set(data) - set(REQUIRED_KEYS) - set(DEFAULTS)
    if unknown:
        raise ConfigError(f"{name}: unknown setting(s) in plex: {', '.join(sorted(unknown))}")
    missing = [key for key in REQUIRED_KEYS if not data.get(key)]
    if missing:
        raise ConfigError(f"{name} plex section is missing: {', '.join(missing)}")
    return {**DEFAULTS, **data}


@dataclass
class Summary:
    downloaded: int = 0
    skipped: Counter = field(default_factory=Counter)
    failed: int = 0
    recycled: int = 0
    restored: int = 0
    deleted: int = 0
    bytes_freed: int = 0
    merged: int = 0
    labels_changed: int = 0
    playlist_changes: int = 0
    repeated_failures: list = field(default_factory=list)  # (video_id, short reason)
    blocked: str | None = None  # why YouTube refused all downloads this run
    warnings: list = field(default_factory=list)

    def text(self):
        skipped = sum(self.skipped.values())
        detail = ""
        if skipped:
            detail = " (" + ", ".join(f"{reason}: {n}" for reason, n in sorted(self.skipped.items())) + ")"
        text = (
            f"Plex: {self.downloaded} downloaded, {skipped} skipped{detail}, {self.failed} failing, "
            f"{self.recycled} recycled, {self.restored} restored, "
            f"{self.deleted} deleted ({self.bytes_freed / 1024 ** 3:.1f} GB freed), "
            f"{self.playlist_changes} playlist changes."
        )
        if self.blocked:
            text += f" Downloads blocked by YouTube: {self.blocked}"
        if self.merged:
            text += f" Repaired: merged {self.merged} duplicate show(s)."
        if self.warnings:
            text += " Warnings: " + "; ".join(self.warnings)
        return text


def _exists_in(library_root):
    return lambda relative_path: os.path.exists(os.path.join(library_root, relative_path))


def prepare_library(library_root):
    """Empty the staging folder and make sure Plex ignores it."""
    staging = os.path.join(library_root, STAGING_DIR)
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging, exist_ok=True)
    plexignore = os.path.join(library_root, ".plexignore")
    if not os.path.exists(plexignore):
        with open(plexignore, "w", encoding="utf-8", newline="\n") as f:
            f.write(PLEXIGNORE_CONTENT)
    return staging


def ensure_show_nfo(library_root, folder, channel, channel_id):
    """Write tvshow.nfo if the channel folder has none yet, and return its uniqueid.

    This must happen before the folder's first video file appears: Plex watches the
    filesystem (FSEventLibraryPartialScanEnabled) and scans immediately, and a show it
    creates without a uniqueid gets a title-based identity. Adding the uniqueid later
    changes that identity, which is what made Plex show the same channel twice.
    """
    show_dir = os.path.join(library_root, folder)
    os.makedirs(show_dir, exist_ok=True)
    tvshow = os.path.join(show_dir, "tvshow.nfo")
    existing = nfo.read_uniqueid(tvshow)
    if existing is not None:
        return existing
    if not os.path.exists(tvshow):
        nfo.write_nfo(tvshow, nfo.tvshow_nfo(channel=channel, description=None, channel_id=channel_id))
    return channel_id


def place_video(result, state, library_root, now, video_dir=None):
    """Move a staged download into Channel/Season YYYY, write its NFO and record it.

    Metadata is written first and the video file moved last, because the arrival of the
    video is what triggers Plex's filesystem scan.

    With video_dir, the video file goes there instead under its library name (for a
    converter to process and later move into the season folder), while the NFO and
    thumbnail still go to the season folder, which also keeps its episode number taken.
    Returns where the video file was put.
    """
    info = result.info
    video_id = info["id"]
    upload_date = naming.upload_date_from_info(info)
    if upload_date is None:
        raise ValueError("no upload date")
    channel = info.get("channel") or info.get("uploader") or "Unknown Channel"
    folder = naming.channel_folder(channel)
    season = int(upload_date[:4])
    season_dir = os.path.join(library_root, folder, f"Season {season}")
    os.makedirs(season_dir, exist_ok=True)
    ensure_show_nfo(library_root, folder, channel, info.get("channel_id"))

    used = plex_state.used_episodes(state, folder, season) | naming.episodes_in_filenames(os.listdir(season_dir), season)
    episode = naming.episode_number(upload_date, naming.next_counter(upload_date, used))
    basename = naming.episode_basename(library_root, folder, season, episode, upload_date, info.get("title"), video_id)

    nfo.write_nfo(os.path.join(season_dir, basename + ".nfo"), nfo.episode_nfo(
        title=info.get("title") or "Untitled", channel=channel, season=season, episode=episode,
        upload_date=upload_date, description=info.get("description"), duration=info.get("duration"),
        video_id=video_id,
    ))
    if result.thumbnail_file:
        shutil.move(result.thumbnail_file, os.path.join(season_dir, basename + ".jpg"))
    video_path = os.path.join(season_dir, basename + os.path.splitext(result.video_file)[1])
    if video_dir is None:
        placed_path = video_path
        shutil.move(result.video_file, placed_path)
    else:
        placed_path = os.path.join(video_dir, os.path.basename(video_path))
        # Copied under a temporary extension and renamed in place, so a converter watching
        # video_dir never picks up a half-copied file from another drive.
        os.makedirs(video_dir, exist_ok=True)
        partial = placed_path + ".partial"
        shutil.move(result.video_file, partial)
        os.replace(partial, placed_path)
    info_json = os.path.join(os.path.dirname(result.video_file), f"{video_id}.info.json")
    if os.path.exists(info_json):
        os.remove(info_json)

    plex_state.record_download(
        state, video_id, folder=folder, channel=channel, channel_id=info.get("channel_id"),
        title=info.get("title"), upload_date=upload_date, timestamp=info.get("timestamp"),
        duration=info.get("duration"), season=season, episode=episode,
        video_path=os.path.relpath(video_path, library_root), now=now,
    )
    return placed_path


def short_reason(message):
    """A yt-dlp error trimmed for an alert: "ERROR: [youtube] <id>: " prefix dropped."""
    message = re.sub(r"^ERROR: \[[^\]]+\] [\w-]+: ", "", message.strip())
    if len(message) > ALERT_REASON_LEN:
        message = message[:ALERT_REASON_LEN - 3] + "..."
    return message


def _record_failure(state, video_id, message, now, summary):
    print(f"--- WARNING: {video_id} failed: {message}")
    if plex_state.record_failure(state, video_id, message, now) == ALERT_AT_FAILURES:
        summary.repeated_failures.append((video_id, short_reason(message)))


def download_pending(state, playlist_ids, config, staging, summary, now, save):
    """Download everything the state says is needed, saving state after every video."""
    library_root = config["library_root"]
    pending = plex_state.select_downloads(state, playlist_ids, _exists_in(library_root), now)
    limit = config["max_downloads_per_run"]
    if limit is not None:
        pending = pending[:limit]
    placed = []
    for index, video_id in enumerate(pending, 1):
        print(f"--- [{index}/{len(pending)}] Downloading {video_id}")
        result = ytdlp_download.download_video(video_id, staging, config["max_height"])
        if result.status == "downloaded":
            try:
                place_video(result, state, library_root, now)
                placed.append(video_id)
                summary.downloaded += 1
            except Exception as e:
                _record_failure(state, video_id, f"placing file failed: {e}", now, summary)
        elif result.status == "blocked":
            # Every remaining video would hit the same wall, and each extra request makes
            # YouTube more suspicious, so stop here. Nothing is recorded against the videos:
            # they download normally once the cookies are fixed.
            print(f"--- ERROR: YouTube is blocking downloads, stopping: {result.reason}")
            summary.blocked = result.reason
            break
        elif result.status == "skipped":
            print(f"--- Skipped {video_id}: {result.reason}")
            plex_state.record_skip(state, video_id, result.reason, now)
            summary.skipped[result.reason] += 1
        else:
            _record_failure(state, video_id, result.reason, now, summary)
        save(state)
    return placed


def ensure_channel_assets(state, library_root, summary):
    """Give each downloaded channel folder a tvshow.nfo and poster.jpg (spec §7.4)."""
    channels = {}
    for entry in state["videos"].values():
        if entry["status"] in plex_state.DOWNLOADED and entry.get("folder"):
            channels.setdefault(entry["folder"], entry)
    for folder, entry in sorted(channels.items()):
        show_dir = os.path.join(library_root, folder)
        poster = os.path.join(show_dir, "poster.jpg")
        tvshow = os.path.join(show_dir, "tvshow.nfo")
        if not os.path.isdir(show_dir) or (os.path.exists(poster) and os.path.exists(tvshow)):
            continue
        channel_id = entry.get("channel_id")
        description = None
        try:
            if not channel_id:
                raise ValueError("no channel_id recorded")
            description, avatar_url = ytdlp_download.fetch_channel_info(f"https://www.youtube.com/channel/{channel_id}")
            if avatar_url and not os.path.exists(poster):
                ytdlp_download.save_image_as_jpg(avatar_url, poster)
        except Exception as e:
            print(f"--- WARNING: channel art for {folder} failed: {e}")
            summary.warnings.append(f"channel art for {folder} failed: {e}")
        if description or not os.path.exists(tvshow):
            # Never replace an id the show already has: that would re-identify the show
            # and leave Plex holding two entries for this folder.
            nfo.write_nfo(tvshow, nfo.tvshow_nfo(
                channel=entry.get("channel") or folder, description=description,
                channel_id=nfo.read_uniqueid(tvshow) or channel_id,
            ))


def _active(state, video_id):
    return state["videos"].get(video_id, {}).get("status") == plex_state.ACTIVE


def update_plex(state, playlist_ids, placed, config, summary, save):
    """Delete recycled videos, scan, then reconcile Recycle labels and the playlist.

    Any Plex failure becomes a warning.
    """
    try:
        server, section = plex_client.connect(config["server_url"], config["token"], config["library_section_id"])
        label = config["recycle_label"]

        # Labels seen here were applied on an earlier run, so a video removed from YouTube
        # gets one run of grace (re-add it to keep it) before its files are deleted.
        labelled = plex_client.labelled_ids(section, label)
        episodes = plex_client.map_episodes(section)
        deleted, freed, warnings = recycle_cleanup.delete_recycled(labelled, state, episodes, config["library_root"])
        summary.deleted, summary.bytes_freed = len(deleted), freed
        summary.warnings.extend(warnings)
        if deleted:
            save(state)

        if placed or deleted:
            episodes, missing = plex_client.scan_and_wait(section, placed, config["scan_timeout_seconds"])
            if missing:
                summary.warnings.append(f"{len(missing)} new video(s) not visible in Plex yet")
            if deleted:
                if plex_client.wait_for_scan(server, config["library_section_id"], config["scan_timeout_seconds"]):
                    section.emptyTrash()
                    episodes = plex_client.map_episodes(section)
                else:
                    summary.warnings.append(
                        "Plex scan still running; trash not emptied (deleted episodes vanish after a later scan)")
        else:
            unseen = [v for v in playlist_ids if _active(state, v) and v not in episodes]
            if unseen:
                section.update()
                summary.warnings.append(f"{len(unseen)} downloaded video(s) not in Plex yet; scan started")

        # Repair any channel Plex has split into two shows. Merging moves episodes to a
        # new parent, so the episode map is rebuilt before it is used for labels/playlist.
        merged = plex_client.merge_duplicate_shows(section)
        if merged:
            summary.merged = sum(count - 1 for _, count in merged)
            episodes = plex_client.map_episodes(section)

        added, removed = plex_client.reconcile_labels(state["videos"], episodes, labelled, label)
        summary.labels_changed = len(added) + len(removed)

        desired = [v for v in playlist_ids if _active(state, v) and v in episodes]
        summary.playlist_changes = plex_client.reconcile_playlist(server, config["playlist_name"], desired, episodes)
    except Exception as e:
        print(f"--- WARNING: Plex update failed: {e}")
        summary.warnings.append(f"Plex update failed: {e}")


def sync(playlist_ids, config, now=None, state_path=plex_state.DEFAULT_PATH):
    """Run the whole --plex stage for the playlist order produced by the sort."""
    now = now or datetime.now()
    summary = Summary()
    playlist_ids = list(dict.fromkeys(playlist_ids))
    library_root = config["library_root"]

    staging = prepare_library(library_root)
    state = plex_state.load_state(state_path)
    membership = plex_state.apply_playlist_membership(state, playlist_ids, _exists_in(library_root))
    summary.recycled = len(membership["recycled"])
    summary.restored = len(membership["restored"])

    def save(current):
        plex_state.save_state(current, state_path)

    save(state)
    placed = download_pending(state, playlist_ids, config, staging, summary, now, save)
    ensure_channel_assets(state, library_root, summary)
    update_plex(state, playlist_ids, placed, config, summary, save)
    summary.failed = plex_state.count_status(state, plex_state.FAILED, playlist_ids)
    print(f"--- {summary.text()}")
    return summary
