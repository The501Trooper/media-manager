import os
import shutil
import subprocess
import time
from datetime import date
from pathlib import Path

import pytest
from mutagen.id3 import ID3, TALB, TDRC, TIT2, TPE1, TRCK, TXXX
from mutagen.mp3 import MP3

from media_manager.podcasts import youtube_replace as yr
from media_manager.shows import Show

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
TODAY = date(2026, 11, 30)
VID = "abcdefghijk"


# --- pure scoring ------------------------------------------------------------

def test_norm_title_fullwidth_and_stars():
    assert yr.norm_title("Why？ Really＊") == yr.norm_title("Why? Really")
    assert yr.norm_title("A**hole Pt 1") == yr.norm_title("Ahole Pt 1")


def test_norm_title_number_words_and_bonus_tags():
    assert yr.norm_title("Two Dogs") == "2 dogs"
    assert yr.norm_title("Trailer: Big Show [Bonus Episode]") == "big show"
    assert yr.norm_title("Don\u2019t Stop") == "don t stop"


def test_norm_text_strips_html_and_limits():
    assert yr.norm_text("<p>Hello &amp; <b>World</b></p>") == "hello world"
    assert len(yr.norm_text("a" * 1000)) == 400


def ep(title, day="2026-11-25", desc=""):
    return {"file": f"2026/{day} {title}.mp3", "title": title, "date": day,
            "ntitle": yr.norm_title(title), "ndesc": yr.norm_text(desc)}


def vid(title, aired="2026-11-25", vid_id="v" * 11, desc=""):
    return {"id": vid_id, "title": title, "aired": aired,
            "ntitle": yr.norm_title(title), "ndesc": yr.norm_text(desc)}


def test_score_title_only_and_date_bonus():
    c, t, d, gap = yr.score(ep("Alpha Beta", "2026-11-25"), vid("Alpha Gamma", "2026-11-26"))
    assert d == 0 and gap == 1
    assert c == pytest.approx(min(1.0, t + 0.05))
    c2, _, _, gap2 = yr.score(ep("Alpha Beta", "2026-11-25"), vid("Alpha Gamma", "2026-11-30"))
    assert gap2 == 5
    assert c2 == pytest.approx(t)


def test_score_weights_description():
    e = ep("Alpha Beta", "2026-01-01", "the quick brown fox jumps")
    v = vid("Alpha Gamma", "2026-06-01", desc="the quick brown fox jumps")
    c, t, d, _ = yr.score(e, v)
    assert d == 1.0
    assert c == pytest.approx(max(t, 0.55 * t + 0.45 * d))


def test_match_is_greedy_one_to_one():
    eps = [ep("Same Title Plus", "2026-11-20"), ep("Same Title", "2026-11-25")]
    vids = [vid("Same Title", "2026-11-25", "a" * 11)]
    results, used = yr.match(eps, vids)
    assert used == {"a" * 11}
    matched = [f for f, r in results.items() if r[5] == "matched"]
    assert matched == [eps[1]["file"]]
    assert eps[0]["file"] not in results


def test_match_below_threshold_is_review_or_absent():
    results, _ = yr.match([ep("Totally Different Words")], [vid("Alpha")])
    assert not results or all(r[5] != "matched" for r in results.values())


# --- media helpers -----------------------------------------------------------

def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def make_episode(show_dir, title="Great Episode", seconds=3, day="2026-11-25", track=1):
    year_dir = show_dir / day[:4]
    year_dir.mkdir(parents=True, exist_ok=True)
    path = year_dir / f"{track:02d} - {title}.mp3"
    ffmpeg("-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:a", "libmp3lame", str(path))
    tags = ID3()
    tags.add(TIT2(encoding=3, text=title))
    tags.add(TPE1(encoding=3, text="The Show"))
    tags.add(TALB(encoding=3, text=day[:4]))
    tags.add(TRCK(encoding=3, text=str(track)))
    tags.add(TDRC(encoding=3, text=day))
    tags.save(path, v2_version=3)
    return path


def make_video(youtube_dir, title="Great Episode", seconds=3, aired="2026-11-25",
               vid_id=VID, age=3600, video=True):
    season = youtube_dir / f"Season {aired[:4]}"
    season.mkdir(parents=True, exist_ok=True)
    mp4 = season / f"Show - {aired} - {title} [{vid_id}].mp4"
    inputs = ["-f", "lavfi", "-i", f"sine=frequency=880:duration={seconds}"]
    if video:
        inputs += ["-f", "lavfi", "-i", f"color=c=blue:s=64x64:d={seconds}:r=5"]
        ffmpeg(*inputs, "-c:a", "aac", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-shortest", str(mp4))
    else:
        ffmpeg(*inputs, "-c:a", "aac", str(mp4))
    mp4.with_suffix(".nfo").write_text(
        f"<episodedetails><title>{title}</title><plot>about it</plot>"
        f"<aired>{aired}</aired><runtime>40</runtime></episodedetails>", encoding="utf-8")
    old = time.time() - age
    os.utime(mp4, (old, old))
    return mp4


def setup(tmp_path, **cfg_extra):
    show_dir = tmp_path / "lib" / "The Show"
    yt = tmp_path / "yt"
    cfg = {"enabled": True, "youtube_dir": str(yt), "backup_dir": str(tmp_path / "backup"),
           "work_dir": str(tmp_path / "work"), **cfg_extra}
    show = Show(
        media_type="audio", library="Podcasts", library_path=tmp_path / "lib", name="The Show",
        folder=None, source="", downloader="podcast", urls=({"url": "x", "filename": None},),
        season=1, match=(), enabled=True, convert=False, encoders=("x265",), subs=False,
        settings={"youtube_replace": cfg},
    )
    return show, show_dir, yt, cfg


def run_pass(show, show_dir, cfg, **kw):
    return yr.replace_pass(show, show_dir, cfg, today=TODAY, **kw)


# --- replace_pass ------------------------------------------------------------

def test_disabled_or_missing_cfg_does_nothing(tmp_path):
    show, show_dir, _, cfg = setup(tmp_path)
    assert run_pass(show, show_dir, {**cfg, "enabled": False}) == yr.ReplaceResult([], [])
    assert run_pass(show, show_dir, None) == yr.ReplaceResult([], [])


def test_missing_youtube_dir_is_not_a_failure(tmp_path, capsys):
    show, show_dir, yt, cfg = setup(tmp_path)
    result = run_pass(show, show_dir, cfg)
    assert result == yr.ReplaceResult([], [])
    assert "not found" in capsys.readouterr().out


@needs_ffmpeg
def test_matched_episode_is_replaced(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir)
    original_size = mp3.stat().st_size
    make_video(yt)
    result = run_pass(show, show_dir, cfg)
    assert result.failed == []
    assert result.replaced == ["The Show: Great Episode"]
    tags = ID3(mp3)
    assert str(tags["TIT2"]) == "Great Episode"
    assert str(tags["TPE1"]) == "The Show"
    assert str(tags["TRCK"]) == "1"
    assert yr.get_source_tag(mp3) == f"youtube:{VID}"
    backup = tmp_path / "backup" / "2026" / mp3.name
    assert backup.exists() and backup.stat().st_size == original_size
    assert ID3(backup).getall("TXXX:SOURCE") == []
    assert MP3(mp3).info.length == pytest.approx(3, abs=0.5)
    assert not list((tmp_path / "work").glob("*.mp3"))
    assert not list(mp3.parent.glob("*.new"))


@needs_ffmpeg
def test_audio_only_source_works(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    make_episode(show_dir)
    make_video(yt, video=False)
    assert run_pass(show, show_dir, cfg).replaced == ["The Show: Great Episode"]


@needs_ffmpeg
def test_already_replaced_is_skipped_and_id_not_reused(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    done = make_episode(show_dir, "Great Episode", track=1)
    tags = ID3(done)
    tags.add(TXXX(encoding=3, desc="SOURCE", text=f"youtube:{VID}"))
    tags.save(done, v2_version=3)
    waiting = make_episode(show_dir, "Great Episode", track=2)
    make_video(yt)
    result = run_pass(show, show_dir, cfg)
    assert result == yr.ReplaceResult([], [])
    assert yr.get_source_tag(waiting) is None


@needs_ffmpeg
def test_recently_modified_video_is_ignored(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir)
    make_video(yt, age=60)
    assert run_pass(show, show_dir, cfg) == yr.ReplaceResult([], [])
    assert yr.get_source_tag(mp3) is None


@needs_ffmpeg
def test_gap_over_max_days_waits(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir, day="2026-11-25")
    make_video(yt, aired="2026-11-05")
    assert run_pass(show, show_dir, cfg) == yr.ReplaceResult([], [])
    assert yr.get_source_tag(mp3) is None


@needs_ffmpeg
def test_length_mismatch_keeps_original_and_removes_work_file(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir, seconds=10)
    before = mp3.read_bytes()
    make_video(yt, seconds=3)  # 3 s < 10 s * 0.6
    result = run_pass(show, show_dir, cfg)
    assert result == yr.ReplaceResult([], [])
    assert mp3.read_bytes() == before
    assert not list((tmp_path / "work").glob("*"))
    assert not (tmp_path / "backup").exists() or not list((tmp_path / "backup").rglob("*.mp3"))


@needs_ffmpeg
def test_episode_older_than_lookback_is_skipped(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir, day="2026-08-01")
    make_video(yt, aired="2026-08-01")
    assert run_pass(show, show_dir, cfg) == yr.ReplaceResult([], [])
    assert yr.get_source_tag(mp3) is None


@needs_ffmpeg
def test_conversion_error_is_reported_as_failure(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir)
    make_video(yt)

    def boom(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd)

    result = run_pass(show, show_dir, cfg, run=boom)
    assert result.replaced == []
    assert len(result.failed) == 1
    assert result.failed[0].startswith("The Show: YouTube replacement failed for Great Episode: ")
    assert yr.get_source_tag(mp3) is None


@needs_ffmpeg
def test_ffmpeg_arguments_unchanged(tmp_path):
    show, show_dir, yt, cfg = setup(tmp_path)
    make_episode(show_dir)
    make_video(yt)
    seen = []

    def spy(cmd, **kw):
        seen.append((cmd, kw))
        return subprocess.run(cmd, **kw)

    run_pass(show, show_dir, cfg, run=spy)
    cmd, kw = seen[0]
    assert kw.get("check") is True
    assert cmd[0] == "ffmpeg"
    assert ["-vn", "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "libmp3lame",
            "-b:a", "192k", "-id3v2_version", "3"] == cmd[cmd.index("-vn"):cmd.index("-id3v2_version") + 2]


def assert_failed_cleanly(result, tmp_path, mp3, before):
    assert result.replaced == []
    assert len(result.failed) == 1 and "drive unreachable" in result.failed[0]
    assert mp3.read_bytes() == before
    assert not list((tmp_path / "work").glob("*"))
    assert not list(mp3.parent.glob("*.new"))


@needs_ffmpeg
def test_copy2_failure_leaves_no_work_or_new_file(tmp_path, monkeypatch):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir)
    before = mp3.read_bytes()
    make_video(yt)

    def boom(*a, **k):
        raise OSError("drive unreachable")

    monkeypatch.setattr(yr.shutil, "copy2", boom)
    assert_failed_cleanly(run_pass(show, show_dir, cfg), tmp_path, mp3, before)


@needs_ffmpeg
def test_final_swap_failure_leaves_no_work_or_new_file(tmp_path, monkeypatch):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir)
    before = mp3.read_bytes()
    make_video(yt)
    real_replace = os.replace  # captured before patching
    reached = []

    def fake_replace(src, dst, *a, **k):
        if Path(dst) == mp3:  # only the final swap onto the episode; extract_mp3 uses it too
            reached.append(src)
            raise OSError("drive unreachable")
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(yr.os, "replace", fake_replace)
    result = run_pass(show, show_dir, cfg)
    assert len(reached) == 1 and str(reached[0]).endswith(".new")  # got as far as the swap
    assert_failed_cleanly(result, tmp_path, mp3, before)


@needs_ffmpeg
def test_backup_size_mismatch_is_reported_and_cleaned(tmp_path, capsys):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir)
    before = mp3.read_bytes()
    backup = tmp_path / "backup" / "2026" / mp3.name
    backup.parent.mkdir(parents=True)
    backup.write_bytes(b"different")
    make_video(yt)
    result = run_pass(show, show_dir, cfg)
    assert result.replaced == []
    assert len(result.failed) == 1 and "backup exists with a different size" in result.failed[0]
    assert "backup exists with a different size" in capsys.readouterr().out
    assert mp3.read_bytes() == before
    assert not list((tmp_path / "work").glob("*"))


@needs_ffmpeg
def test_interrupted_backup_copy_leaves_no_partial_backup(tmp_path, monkeypatch):
    show, show_dir, yt, cfg = setup(tmp_path)
    mp3 = make_episode(show_dir)
    before = mp3.read_bytes()
    make_video(yt)
    backup = tmp_path / "backup" / "2026" / mp3.name
    real_copy2 = yr.shutil.copy2

    def half_copy(src, dst, *a, **k):
        Path(dst).write_bytes(Path(src).read_bytes()[:10])
        raise KeyboardInterrupt

    monkeypatch.setattr(yr.shutil, "copy2", half_copy)
    with pytest.raises(KeyboardInterrupt):
        run_pass(show, show_dir, cfg)
    assert not backup.exists() and not list(backup.parent.glob("*"))
    assert mp3.read_bytes() == before

    monkeypatch.setattr(yr.shutil, "copy2", real_copy2)  # the next run is not blocked
    result = run_pass(show, show_dir, cfg)
    assert len(result.replaced) == 1 and result.failed == []
    assert backup.exists() and backup.stat().st_size == len(before)


def touch_video(youtube_dir, name, season="Season 2026"):
    folder = youtube_dir / season
    folder.mkdir(parents=True, exist_ok=True)
    mp4 = folder / name
    mp4.write_bytes(b"x")
    old = time.time() - 3600
    os.utime(mp4, (old, old))
    return mp4


def test_unreadable_nfo_skips_only_that_video(tmp_path, monkeypatch):
    good = touch_video(tmp_path, "Show - 2026-11-25 - Good [aaaaaaaaaaa].mp4")
    bad = touch_video(tmp_path, "Show - 2026-11-25 - Bad [bbbbbbbbbbb].mp4")
    for mp4 in (good, bad):
        mp4.with_suffix(".nfo").write_text("<episodedetails><title>t</title></episodedetails>")
    real = yr.ET.parse

    def parse(path, *a, **k):
        if "Bad" in str(path):
            raise PermissionError("locked")
        return real(path, *a, **k)

    monkeypatch.setattr(yr.ET, "parse", parse)
    vids, _ = yr.load_youtube_videos(tmp_path, 35, settle_seconds=600)
    assert [v["id"] for v in vids] == ["a" * 11]


def test_vanished_mp4_skips_only_that_video(tmp_path, monkeypatch):
    touch_video(tmp_path, "Show - 2026-11-25 - Good [aaaaaaaaaaa].mp4")
    touch_video(tmp_path, "Show - 2026-11-25 - Gone [bbbbbbbbbbb].mp4")
    real = os.path.getmtime

    def getmtime(p):
        if "Gone" in str(p):
            raise FileNotFoundError(p)
        return real(p)

    monkeypatch.setattr(yr.os.path, "getmtime", getmtime)
    vids, _ = yr.load_youtube_videos(tmp_path, 35, settle_seconds=600)
    assert [v["id"] for v in vids] == ["a" * 11]


@needs_ffmpeg
def test_pass_completes_when_one_video_vanishes(tmp_path, monkeypatch):
    show, show_dir, yt, cfg = setup(tmp_path)
    make_episode(show_dir)
    make_video(yt)
    touch_video(yt, "Show - 2026-11-25 - Gone [bbbbbbbbbbb].mp4")
    real = os.path.getmtime

    def getmtime(p):
        if "Gone" in str(p):
            raise FileNotFoundError(p)
        return real(p)

    monkeypatch.setattr(yr.os.path, "getmtime", getmtime)
    assert run_pass(show, show_dir, cfg).replaced == ["The Show: Great Episode"]


def test_converting_temp_video_is_never_loaded(tmp_path):
    touch_video(tmp_path, ".converting-Show - 2026-11-25 - Temp [abcdefghijk].mp4")
    touch_video(tmp_path, "Show - 2026-11-25 - Real [aaaaaaaaaaa].mp4")
    vids, _ = yr.load_youtube_videos(tmp_path, 35, settle_seconds=600)
    assert [v["id"] for v in vids] == ["a" * 11]


def test_default_dirs_use_work_root():
    assert yr.WORK_ROOT.as_posix() == "M:/Extra/podcast-downloader"
