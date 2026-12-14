"""Plex Media Server access: episodes by YouTube ID, scans, Recycle labels, playlist order."""
import re
import time

from plexapi.exceptions import BadRequest, NotFound
from plexapi.server import PlexServer

from . import playlist_plan
from . import state as plex_state

VIDEO_ID_IN_PATH = re.compile(r"\[([A-Za-z0-9_-]{11})\]\.[A-Za-z0-9]+$")


def video_id_from_path(path):
    match = VIDEO_ID_IN_PATH.search(path or "")
    return match.group(1) if match else None


def video_id_of(item):
    for media in getattr(item, "media", None) or []:
        for part in media.parts:
            video_id = video_id_from_path(part.file)
            if video_id:
                return video_id
    return None


def connect(server_url, token, section_id):
    server = PlexServer(server_url, token, timeout=30)
    return server, server.library.sectionByID(section_id)


def map_episodes(section):
    episodes = {}
    for episode in section.searchEpisodes():
        video_id = video_id_of(episode)
        if video_id and video_id not in episodes:
            episodes[video_id] = episode
    return episodes


def scan_and_wait(section, expected_ids, timeout_seconds, poll_seconds=5, sleep=time.sleep, clock=time.monotonic):
    """Scan the section, then poll until every expected video ID is visible or the timeout passes."""
    section.update()
    deadline = clock() + timeout_seconds
    while True:
        episodes = map_episodes(section)
        missing = set(expected_ids) - set(episodes)
        if not missing or clock() >= deadline:
            return episodes, missing
        sleep(poll_seconds)


def wait_for_scan(server, section_id, timeout_seconds, poll_seconds=5, sleep=time.sleep, clock=time.monotonic):
    """Poll until the section stops refreshing. True if the scan finished before the timeout.

    Uses server.library.sections(), which re-fetches /library/sections; a section
    object obtained earlier keeps its stale `refreshing` value.
    """
    deadline = clock() + timeout_seconds
    while True:
        sleep(poll_seconds)  # give Plex a moment to start the scan
        section = next((s for s in server.library.sections() if str(s.key) == str(section_id)), None)
        if section is None or not section.refreshing:
            return True
        if clock() >= deadline:
            return False


def merge_duplicate_shows(section):
    """Merge shows that share a title into one, keeping the biggest (ties: oldest).

    Plex splits a channel into two shows when the folder's tvshow.nfo identity changes
    after the first scan. Writing tvshow.nfo up front prevents new splits; this repairs
    any that already exist. Returns [(title, shows_merged), ...].
    """
    by_title = {}
    for show in section.all():
        by_title.setdefault(show.title, []).append(show)

    merged = []
    for title, shows in sorted(by_title.items()):
        if len(shows) < 2:
            continue
        keeper, *others = sorted(shows, key=lambda s: (-len(s.episodes()), s.addedAt, s.ratingKey))
        try:
            keeper.merge([s.ratingKey for s in others])
        except Exception as e:
            print(f"--- WARNING: could not merge duplicate show {title!r}: {e}")
            continue
        print(f"--- Merged {len(others)} duplicate show(s) into {title!r}")
        merged.append((title, len(shows)))
    return merged


def labelled_ids(section, label):
    """Video IDs of episodes carrying `label` (one filtered request)."""
    try:
        episodes = section.searchEpisodes(filters={"episode.label": label})
    except (BadRequest, NotFound):
        return set()  # the label doesn't exist on the server yet
    return {video_id for video_id in map(video_id_of, episodes) if video_id}


def reconcile_labels(videos, episodes, labelled, label):
    """Make Plex labels match state: recycle entries labelled, active entries not."""
    added, removed = [], []
    for video_id, entry in videos.items():
        episode = episodes.get(video_id)
        if episode is None:
            continue
        try:
            if entry["status"] == plex_state.RECYCLE and video_id not in labelled:
                episode.addLabel(label, locked=True)
                added.append(video_id)
            elif entry["status"] == plex_state.ACTIVE and video_id in labelled:
                episode.removeLabel(label, locked=True)
                removed.append(video_id)
        except Exception as e:
            print(f"--- WARNING: could not update '{label}' label for {video_id}: {e}")
    return added, removed


def _playlist_keys(items):
    """Unique keys per playlist item: the video ID, or '#<playlistItemID>' for duplicates/unknown files."""
    keys, by_key = [], {}
    for item in items:
        video_id = video_id_of(item)
        key = video_id if video_id and video_id not in by_key else f"#{item.playlistItemID}"
        keys.append(key)
        by_key[key] = item
    return keys, by_key


def _attempt(description, action):
    try:
        action()
        return True
    except Exception as e:
        print(f"--- WARNING: playlist {description} failed: {e}")
        return False


def reconcile_playlist(server, name, desired_ids, episodes):
    """Make playlist `name` hold exactly `desired_ids` in order. Returns the number of changes made."""
    try:
        playlist = server.playlist(name)
    except NotFound:
        if not desired_ids:
            return 0
        server.createPlaylist(name, items=[episodes[video_id] for video_id in desired_ids])
        return len(desired_ids)

    keys, by_key = _playlist_keys(playlist.items())
    ops = playlist_plan.plan(keys, desired_ids)
    changes = 0
    for op, key, _ in ops:
        if op == "remove":
            changes += _attempt(f"remove {key}", lambda: playlist.removeItems([by_key[key]]))
        elif op == "add":
            changes += _attempt(f"add {key}", lambda: playlist.addItems([episodes[key]]))

    moves = [(key, after) for op, key, after in ops if op == "move"]
    if moves:
        playlist = server.playlist(name)  # items() is cached; new items need their playlistItemIDs
        _, by_key = _playlist_keys(playlist.items())
        for key, after in moves:
            changes += _attempt(
                f"move {key}",
                lambda: playlist.moveItem(by_key[key], after=by_key[after] if after else None),
            )
    return changes
