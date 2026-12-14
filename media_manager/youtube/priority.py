import json
import os

from .. import paths

DEFAULT_PATH = paths.PRIORITY


def load_channels(path=DEFAULT_PATH):
    """Load channel priority config. Array order = priority rank."""
    file_path = paths.resolve(path, paths.CONFIG)
    if not os.path.exists(file_path):
        return []
    with open(file_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _normalize(name):
    return (name or "").strip().casefold()


def get_priority(channel_name, channels):
    target = _normalize(channel_name)
    for index, entry in enumerate(channels):
        if _normalize(entry["name"]) == target:
            return index
    return 999


def subscribed_channels(channels):
    return [c for c in channels if c.get("subscribed")]
