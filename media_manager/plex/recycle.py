"""Delete videos labelled Recycle in Plex: their files, state entries and empty folders."""
import os
import shutil

from . import client as plex_client
from . import state as plex_state
from ..download import ytdlp as ytdlp_download


def select_deletions(labelled_ids, state, episodes):
    """Labelled IDs that are in Plex and not active in the state file, so safe to delete."""
    videos = state["videos"]
    return sorted(
        video_id for video_id in labelled_ids
        if video_id in episodes and videos.get(video_id, {}).get("status") != plex_state.ACTIVE
    )


def _inside(library_root, path):
    root = os.path.normcase(os.path.abspath(library_root))
    target = os.path.normcase(os.path.abspath(path))
    try:
        return target != root and os.path.commonpath([root, target]) == root
    except ValueError:  # different drives
        return False


def delete_video(video_id, video_paths, library_root):
    """Delete an episode's video files plus same-named sidecars (.nfo, .jpg, subtitles). Returns bytes freed."""
    for path in video_paths:
        if not _inside(library_root, path) or plex_client.video_id_from_path(path) != video_id:
            raise ValueError(f"refusing to delete {path}")
    freed = 0
    for path in video_paths:
        folder = os.path.dirname(path)
        if not os.path.isdir(folder):
            continue
        prefix = os.path.splitext(os.path.basename(path))[0] + "."
        for name in os.listdir(folder):
            if name.startswith(prefix):
                file_path = os.path.join(folder, name)
                freed += os.path.getsize(file_path)
                os.remove(file_path)
    return freed


def _has_videos(directory):
    for _, _, files in os.walk(directory):
        if any(name.lower().endswith(ytdlp_download.VIDEO_EXTENSIONS) for name in files):
            return True
    return False


def remove_empty_folders(library_root, folders):
    """Delete channel folders with no videos left, otherwise their season folders with no videos."""
    root = os.path.normpath(os.path.abspath(library_root))
    removed = []
    for folder in sorted(set(folders)):
        channel_dir = os.path.normpath(os.path.join(root, folder))
        if (os.path.dirname(channel_dir) != root or os.path.basename(channel_dir).startswith(".")
                or not os.path.isdir(channel_dir)):
            continue
        if not _has_videos(channel_dir):
            shutil.rmtree(channel_dir)
            removed.append(channel_dir)
            continue
        for name in os.listdir(channel_dir):
            season_dir = os.path.join(channel_dir, name)
            if os.path.isdir(season_dir) and not _has_videos(season_dir):
                shutil.rmtree(season_dir)
                removed.append(season_dir)
    return removed


def delete_recycled(labelled_ids, state, episodes, library_root):
    """Delete every safe Recycle-labelled video. Returns (deleted_ids, bytes_freed, warnings)."""
    deleted, freed, warnings, folders = [], 0, [], set()
    for video_id in select_deletions(labelled_ids, state, episodes):
        paths = [part.file for media in episodes[video_id].media for part in media.parts]
        try:
            freed += delete_video(video_id, paths, library_root)
        except Exception as e:
            print(f"--- WARNING: could not delete {video_id}: {e}")
            warnings.append(f"could not delete {video_id}: {e}")
            continue
        print(f"--- Deleted recycled video {video_id}")
        state["videos"].pop(video_id, None)
        deleted.append(video_id)
        folders.update(os.path.relpath(path, library_root).split(os.sep)[0] for path in paths)
    remove_empty_folders(library_root, folders)
    return deleted, freed, warnings
