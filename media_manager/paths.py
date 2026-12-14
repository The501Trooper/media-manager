"""Every file the app reads or writes, resolved from the project root.

Nothing depends on the current directory, so Task Scheduler (or any shell) can start the
app from anywhere. Set MEDIA_MANAGER_HOME to run against a different project folder.
"""
import os
from pathlib import Path

ROOT = Path(os.environ.get("MEDIA_MANAGER_HOME") or Path(__file__).resolve().parent.parent)

CONFIG = ROOT / "config"
SECRETS = ROOT / "secrets"
COOKIES = ROOT / "cookies"
DATA = ROOT / "data"
ARCHIVES = DATA / "archives"
LISTS = ROOT / "lists"
LOGS = ROOT / "logs"
LOCKS = ROOT / "locks"
CLAIMS = LOCKS / "claims"

SETTINGS = CONFIG / "settings.yaml"
PRIORITY = CONFIG / "priority.json"
JOBS = CONFIG / "jobs.yaml"
MEDIA = ROOT / "media.yaml"
SECRETS_FILE = CONFIG / "secrets.yaml"

CLIENT_SECRETS = SECRETS / "client_secrets.json"
TOKEN = SECRETS / "token.pickle"

SORTER_ARCHIVE = DATA / "archive.json"
PLEX_STATE = DATA / "plex_library.json"
LIBRARY_ARCHIVE = DATA / "download_archive.txt"
LIBRARY_LIST = LISTS / "videos.txt"

KEEP_LOGS = 5  # per-run logs (logs/<command>-<date>-<time>.log) kept per command
LIBRARY_LOCK = LOCKS / "library.lock"
JOBS_LOCK = LOCKS / "jobs.lock"
CONVERT_LOCK = LOCKS / "convert.lock"
DOWNLOAD_LOCK = LOCKS / "download.lock"
PODCASTS_LOCK = LOCKS / "podcasts.lock"
RUN_LOCK = LOCKS / "run.lock"


def resolve(path, base=ROOT):
    """An absolute path as-is; a relative one under `base` (the project root by default)."""
    path = Path(path)
    return path if path.is_absolute() else Path(base) / path
