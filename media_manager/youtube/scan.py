import json
import subprocess


def _run_dump_json(args):
    """Run yt-dlp with the given extra args, returning parsed JSON objects (one per line)."""
    result = subprocess.run(
        ["yt-dlp", "--skip-download", "--dump-json", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    entries = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if result.returncode != 0 and not entries:
        print(f"--- yt-dlp warning (exit {result.returncode}): {result.stderr.strip()[:500]}")
    return entries


def list_video_ids(url):
    """Return the IDs of every video in a playlist or channel tab URL, in listed order."""
    entries = _run_dump_json(["--flat-playlist", url])
    return [entry["id"] for entry in entries if entry.get("id")]


def scan_channel(url, check_count):
    """Return the channel's latest `check_count` uploads, newest first.

    No exact upload date is available in flat-playlist mode; only order,
    video id, title, and channel name.
    """
    if not url:
        return []
    entries = _run_dump_json([
        "--flat-playlist",
        "--playlist-end", str(check_count),
        url,
    ])
    videos = []
    for entry in entries:
        video_id = entry.get("id")
        if not video_id:
            continue
        videos.append({
            "video_id": video_id,
            "title": entry.get("title", "Unknown Title"),
            "channel": entry.get("playlist_channel") or entry.get("channel"),
            "availability": entry.get("availability"),
            "live_status": entry.get("live_status"),
        })
    return videos
