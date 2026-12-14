import datetime
import os
import pickle

import googleapiclient.discovery
import googleapiclient.errors
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow

from .. import paths

SCOPES = ["https://www.googleapis.com/auth/youtube"]


def get_authenticated_service():
    print("--- Initializing Authentication...")
    creds = None
    if os.path.exists(paths.TOKEN):
        with open(paths.TOKEN, 'rb') as token:
            creds = pickle.load(token)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(paths.CLIENT_SECRETS), SCOPES)
            creds = flow.run_local_server(port=0)
        with open(paths.TOKEN, 'wb') as token:
            pickle.dump(creds, token)
    return googleapiclient.discovery.build("youtube", "v3", credentials=creds)


def clean_playlist_id(playlist_id):
    return playlist_id.split("list=")[-1]


def get_playlist_snapshot(youtube, playlist_id):
    """Fetch the current playlist order without any per-video API calls.

    Returns an ordered list of {item_id, video_id, channel, title, position}.
    `channel` comes from snippet.videoOwnerChannelTitle - the video's actual
    channel, distinct from the playlist owner.
    """
    clean_id = clean_playlist_id(playlist_id)
    print(f"--- Fetching playlist snapshot for: {clean_id}")
    videos = []
    request = youtube.playlistItems().list(
        part="snippet,contentDetails", playlistId=clean_id, maxResults=50
    )
    while request:
        response = request.execute()
        for item in response['items']:
            snippet = item['snippet']
            videos.append({
                'item_id': item['id'],
                'video_id': item['contentDetails']['videoId'],
                'channel': snippet.get('videoOwnerChannelTitle', ''),
                'title': snippet.get('title', 'Unknown Title'),
                'position': snippet.get('position'),
            })
        request = youtube.playlistItems().list_next(request, response)
    videos.sort(key=lambda v: v['position'])
    return videos


def insert_video(youtube, playlist_id, video_id, position=None):
    clean_id = clean_playlist_id(playlist_id)
    snippet = {
        "playlistId": clean_id,
        "resourceId": {"kind": "youtube#video", "videoId": video_id},
    }
    if position is not None:
        snippet["position"] = position
    return youtube.playlistItems().insert(part="snippet", body={"snippet": snippet}).execute()


def delete_video(youtube, item_id):
    return youtube.playlistItems().delete(id=item_id).execute()


def move_video(youtube, playlist_id, item_id, video_id, position):
    clean_id = clean_playlist_id(playlist_id)
    body = {
        "id": item_id,
        "snippet": {
            "playlistId": clean_id,
            "position": position,
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        },
    }
    return youtube.playlistItems().update(part="snippet", body=body).execute()


def get_video_dates(youtube, video_ids):
    """Return {video_id: publishedAt} for the given video IDs.

    Batches into groups of 50 (the API's per-call id limit for videos.list).
    IDs missing from the response (deleted/private videos) are simply
    omitted from the returned dict - callers decide how to handle that.
    """
    dates = {}
    unique_ids = list(dict.fromkeys(video_ids))  # de-dupe, preserve order
    for i in range(0, len(unique_ids), 50):
        chunk = unique_ids[i:i + 50]
        response = youtube.videos().list(part="snippet", id=",".join(chunk)).execute()
        for item in response.get('items', []):
            dates[item['id']] = item['snippet']['publishedAt']
    return dates


def create_emergency_log(video_list):
    """Creates a text file with video links if restoration fails."""
    os.makedirs(paths.LOGS, exist_ok=True)
    log_name = paths.LOGS / f"failed_playlist_backup_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    print(f"--- Creating emergency log: {log_name}")
    with open(log_name, "w", encoding="utf-8") as f:
        f.write("YOUTUBE SORTER - EMERGENCY BACKUP\n")
        f.write(f"Created: {datetime.datetime.now()}\n")
        f.write("-" * 50 + "\n\n")
        for vid in video_list:
            f.write(f"Title: {vid.get('title', 'Unknown Title')}\n")
            f.write(f"Channel: {vid.get('channel', 'Unknown Channel')}\n")
            f.write(f"URL: https://www.youtube.com/watch?v={vid['video_id']}\n")
            f.write("-" * 30 + "\n")
    print(f"--- Log created successfully at {os.path.abspath(log_name)}")


def emergency_restore(youtube, playlist_id, master_list):
    """Best-effort restore: re-insert any video missing from the live playlist.

    Falls back to an emergency text log if the restore itself fails.
    """
    print("!!! Attempting Emergency Restore...")
    try:
        current = get_playlist_snapshot(youtube, playlist_id)
        current_ids = {v['video_id'] for v in current}
        for vid in master_list:
            if vid['video_id'] not in current_ids:
                insert_video(youtube, playlist_id, vid['video_id'], None)
        print("--- Emergency Restore finished.")
    except Exception as recovery_error:
        print(f"!!! Restore failed: {recovery_error}")
        create_emergency_log(master_list)
