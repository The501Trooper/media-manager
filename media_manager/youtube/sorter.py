"""Sort the YouTube watch-queue playlist: add new uploads, then order by channel priority."""
from . import api as youtube_api
from . import archive as archive_module
from . import priority as config
from . import rules as video_rules
from . import scan as ytdlp_scan

# Set from the "youtube" section of settings.yaml by configure().
TARGET_PLAYLIST_ID = "YOUR_PLAYLIST_ID"


def configure(youtube_settings):
    global TARGET_PLAYLIST_ID
    TARGET_PLAYLIST_ID = youtube_settings["target_playlist_id"]


class AuthError(Exception):
    """YouTube authentication failed; the caller should stop cleanly."""


def make_youtube_client():
    """Lazily authenticate: only hit Google at all once a mutation is actually needed."""
    client = {}

    def get():
        if 'youtube' not in client:
            try:
                client['youtube'] = youtube_api.get_authenticated_service()
            except Exception as e:
                # Raise instead of returning None: callers pass the result straight to
                # the API client, so None used to surface as a confusing AttributeError.
                # token.pickle is deliberately left in place - deleting it sends the next
                # scheduled run into the interactive OAuth flow, which blocks with no
                # browser until Task Scheduler kills it at the execution time limit.
                raise AuthError(str(e)) from e
        return client['youtube']

    return get


MISSING_DATE_SENTINEL = "9999-99-99T99:99:99Z"


def dedupe(live):
    """Split a live scan into first-occurrence videos and duplicate video_ids."""
    seen = set()
    deduped = []
    duplicate_ids = []
    for v in live:
        if v['video_id'] in seen:
            duplicate_ids.append(v['video_id'])
        else:
            seen.add(v['video_id'])
            deduped.append(v)
    return deduped, duplicate_ids


def build_target_order(current, new_candidates, channels_config, dates):
    """Full sort of all videos by (priority, channel.lower(), upload_date).

    `dates` maps video_id -> ISO 8601 publishedAt string (from
    youtube_api.get_video_dates). A video missing from `dates` sorts to the
    end of its channel's block via MISSING_DATE_SENTINEL, with a warning.
    """
    def key(v):
        priority = config.get_priority(v['channel'], channels_config)
        date = dates.get(v['video_id'])
        if date is None:
            print(f"--- WARNING: no upload date for {v['video_id']} ({v.get('title', 'Unknown Title')}); sorting to end of its block")
            date = MISSING_DATE_SENTINEL
        return (priority, (v['channel'] or "").lower(), date)

    return sorted(current + new_candidates, key=key)


def sync_to_target(get_youtube, current, target, item_ids):
    """Greedy cursor-based diff: mutate the live playlist with the minimum insert/move
    calls needed to make it exactly match `target` order. `item_ids` maps video_id ->
    item_id for videos already in the live playlist (from the initial snapshot)."""
    working = list(current)

    moved = inserted = 0
    cursor = 0
    for target_item in target:
        vid = target_item['video_id']
        found_index = next((i for i in range(cursor, len(working)) if working[i]['video_id'] == vid), None)
        if found_index == cursor:
            cursor += 1
            continue
        if found_index is not None:
            item_id = item_ids.get(vid)
            if item_id:
                youtube_api.move_video(get_youtube(), TARGET_PLAYLIST_ID, item_id, vid, cursor)
                moved += 1
            item = working.pop(found_index)
            working.insert(cursor, item)
        else:
            youtube_api.insert_video(get_youtube(), TARGET_PLAYLIST_ID, vid, cursor)
            working.insert(cursor, target_item)
            inserted += 1
        cursor += 1
    return inserted, moved


def remove_duplicates(get_youtube, duplicate_ids, snapshot):
    """Delete all but one item_id for each duplicated video_id, using an already-fetched snapshot."""
    if not duplicate_ids:
        return 0
    by_video = {}
    for v in snapshot:
        by_video.setdefault(v['video_id'], []).append(v['item_id'])
    removed = 0
    for vid in set(duplicate_ids):
        ids = by_video.get(vid, [])
        for extra_item_id in ids[1:]:
            try:
                youtube_api.delete_video(get_youtube(), extra_item_id)
                removed += 1
            except Exception as e:
                print(f"--- WARNING: failed to remove duplicate {vid}: {e}")
    return removed


def run(get_youtube, channels_config, archive):
    # The live queue is read via the Data API because moves and deletes need each
    # entry's playlist item_id, which yt-dlp cannot provide. (Flat yt-dlp scans do
    # now report each video's real channel.) This costs one cheap `list` call per
    # 50 items; insert/move/delete remain the only calls we try to minimize.
    snapshot = youtube_api.get_playlist_snapshot(get_youtube(), TARGET_PLAYLIST_ID)
    item_ids = {}
    for v in snapshot:
        item_ids.setdefault(v['video_id'], v['item_id'])

    current, duplicate_ids = dedupe(snapshot)
    archive_module.record_seen(archive, [v['video_id'] for v in current])

    if duplicate_ids:
        print(f"--- Found {len(duplicate_ids)} duplicate video(s) in the queue, removing extras...")
        remove_duplicates(get_youtube, duplicate_ids, snapshot)

    new_candidates = []
    seen_this_run = set()
    current_ids = {v['video_id'] for v in current}
    for entry in config.subscribed_channels(channels_config):
        found = ytdlp_scan.scan_channel(entry.get('url'), entry.get('check_count', 5))
        for vid in reversed(found):  # oldest-of-batch first
            vid_id = vid['video_id']
            if archive_module.is_known(archive, vid_id) or vid_id in seen_this_run or vid_id in current_ids:
                continue
            reason = video_rules.skip_reason(vid.get('availability'), vid.get('live_status'))
            if reason:
                print(f"--- Skipping {vid_id} ({vid['title']}): {reason}")
                continue
            if entry.get('keywords_check') == True:
                valid_keywords = check_keywords(entry, vid)
                if not valid_keywords:
                    continue
            seen_this_run.add(vid_id)
            new_candidates.append({'video_id': vid_id, 'channel': entry['name'], 'title': vid['title']})

    all_ids = [v['video_id'] for v in current] + [c['video_id'] for c in new_candidates]
    dates = youtube_api.get_video_dates(get_youtube(), all_ids)
    target = build_target_order(current, new_candidates, channels_config, dates)
    inserted, moved = sync_to_target(get_youtube, current, target, item_ids)
    archive_module.record_seen(archive, [c['video_id'] for c in new_candidates])

    if not duplicate_ids and inserted == 0 and moved == 0:
        print("--- Nothing to do. Queue already correct.")
    else:
        print(f"--- Done: {inserted} inserted, {moved} moved, {len(duplicate_ids)} duplicate(s) removed.")
    return target

def check_keywords(entry, vid):
    for keyword in entry.get('keywords', []):
        if keyword.lower() in vid['title'].lower():
            return True
    return False
