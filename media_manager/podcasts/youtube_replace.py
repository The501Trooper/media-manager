"""Ad-free replacement: swap recent RSS episodes for the audio of the matching local YouTube video.

Ported from podcast-downloader's youtube_match.py / youtube_audio.py (V8 rules and constants).
Videos live in `<youtube_dir>/<Season YYYY>/... [id].mp4` with a `.nfo` sidecar.
"""

from __future__ import annotations

import glob
import html
import os
import re
import shutil
import subprocess
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from mutagen.id3 import ID3, TXXX
from mutagen.mp3 import MP3

WORK_ROOT = Path("M:/Extra/podcast-downloader")
FFMPEG = "ffmpeg"
BITRATE = "192k"
SOURCE_TAG = "SOURCE"
# Frames tied to the old audio stream rather than the episode.
SKIP_FRAMES = ("TLEN", "TSSE", "TENC", "MCDI", "ETCO", "SYLT", "SEEK", "RVA2", "PCNT")

MIN_VIDEO_MINUTES = 35
MATCH_THRESHOLD = 0.80  # combined score >= this -> "matched"
REVIEW_THRESHOLD = 0.50  # combined score >= this -> "review"
SETTLE_SECONDS = 600
NUMBER_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
                "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10"}
YT_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{11})\]\.mp4$")


@dataclass
class ReplaceResult:
    replaced: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


# --- normalization -----------------------------------------------------------

def norm_title(s):
    s = unicodedata.normalize("NFKC", s or "")  # fullwidth ？＊＂ -> ?*"
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.lower()
    s = re.sub(r"\[bonus episode\]|\(bonus episode\)|bonus episode", " ", s)
    s = re.sub(r"^trailer\s*:?", " ", s)
    s = s.replace("*", "")  # A**hole vs Ahole
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return " ".join(NUMBER_WORDS.get(w, w) for w in s.split())


def norm_text(s, limit=400):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = unicodedata.normalize("NFKC", s).lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return " ".join(s.split())[:limit]


def sim(a, b):
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b, autojunk=False).ratio()


# --- loading -----------------------------------------------------------------

def read_podcast_episode(path, podcast_dir, tags=None):
    tags = tags or ID3(path)
    title = str(tags.get("TIT2", "")) or os.path.splitext(os.path.basename(path))[0]
    desc = ""
    for key in tags.keys():
        if key.startswith("USLT") or (key.startswith("COMM") and "ID3v1" not in key):
            desc = str(tags[key])
            break
    return {
        "path": path,
        "file": os.path.relpath(path, podcast_dir),
        "title": title,
        "date": str(tags.get("TDRC", ""))[:10],
        "track": str(tags.get("TRCK", "")),
        "minutes": round(MP3(path).info.length / 60, 1),
        "ntitle": norm_title(title),
        "ndesc": norm_text(desc),
    }


def load_youtube_videos(youtube_dir, min_minutes=MIN_VIDEO_MINUTES, min_year=None, settle_seconds=0):
    """min_year: only scan sub-folders whose name has a year >= min_year.
    settle_seconds: ignore videos modified more recently (still being written)."""
    vids, skipped = [], 0
    for mp4 in sorted(glob.glob(os.path.join(str(youtube_dir), "*", "*.mp4"))):
        if min_year:
            ym = re.search(r"(19|20)\d{2}", os.path.basename(os.path.dirname(mp4)))
            if ym and int(ym.group(0)) < min_year:
                continue
        m = YT_ID_RE.search(mp4)
        vid_id = m.group(1) if m else ""
        nfo = os.path.splitext(mp4)[0] + ".nfo"
        title, plot, aired, runtime = "", "", "", None
        try:
            if settle_seconds and time.time() - os.path.getmtime(mp4) < settle_seconds:
                continue
            if os.path.exists(nfo):
                try:
                    root = ET.parse(nfo).getroot()
                    title = root.findtext("title") or ""
                    plot = root.findtext("plot") or ""
                    aired = root.findtext("aired") or ""
                    rt = root.findtext("runtime")
                    runtime = int(rt) if rt and rt.strip().isdigit() else None
                except ET.ParseError:
                    pass
        except OSError as e:
            print(f"  Skipping unreadable video '{os.path.basename(mp4)}': {e}")
            continue
        if not title:  # fall back to filename: "... - YYYY-MM-DD - Title [id].mp4"
            fm = re.match(r".* - (\d{4}-\d{2}-\d{2}) - (.*) \[[^\]]+\]\.mp4$", os.path.basename(mp4))
            if fm:
                aired, title = aired or fm.group(1), fm.group(2)
        if runtime is not None and runtime < min_minutes:
            skipped += 1
            continue
        vids.append({
            "path": mp4, "id": vid_id, "title": title, "aired": aired,
            "minutes": runtime, "ntitle": norm_title(title), "ndesc": norm_text(plot),
        })
    return vids, skipped


# --- scoring -----------------------------------------------------------------

def days_apart(a, b):
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)
    except ValueError:
        return None


def score(ep, vid):
    t = 1.0 if ep["ntitle"] == vid["ntitle"] else sim(ep["ntitle"], vid["ntitle"])
    d = sim(ep["ndesc"], vid["ndesc"])
    combined = max(t, 0.55 * t + 0.45 * d) if d else t
    gap = days_apart(ep["date"], vid["aired"])
    if gap is not None and gap <= 3:
        combined = min(1.0, combined + 0.05)
    return combined, t, d, gap


def match(eps, vids, manual=None):
    manual = manual or {}
    by_id = {v["id"]: v for v in vids}
    results, used_vids = {}, set()

    for ep in eps:
        if ep["file"] in manual:
            vid_id = manual[ep["file"]]
            v = by_id.get(vid_id)
            if vid_id.lower() == "none":
                results[ep["file"]] = (None, 0, 0, 0, None, "manual_none")
            elif v:
                results[ep["file"]] = (v,) + score(ep, v) + ("manual",)
                used_vids.add(vid_id)
            else:
                results[ep["file"]] = (None, 0, 0, 0, None, f"manual_download:{vid_id}")

    # all candidate pairs, best first; greedy one-to-one assignment
    pairs = []
    for ep in eps:
        if ep["file"] in results:
            continue
        for v in vids:
            if v["id"] in used_vids:
                continue
            c, t, d, gap = score(ep, v)
            if c >= REVIEW_THRESHOLD:
                pairs.append((c, t, d, gap, ep["file"], v["id"]))
    pairs.sort(key=lambda p: p[0], reverse=True)
    for c, t, d, gap, f, vid_id in pairs:
        if f in results or vid_id in used_vids:
            continue
        status = "matched" if c >= MATCH_THRESHOLD else "review"
        results[f] = (by_id[vid_id], c, t, d, gap, status)
        used_vids.add(vid_id)
    return results, used_vids


# --- audio -------------------------------------------------------------------

def extract_mp3(source_media, out_mp3, run=subprocess.run):
    """Re-encodes the audio track of source_media to MP3 with no metadata."""
    out_mp3 = str(out_mp3)
    tmp = out_mp3 + ".part.mp3"
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(source_media), "-vn", "-map", "0:a:0", "-map_metadata", "-1",
           "-c:a", "libmp3lame", "-b:a", BITRATE, "-id3v2_version", "3", tmp]
    try:
        run(cmd, check=True)
        os.replace(tmp, out_mp3)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def copy_podcast_tags(podcast_mp3, out_mp3, youtube_id=None):
    src = ID3(podcast_mp3)
    dst = ID3()
    for key, frame in src.items():
        if key.startswith(SKIP_FRAMES) or key == f"TXXX:{SOURCE_TAG}":
            continue
        dst.add(frame)
    if youtube_id:
        dst.add(TXXX(encoding=3, desc=SOURCE_TAG, text=f"youtube:{youtube_id}"))
    dst.save(out_mp3, v2_version=3, v1=0)


def get_source_tag(mp3_path):
    """Returns 'youtube:<id>' if the file was converted, else None."""
    try:
        frames = ID3(mp3_path).getall(f"TXXX:{SOURCE_TAG}")
        return str(frames[0].text[0]) if frames else None
    except Exception:
        return None


def convert_with_metadata(source_media, podcast_mp3, out_mp3, youtube_id=None, run=subprocess.run):
    extract_mp3(source_media, out_mp3, run)
    copy_podcast_tags(podcast_mp3, out_mp3, youtube_id)
    return MP3(out_mp3).info.length / 60  # minutes, for sanity checks


def replace_in_place(podcast_mp3, source_media, youtube_id, backup_path, work_dir, run=subprocess.run):
    """Converts source_media using podcast_mp3's tags, backs up podcast_mp3 to backup_path,
    then swaps the new file in under the same name.
    Returns (result, old_min, new_min). The original is untouched unless result == "replaced"."""
    old_min = MP3(podcast_mp3).info.length / 60
    os.makedirs(work_dir, exist_ok=True)
    work = os.path.join(work_dir, f"{youtube_id}.mp3")
    tmp = str(podcast_mp3) + ".new"  # not *.mp3, so duplicate cleanup ignores it
    try:
        new_min = convert_with_metadata(source_media, podcast_mp3, work, youtube_id, run)

        # YouTube = podcast minus ads: allow a few minutes longer, up to ~40% shorter.
        if new_min > old_min + 3 or new_min < old_min * 0.6:
            return "length_mismatch", old_min, new_min

        os.makedirs(os.path.dirname(backup_path), exist_ok=True)
        if not os.path.exists(backup_path):
            backup_part = str(backup_path) + ".part"  # a kill mid-copy must not leave a short backup
            try:
                shutil.copy2(podcast_mp3, backup_part)
                os.replace(backup_part, backup_path)
            finally:
                if os.path.exists(backup_part):
                    os.remove(backup_part)
        if os.path.getsize(backup_path) != os.path.getsize(podcast_mp3):
            print(f"    backup exists with a different size: {backup_path}")
            return "backup_failed", old_min, new_min

        shutil.move(work, tmp)
        os.replace(tmp, podcast_mp3)
        return "replaced", old_min, new_min
    finally:
        for leftover in (work, tmp):
            if os.path.exists(leftover):
                try:
                    os.remove(leftover)
                except OSError:
                    pass


# --- pass over one show ------------------------------------------------------

def replace_pass(show, show_dir: Path, cfg: dict | None, today: date | None = None,
                 run=subprocess.run) -> ReplaceResult:
    """Replaces recent RSS-downloaded episodes with ad-free audio from matching local YouTube
    videos. Episodes without a matching video yet are left alone and re-checked on later runs,
    until they are older than lookback_days."""
    result = ReplaceResult()
    if not cfg or not cfg.get("enabled"):
        return result
    print(f"\n--- YouTube ad-free replacement: {show.name} ---")
    youtube_dir = cfg.get("youtube_dir")
    if not youtube_dir or not os.path.isdir(youtube_dir):
        print(f"  YouTube folder not found: {youtube_dir}. Skipping.")
        return result
    lookback_days = cfg.get("lookback_days", 60)
    max_days_apart = cfg.get("max_days_apart", 14)
    min_minutes = cfg.get("min_minutes", MIN_VIDEO_MINUTES)
    folder = Path(show_dir).name
    backup_root = cfg.get("backup_dir") or str(WORK_ROOT / f"{folder} Backup")
    work_dir = cfg.get("work_dir") or str(WORK_ROOT / f"{folder} Work")
    cutoff = ((today or date.today()) - timedelta(days=lookback_days)).isoformat()

    # Recent podcast episodes still on the RSS (ad) version
    episodes, used_ids = [], set()
    for path in sorted(glob.glob(os.path.join(str(show_dir), "*", "*.mp3"))):
        year_dir = os.path.basename(os.path.dirname(path))
        if year_dir.isdigit() and int(year_dir) < int(cutoff[:4]):
            continue
        try:
            tags = ID3(path)
            source = get_source_tag(path)
            if source:
                used_ids.add(source.split(":", 1)[-1])
                continue
            if str(tags.get("TDRC", ""))[:10] < cutoff:
                continue
            episodes.append(read_podcast_episode(path, str(show_dir), tags))
        except Exception as e:
            print(f"  Could not read '{path}': {e}")

    if not episodes:
        print("  No recent episodes waiting for a YouTube version.")
        return result

    videos, _ = load_youtube_videos(youtube_dir, min_minutes, min_year=int(cutoff[:4]),
                                    settle_seconds=SETTLE_SECONDS)
    videos = [v for v in videos if v["id"] not in used_ids]
    results, _ = match(episodes, videos)

    for ep in episodes:
        video, sc, _, _, gap, status = results.get(ep["file"], (None, 0, 0, 0, None, "missing"))
        if status != "matched" or gap is None or gap > max_days_apart:
            print(f"  Waiting for YouTube version: '{ep['title']}'")
            continue
        print(f"  Match (score {sc:.2f}): '{ep['title']}' <- '{video['title']}' [{video['id']}]")
        try:
            outcome, old_min, new_min = replace_in_place(
                ep["path"], video["path"], video["id"],
                os.path.join(backup_root, ep["file"]), work_dir, run)
            print(f"    {outcome}: {old_min:.1f} -> {new_min:.1f} min")
            if outcome == "replaced":
                result.replaced.append(f"{show.name}: {ep['title']}")
            elif outcome == "backup_failed":  # the user has to look at it: alert, keep going
                result.failed.append(f"{show.name}: YouTube replacement skipped for {ep['title']}: "
                                     "backup exists with a different size")
        except Exception as e:
            print(f"    Failed to convert: {e}")
            result.failed.append(f"{show.name}: YouTube replacement failed for {ep['title']}: {e}")

    print(f"  Replaced {len(result.replaced)} episode(s) with YouTube audio.")
    return result
