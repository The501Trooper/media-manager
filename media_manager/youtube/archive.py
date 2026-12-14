import json
import os

from .. import paths

DEFAULT_PATH = paths.SORTER_ARCHIVE


def _resolve(path):
    return str(paths.resolve(path, paths.DATA))


def load_archive(path=DEFAULT_PATH):
    file_path = _resolve(path)
    if not os.path.exists(file_path):
        return set()
    with open(file_path, "r", encoding="utf-8") as f:
        return set(json.load(f))


def save_archive(archive, path=DEFAULT_PATH):
    file_path = _resolve(path)
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(sorted(archive), f, indent=2)


def record_seen(archive, video_ids, path=DEFAULT_PATH):
    """Union the given video ids into the archive and persist immediately."""
    before = len(archive)
    archive.update(video_ids)
    if len(archive) != before:
        save_archive(archive, path)


def is_known(archive, video_id):
    return video_id in archive
