"""Download the YouTube library shows of media.yaml (downloader: youtube_library).

Each show's `urls` are video, playlist or channel URLs. Videos already in the show's archive are
skipped; the rest are downloaded one by one, placed with their NFO and thumbnail in
<library>/<Channel>/Season <YYYY>, and either handed to the ConvertWorker (convert: true, the
video file waits in staging until encoded) or left in the library. Each placed video is recorded
in the show's archive as `youtube <id>`.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..archive import Archive, archive_path
from ..convert import routing
from ..plex import sync as plex_sync
from ..shows import Show
from ..youtube import scan as ytdlp_scan
from . import library_list
from . import ytdlp
from .videos import ShowResult


def download_library_show(show: Show, staging: Path, worker, max_height: int, state: dict, now=None,
                          expand=ytdlp_scan.list_video_ids, download=ytdlp.download_video) -> ShowResult:
    result = ShowResult()
    now = now or datetime.now()
    archive = Archive(archive_path(show))
    listed = library_list.ids_from_lines([item["url"] for item in show.urls], expand)
    video_ids = [video_id for video_id in listed if f"youtube {video_id}" not in archive]
    print(f"== {show.name}: {len(listed)} videos listed, {len(listed) - len(video_ids)} already archived, "
          f"{len(video_ids)} to download", flush=True)

    staging = Path(staging)
    download_dir = staging / "_youtube"
    root = str(show.library_path)
    for n, video_id in enumerate(video_ids, 1):
        print(f"[{n}/{len(video_ids)}] {video_id}", flush=True)
        got = download(video_id, str(download_dir), max_height)
        if got.status != "downloaded":
            print(f"    {got.status}: {got.reason}", flush=True)
            if got.status in ("failed", "blocked"):
                result.failed.append(f"{show.name}: {video_id} {got.status}: {got.reason}")
            continue
        try:
            placed = Path(plex_sync.place_video(got, state, root, now, str(staging) if show.convert else None))
            target = show.library_path / state["videos"][got.info["id"]]["video_path"]
        except Exception as e:
            print(f"    failed placing: {e}", flush=True)
            result.failed.append(f"{show.name}: {video_id} failed placing: {e}")
            continue
        # Archived as soon as it is placed (the NFO and thumbnail are already in the library), before the
        # encode, as library_list does. If the encode fails, the next run finds the file in staging and
        # retries it into the same folder (see cli._staging_action) instead of downloading it again.
        archive.add(f"youtube {video_id}")
        result.downloaded.append(placed.name)
        print(f"    -> {placed}", flush=True)
        if show.convert and worker is not None:  # no worker (--no-convert): the file stays in `staging`
            dest = target.with_name(routing.output_name(target.name))
            worker.submit(placed, routing.Action("encode", placed, dest, archive_path(show), show,
                                                 "youtube library"))
    return result


def simulate_library_show(show: Show, expand=ytdlp_scan.list_video_ids) -> ShowResult:
    """Expand the show's URLs and report how many listed videos are not archived; downloads nothing."""
    archive = Archive(archive_path(show))
    listed = library_list.ids_from_lines([item["url"] for item in show.urls], expand)
    new = [video_id for video_id in listed if f"youtube {video_id}" not in archive]
    print(f"{show.name}: {len(new)} new of {len(listed)} listed", flush=True)
    return ShowResult(downloaded=list(new))


def finish_library(state: dict, roots: set[Path]) -> None:
    """Fetch channel art (poster, banner) for every channel placed under each library root."""
    for root in sorted(roots):
        plex_sync.ensure_channel_assets(state, str(root), plex_sync.Summary())
