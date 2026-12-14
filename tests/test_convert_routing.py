import dataclasses
import shutil
import tempfile
from datetime import date
from pathlib import Path

import pytest

from media_manager import paths, shows
from media_manager.archive import OTHER_ARCHIVE, Archive, archive_path
from media_manager.convert import routing as r

TODAY = date(2026, 11, 30)


def make_show(name, library_path, library="TV Shows", season="from_name", match=(), folder=None,
              subs=False, convert=True):
    return shows.Show(media_type="video", library=library, library_path=Path(library_path), name=name,
                      folder=folder, source="s", downloader="none", urls=(), season=season,
                      match=tuple(match) or (name,), enabled=True, convert=convert, encoders=("x265",),
                      subs=subs, settings={})


def touch(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


@pytest.fixture(autouse=True)
def clean_archives():
    assert Path(tempfile.gettempdir()).resolve() in paths.ARCHIVES.resolve().parents
    shutil.rmtree(paths.ARCHIVES, ignore_errors=True)
    yield
    shutil.rmtree(paths.ARCHIVES, ignore_errors=True)


@pytest.fixture
def env(tmp_path):
    todo, fp = tmp_path / "To-Do", tmp_path / "Floatplane" / "To-Do"
    todo.mkdir()
    fp.mkdir(parents=True)
    tv, yt = tmp_path / "TV Shows", tmp_path / "YouTube"
    tv.mkdir()
    yt.mkdir()
    convert = {"todo_dirs": [str(todo), str(fp)], "keep_source_dirs": [str(fp).replace("\\", "/")],
               "done_dir": str(tmp_path / "Done"), "review_dir": str(tmp_path / "Review")}
    return {"tmp": tmp_path, "todo": todo, "fp": fp, "tv": tv, "yt": yt, "convert": convert}


# --- match_show ---------------------------------------------------------------------------------

def test_longest_prefix_wins(tmp_path):
    d20 = make_show("Dimension 20 (2018)", tmp_path, match=["Dimension 20 (2018)", "Dimension 20"])
    live = make_show("Dimension 20 Live (2024)", tmp_path)
    tm = make_show("Taskmaster (2015)", tmp_path, match=["Taskmaster (2015)", "Taskmaster"])
    nz = make_show("Taskmaster (NZ) (2020)", tmp_path)
    all_shows = [d20, live, tm, nz]
    assert r.match_show("Dimension 20 Live (2024) - S03E01 - x.mp4", all_shows) is live
    assert r.match_show("Taskmaster (NZ) (2020) - S05E - x.mp4", all_shows) is nz
    assert r.match_show("Dimension 20 - S01E01 - y.mp4", all_shows) is d20


def test_longest_prefix_wins_when_one_extends_the_other(tmp_path):
    x = make_show("X", tmp_path, match=["A"])
    y = make_show("Y", tmp_path, match=["A - B"])
    assert r.match_show("A - B - S01E01.mkv", [x, y]) is y
    assert r.match_show("A - B - S01E01.mkv", [y, x]) is y
    assert r.match_show("A - S01E02.mkv", [x, y]) is x


def test_match_is_folded_case_insensitive_and_needs_separator(tmp_path):
    show = make_show("Show: Name (2020)", tmp_path)
    assert r.match_show("show： name (2020) - S01E01.mkv", [show]) is show
    assert r.match_show("Show: Name (2020) S01E01.mkv", [show]) is None
    assert r.match_show("Other - Show: Name (2020) - S01E01.mkv", [show]) is None


def test_video_files_route_only_to_video_shows(env):
    youtube = make_show("Distractible", env["yt"], library="YouTube", season="auto_year")
    podcast = dataclasses.replace(make_show("Distractible", env["tmp"] / "Podcasts", library="Podcasts",
                                            season="auto_year"), media_type="audio")
    src = touch(env["todo"] / "Distractible - 2026-11-29 - Episode.mp4")
    for order in ([podcast, youtube], [youtube, podcast]):
        action = r.plan_file(src, order, env["convert"], TODAY)
        assert action.show is youtube
        assert action.dest.parent == env["yt"] / "Distractible" / "Season 2026"


def test_video_and_subtitle_never_match_audio_only_show(env):
    wan = dataclasses.replace(make_show("WAN Show", env["tmp"] / "Podcasts", library="Podcasts",
                                        season="auto_year", subs=True), media_type="audio")
    video = touch(env["todo"] / "WAN Show - 2026-11-29 - Topic.mp4")
    sub = touch(env["todo"] / "WAN Show - 2026-11-29 - Topic.en.srt")
    done = Path(env["convert"]["done_dir"])
    v = r.plan_file(video, [wan], env["convert"], TODAY)
    s = r.plan_file(sub, [wan], env["convert"], TODAY)
    assert v.show is None and v.kind == "encode" and v.dest == done / video.name
    assert s.show is None and s.kind == "move" and s.dest == done / sub.name


# --- resolve_folder -----------------------------------------------------------------------------

def test_folder_lookup_needs_exact_name(env):
    (env["tv"] / "Game Changers (2024) {tvdb-455834}").mkdir()
    (env["tv"] / "Game Changer (2019) {tvdb-369988}").mkdir()
    show = make_show("Game Changer (2019)", env["tv"])
    assert r.resolve_folder(show) == "Game Changer (2019) {tvdb-369988}"
    changers = make_show("Game Changers (2024)", env["tv"])
    assert r.resolve_folder(changers) == "Game Changers (2024) {tvdb-455834}"


def test_folder_lookup_is_case_insensitive_and_must_start_the_name(env):
    (env["tv"] / "The Linus Tech Tips (2008) {tvdb-1}").mkdir()
    (env["tv"] / "game changer (2019) {TVDB-369988}").mkdir()
    assert r.resolve_folder(make_show("Game Changer (2019)", env["tv"])) == "game changer (2019) {TVDB-369988}"
    assert r.resolve_folder(make_show("Linus Tech Tips (2008)", env["tv"])) == "Linus Tech Tips (2008)"


def test_configured_folder_wins(env):
    (env["tv"] / "Show (2020) {tvdb-1}").mkdir()
    show = make_show("Show (2020)", env["tv"], folder="Custom")
    assert r.resolve_folder(show) == "Custom"


def test_folder_listing_cached_per_run(env):
    show = make_show("Game Changer (2019)", env["tv"])
    cache = {}
    assert r.resolve_folder(show, cache) == "Game Changer (2019)"
    (env["tv"] / "Game Changer (2019) {tvdb-369988}").mkdir()
    assert r.resolve_folder(show, cache) == "Game Changer (2019)"
    assert r.resolve_folder(show, {}) == "Game Changer (2019) {tvdb-369988}"


# --- season_for ---------------------------------------------------------------------------------

def test_season_number_padded(tmp_path):
    assert r.season_for(make_show("S", tmp_path, season=8), "S - x.mp4", TODAY) == "08"
    assert r.season_for(make_show("S", tmp_path, season=18), "S - x.mp4", TODAY) == "18"


def test_season_from_name_keeps_digits(tmp_path):
    show = make_show("S", tmp_path)
    assert r.season_for(show, "S - S08E03 - x.mp4", TODAY) == "08"
    assert r.season_for(show, "S - S22E - x.mp4", TODAY) == "22"
    assert r.season_for(show, "S - S2024E11220199 - 2024-12-20 - x.mp4", TODAY) == "2024"
    assert r.season_for(show, "S - Special.mp4", TODAY) is None


def test_season_auto_year(tmp_path):
    show = make_show("S", tmp_path, season="auto_year")
    assert r.season_for(show, "S - S2025E0101 - x.mp4", TODAY) == "2025"
    assert r.season_for(show, "S - S2024{11-10-09-38}E__ - x.mp4", TODAY) == "2024"
    assert r.season_for(show, "S - 2023-08-19 - x.mp4", TODAY) == "2023"
    assert r.season_for(show, "S - x.mp4", TODAY) == "2026"


# --- names --------------------------------------------------------------------------------------

def test_output_name():
    assert r.output_name("a.mp4") == "a.mp4"
    assert r.output_name("a.MKV") == "a.MKV"
    assert r.output_name("a.mov") == "a.mov"
    assert r.output_name("a.m4v") == "a.m4v"
    assert r.output_name("a.b.webm") == "a.b.mkv"
    assert r.output_name("a.avi") == "a.mkv"
    assert r.output_name("a.ts") == "a.mkv"


def test_captioned_removed(env):
    show = make_show("Linus Tech Tips", env["yt"], library="YouTube", season="auto_year")
    name = r.clean_name("Linus Tech Tips - S2026E__ - Captioned We Cut a PC in Half.mp4", show,
                        env["yt"] / "Linus Tech Tips" / "Season 2026")
    assert name == "Linus Tech Tips - S2026E01 - We Cut a PC in Half.mp4"
    assert "Captioned" not in name and "  " not in name


def test_converting_and_hidden_files_not_counted(env):
    season = env["tv"] / "S" / "Season 2026"
    touch(season / "S - S2026E01 - a.mp4")
    touch(season / ".converting-S - S2026E02 - b.mp4")
    touch(season / "S - S2026E01 - a.en.srt")
    touch(season / "S - S2026E01 - a.VTT")
    name = r.clean_name("S - S2026E__ - c.mp4", make_show("S", env["tv"], season="auto_year"), season)
    assert name == "S - S2026E02 - c.mp4"


# --- plan_file ----------------------------------------------------------------------------------

def test_floatplane_name(env):
    lib = env["tv"] / "Floatplane Exclusive (2017) {tvdb-361316}"
    season = lib / "Season 2026"
    for i in range(1, 5):
        touch(season / f"Floatplane Exclusive (2017) - S2026E{i:02d} - ep{i}.mp4")
        touch(season / f"Floatplane Exclusive (2017) - S2026E{i:02d} - ep{i}.nfo")  # Plex sidecars don't count
    touch(season / "Floatplane Exclusive (2017) - S2026E04 - ep4.jpg")
    touch(season / "Floatplane Exclusive (2017) - S2026E04 - ep4.en.srt")
    (env["tv"] / "Floatplane Exclusive (2016) {tvdb-1}").mkdir()
    show = make_show("Floatplane Exclusive (2017)", env["tv"], season="auto_year",
                     match=["Floatplane Exclusive (2017)", "FP Exclusives"], subs=True)
    src = touch(env["fp"] / "Floatplane Exclusive (2017) - S2026{11-10-09-38}E__ - Linus is Late for His Brace Removal.mp4")
    action = r.plan_file(src, [show], env["convert"], TODAY)
    assert action.kind == "encode"
    assert action.dest == season / "Floatplane Exclusive (2017) - S2026E05 - Linus is Late for His Brace Removal.mp4"
    assert action.archive == archive_path(show)
    assert action.show is show
    assert action.src == src


def test_floatplane_subtitle_reuses_video_episode(env):
    season = env["tv"] / "Floatplane Exclusive (2017) {tvdb-361316}" / "Season 2026"
    for i in range(1, 6):
        touch(season / f"Floatplane Exclusive (2017) - S2026E{i:02d} - ep{i}.mp4")
    touch(season / "Floatplane Exclusive (2017) - S2026E03 - Linus is Late.mp4")
    show = make_show("Floatplane Exclusive (2017)", env["tv"], season="auto_year", subs=True)
    src = touch(env["fp"] / "Floatplane Exclusive (2017) - S2026{11-10-09-38}E__ - Linus is Late.en.srt")
    action = r.plan_file(src, [show], env["convert"], TODAY)
    assert action.kind == "move"
    assert action.dest == season / "Floatplane Exclusive (2017) - S2026E03 - Linus is Late.en.srt"


def test_dated_name_gets_youtube_code(env):
    show = make_show("Bistro Huddy", env["yt"], library="YouTube", season="auto_year", subs=True)
    season = env["yt"] / "Bistro Huddy" / "Season 2026"
    first = r.plan_file(touch(env["todo"] / "Bistro Huddy - 2026-08-19 - Title.mp4"), [show], env["convert"], TODAY)
    assert first.kind == "encode"
    assert first.dest == season / "Bistro Huddy - S2026E081901 - 2026-08-19 - Title.mp4"
    touch(first.dest)  # the encode finished
    second = r.plan_file(touch(env["todo"] / "Bistro Huddy - 2026-08-19 - Other Title.mp4"), [show], env["convert"], TODAY)
    assert second.dest == season / "Bistro Huddy - S2026E081902 - 2026-08-19 - Other Title.mp4"
    sub = r.plan_file(touch(env["todo"] / "Bistro Huddy - 2026-08-19 - Title.en.srt"), [show], env["convert"], TODAY)
    assert sub.kind == "move"
    assert sub.dest == season / "Bistro Huddy - S2026E081901 - 2026-08-19 - Title.en.srt"


def test_dated_code_other_dates_ignored(env):
    show = make_show("Bistro Huddy", env["yt"], library="YouTube", season="auto_year")
    season = env["yt"] / "Bistro Huddy" / "Season 2026"
    touch(season / "Bistro Huddy - S2026E081801 - 2026-08-18 - Old.mp4")
    touch(season / "Bistro Huddy - S2026E081903 - 2026-08-19 - Third.mp4")
    action = r.plan_file(touch(env["todo"] / "Bistro Huddy - 2026-08-19 - New.mp4"), [show], env["convert"], TODAY)
    assert action.dest == season / "Bistro Huddy - S2026E081904 - 2026-08-19 - New.mp4"


def test_library_name_kept(env):
    show = make_show("Distractible Podcast", env["yt"], library="YouTube", season="auto_year")
    name = "Distractible Podcast - S2024E11220199 - 2024-12-20 - Curious Conspiracy Corner [L2eJ4SogpSQ].mp4"
    action = r.plan_file(touch(env["todo"] / name), [show], env["convert"], TODAY)
    assert action.kind == "encode"
    assert action.dest == env["yt"] / "Distractible Podcast" / "Season 2024" / name


def test_tv_episode_goes_to_tvdb_folder(env):
    (env["tv"] / "Game Changers (2024) {tvdb-455834}").mkdir()
    (env["tv"] / "Game Changer (2019) {tvdb-369988}").mkdir()
    show = make_show("Game Changer (2019)", env["tv"])
    name = "Game Changer (2019) - S08E03 - Sam Says.mp4"
    action = r.plan_file(touch(env["todo"] / name), [show], env["convert"], TODAY)
    assert action.kind == "encode"
    assert action.dest == env["tv"] / "Game Changer (2019) {tvdb-369988}" / "Season 08" / name


def test_incomplete_episode_goes_to_review(env):
    (env["tv"] / "Taskmaster (2015) {tvdb-298905}").mkdir()
    show = make_show("Taskmaster (2015)", env["tv"])
    name = "Taskmaster (2015) - S22E - Title.mp4"
    action = r.plan_file(touch(env["todo"] / name), [show], env["convert"], TODAY)
    assert action.kind == "encode"
    assert action.dest == env["tmp"] / "Review" / "Taskmaster (2015) {tvdb-298905}" / "Season 22" / name
    assert action.archive == archive_path(show)


def test_unknown_tv_folder_goes_to_review(env):
    (env["tv"] / "Other (2000) {tvdb-1}").mkdir()
    show = make_show("Taskmaster (NZ) (2020)", env["tv"])
    name = "Taskmaster (NZ) (2020) - S05E02 - x.mp4"
    action = r.plan_file(touch(env["todo"] / name), [show], env["convert"], TODAY)
    assert action.kind == "encode"
    assert action.dest == env["tmp"] / "Review" / "Taskmaster (NZ) (2020)" / "Season 05" / name


def test_from_name_without_season_goes_to_review_root(env):
    (env["tv"] / "Taskmaster (2015) {tvdb-298905}").mkdir()
    show = make_show("Taskmaster (2015)", env["tv"])
    name = "Taskmaster (2015) - Champion of Champions.mp4"
    action = r.plan_file(touch(env["todo"] / name), [show], env["convert"], TODAY)
    assert action.kind == "encode"
    assert action.dest == env["tmp"] / "Review" / name


def test_tv_library_unavailable_skips(env):
    show = make_show("Game Changer (2019)", env["tmp"] / "missing")
    action = r.plan_file(touch(env["todo"] / "Game Changer (2019) - S08E03 - x.mp4"), [show], env["convert"], TODAY)
    assert action.kind == "skip"
    assert action.dest is None


def test_numbered_season_unknown_folder_uses_name(env):
    show = make_show("The Angry Video Game Nerd (2004)", env["tv"], season=18)
    name = "The Angry Video Game Nerd (2004) - S18E__ - x.mp4"
    action = r.plan_file(touch(env["todo"] / name), [show], env["convert"], TODAY)
    assert action.dest == env["tv"] / "The Angry Video Game Nerd (2004)" / "Season 18" / "The Angry Video Game Nerd (2004) - S18E01 - x.mp4"


def test_archived_deletes_unless_keep_source(env):
    show = make_show("Bistro Huddy", env["yt"], library="YouTube", season="auto_year")
    name = "Bistro Huddy - 2026-08-19 - Title.mp4"
    Archive(archive_path(show)).add(name)
    action = r.plan_file(touch(env["todo"] / name), [show], env["convert"], TODAY)
    assert action.kind == "delete"
    assert action.dest is None


def test_archived_match_is_folded(env):
    show = make_show("Bistro Huddy", env["yt"], library="YouTube", season="auto_year")
    Archive(archive_path(show)).add("Bistro Huddy - 2026-08-19 - Why?.mp4")
    action = r.plan_file(touch(env["todo"] / "Bistro Huddy - 2026-08-19 - Why？.mp4"), [show], env["convert"], TODAY)
    assert action.kind == "delete"


def test_archived_in_keep_source_dir_skips(env):
    show = make_show("Floatplane Exclusive (2017)", env["tv"], season="auto_year",
                     folder="Floatplane Exclusive (2017) {tvdb-361316}")
    name = "Floatplane Exclusive (2017) - S2026{11-10-09-38}E__ - Linus is Late for His Brace Removal.mp4"
    Archive(archive_path(show)).add(name)
    action = r.plan_file(touch(env["fp"] / name), [show], env["convert"], TODAY)
    assert action.kind == "skip"
    assert action.reason == "archived, source kept"


def test_subtitle_moved_or_left(env):
    with_subs = make_show("Lowest Percent", env["yt"], library="YouTube", season="auto_year", subs=True)
    no_subs = make_show("Lowest Percent", env["yt"], library="YouTube", season="auto_year", subs=False)
    name = "Lowest Percent - S2026E102601 - 2026-10-26 - Run.en.srt"
    src = touch(env["todo"] / name)
    moved = r.plan_file(src, [with_subs], env["convert"], TODAY)
    assert moved.kind == "move"
    assert moved.dest == env["yt"] / "Lowest Percent" / "Season 2026" / name
    left = r.plan_file(src, [no_subs], env["convert"], TODAY)
    assert left.kind == "move"
    assert left.dest == env["tmp"] / "Done" / name
    assert left.archive is None


def test_unmatched_subtitle_moved_to_done(env):
    name = "Nobody - S01E01 - x.en.vtt"
    action = r.plan_file(touch(env["todo"] / name), [], env["convert"], TODAY)
    assert (action.kind, action.dest, action.archive, action.show) == ("move", env["tmp"] / "Done" / name, None, None)


def test_unmatched_video_goes_to_done_dir(env):
    name = "Random Video - S01E01 - x.mp4"
    action = r.plan_file(touch(env["todo"] / name), [], env["convert"], TODAY)
    assert action.kind == "encode"
    assert action.dest == env["tmp"] / "Done" / name
    assert action.archive == OTHER_ARCHIVE
    assert action.show is None


def test_unmatched_archived_deletes(env):
    name = "Random Video.mp4"
    Archive(OTHER_ARCHIVE).add(name)
    assert r.plan_file(touch(env["todo"] / name), [], env["convert"], TODAY).kind == "delete"


def test_convert_false_show_is_unmatched(env):
    show = make_show("Batch", env["yt"], library="Other", season="auto_year", convert=False)
    action = r.plan_file(touch(env["todo"] / "Batch - x.mp4"), [show], env["convert"], TODAY)
    assert action.dest == env["tmp"] / "Done" / "Batch - x.mp4"
    assert action.show is None


def test_webm_becomes_mkv(env):
    show = make_show("Bistro Huddy", env["yt"], library="YouTube", season="auto_year")
    action = r.plan_file(touch(env["todo"] / "Bistro Huddy - 2026-08-19 - Title.webm"), [show], env["convert"], TODAY)
    assert action.dest.name == "Bistro Huddy - S2026E081901 - 2026-08-19 - Title.mkv"
    other = r.plan_file(touch(env["todo"] / "Random.webm"), [], env["convert"], TODAY)
    assert other.dest == env["tmp"] / "Done" / "Random.mkv"


# --- youtube library leftovers ------------------------------------------------------------------

CINE = "Cinemassacre - S2006E040801 - 2006-04-08 - The Karate Kid (NES) - AVGN [9DfdRdOM_B0]"


def lib_show(env):
    return dataclasses.replace(make_show("Cine Lib", env["yt"], library="YouTube", season="auto_year"),
                               downloader="youtube_library", convert=False)


def test_library_leftover_with_nfo_encodes_into_channel_folder(env):
    lib = lib_show(env)
    season = env["yt"] / "Cinemassacre" / "Season 2006"
    touch(season / (CINE + ".nfo"))
    action = r.plan_file(touch(env["todo"] / (CINE + ".mp4")), [lib], env["convert"], TODAY)
    assert (action.kind, action.dest, action.archive, action.show) == (
        "encode", season / (CINE + ".mp4"), archive_path(lib), lib)


def test_library_leftover_webm_becomes_mkv(env):
    lib = lib_show(env)
    season = env["yt"] / "Cinemassacre" / "Season 2006"
    touch(season / (CINE + ".nfo"))
    action = r.plan_file(touch(env["todo"] / (CINE + ".webm")), [lib], env["convert"], TODAY)
    assert action.dest == season / (CINE + ".mkv")


def test_library_leftover_without_nfo_goes_to_done(env):
    action = r.plan_file(touch(env["todo"] / (CINE + ".mp4")), [lib_show(env)], env["convert"], TODAY)
    assert action.dest == env["tmp"] / "Done" / (CINE + ".mp4")
    assert action.archive == OTHER_ARCHIVE


def test_library_leftover_archived_in_library_archive_deletes(env):
    lib = lib_show(env)
    touch(env["yt"] / "Cinemassacre" / "Season 2006" / (CINE + ".nfo"))
    Archive(archive_path(lib)).add(CINE + ".mp4")
    action = r.plan_file(touch(env["todo"] / (CINE + ".mp4")), [lib], env["convert"], TODAY)
    assert (action.kind, action.archive) == ("delete", archive_path(lib))


def test_library_leftover_archived_in_other_archive_deletes(env):
    touch(env["yt"] / "Cinemassacre" / "Season 2006" / (CINE + ".nfo"))
    Archive(OTHER_ARCHIVE).add(CINE + ".mp4")
    action = r.plan_file(touch(env["todo"] / (CINE + ".mp4")), [lib_show(env)], env["convert"], TODAY)
    assert (action.kind, action.archive) == ("delete", OTHER_ARCHIVE)


def test_library_leftover_matching_a_real_show_is_unchanged(env):
    lib = lib_show(env)
    show = make_show("Linus Tech Tips", env["yt"], library="YouTube", season="auto_year")
    name = "Linus Tech Tips - S2024E010101 - 2024-01-01 - Title [9DfdRdOM_B0]"
    touch(env["yt"] / "Linus Tech Tips" / "Season 2024" / (name + ".nfo"))
    action = r.plan_file(touch(env["todo"] / (name + ".mp4")), [lib, show], env["convert"], TODAY)
    assert action.show is show
    assert action.reason == "Linus Tech Tips"


def test_library_leftover_subtitle_moves_beside_the_nfo(env):
    lib = lib_show(env)
    season = env["yt"] / "Cinemassacre" / "Season 2006"
    touch(season / (CINE + ".nfo"))
    sub = touch(env["todo"] / (CINE + ".en.srt"))
    action = r.plan_file(sub, [lib], env["convert"], TODAY)
    assert (action.kind, action.dest, action.show) == ("move", season / sub.name, lib)
    lonely = touch(env["todo"] / "Other - S2006E040801 - 2006-04-08 - T [9DfdRdOM_B0].en.srt")
    assert r.plan_file(lonely, [lib], env["convert"], TODAY).dest == env["tmp"] / "Done" / lonely.name


def test_matched_show_subtitle_without_subs_ignores_the_library(env):
    lib = lib_show(env)
    show = make_show("Cinemassacre", env["tv"], library="TV Shows", season="auto_year", subs=False)
    touch(env["yt"] / "Cinemassacre" / "Season 2006" / (CINE + ".nfo"))
    sub = touch(env["todo"] / (CINE + ".en.srt"))
    action = r.plan_file(sub, [lib, show], env["convert"], TODAY)
    assert (action.kind, action.dest, action.show) == ("move", env["tmp"] / "Done" / sub.name, None)


def test_library_leftover_skips_when_library_root_offline(env):
    lib = dataclasses.replace(lib_show(env), library_path=env["tmp"] / "offline" / "YouTube")
    cache = {}
    for name in (CINE + ".mp4", CINE + ".en.srt"):
        action = r.plan_file(touch(env["todo"] / name), [lib], env["convert"], TODAY, cache)
        assert (action.kind, action.dest, action.archive, action.reason) == ("skip", None, None, "library unavailable")
    assert not Archive(OTHER_ARCHIVE).has_name(CINE + ".mp4")
    assert len([k for k in cache if isinstance(k, tuple)]) == 1


def test_library_leftover_channel_with_dash_in_name(env):
    lib = lib_show(env)
    name = "A - B - S2006E040801 - 2006-04-08 - T [9DfdRdOM_B0]"
    season = env["yt"] / "A - B" / "Season 2006"
    touch(season / (name + ".nfo"))
    action = r.plan_file(touch(env["todo"] / (name + ".mp4")), [lib], env["convert"], TODAY)
    assert (action.kind, action.dest) == ("encode", season / (name + ".mp4"))


def test_library_target_ignores_non_library_names_and_shows(env):
    assert r.library_target(env["todo"] / "Random.mp4", [lib_show(env)]) is None
    assert r.library_target(env["todo"] / (CINE + ".mp4"), [make_show("X", env["yt"])]) is None


def test_other_extension_skipped(env):
    action = r.plan_file(touch(env["todo"] / "Bistro Huddy - 2026-08-19 - Title.jpg"), [], env["convert"], TODAY)
    assert action.kind == "skip"
    assert action.dest is None


def test_plan_file_writes_nothing(env):
    show = make_show("Bistro Huddy", env["yt"], library="YouTube", season="auto_year")
    src = touch(env["todo"] / "Bistro Huddy - 2026-08-19 - Title.mp4")
    before = sorted(env["tmp"].rglob("*"))
    r.plan_file(src, [show], env["convert"], TODAY)
    assert sorted(env["tmp"].rglob("*")) == before
    assert not (env["yt"] / "Bistro Huddy").exists()
    assert not (env["tmp"] / "Done").exists()


# --- final numbers (convert --helper) -----------------------------------------------------------

@pytest.fixture
def show_named(tmp_path):
    return lambda prefix: make_show(prefix, tmp_path, match=[prefix])


@pytest.fixture
def dated_show(tmp_path):
    return make_show("Show", tmp_path, season="from_name", match=["Show"])


@pytest.mark.parametrize("name,expected", [
    ("Legends of Avantris - S2023E071101 - 2023-07-11 - Too Many Cooks [MBkyMRepuyo].mp4", True),
    ("Show - S01E03 - Pilot.mkv", True),
    ("Show - S01E__ - Pilot.mkv", False),
    ("Show - 2024-01-01 - Title.mkv", False),
    ("Show - Some Title.mkv", False),
])
def test_has_final_number(name, expected, show_named):
    assert r.has_final_number(name, show_named(name.split(" - ")[0])) is expected


def test_final_dest_takes_the_next_date_code_when_one_landed_meanwhile(tmp_path, dated_show):
    season = tmp_path / "Season 2024"
    season.mkdir()
    src = tmp_path / "Show - 2024-01-01 - Other.mkv"
    src.write_bytes(b"x")
    action = r.Action("encode", src, season / "Show - S2024E010101 - 2024-01-01 - Other.mkv",
                      None, dated_show, "Show")
    (season / "Show - S2024E010101 - 2024-01-01 - First.mkv").write_bytes(b"y")  # the helper filed it
    assert r.final_dest(action).name == "Show - S2024E010102 - 2024-01-01 - Other.mkv"


def test_final_dest_unchanged_for_a_final_number(tmp_path, dated_show):
    src = tmp_path / "Show - S01E03 - Pilot.mkv"
    dest = tmp_path / "Season 01" / src.name
    action = r.Action("encode", src, dest, None, dated_show, "Show")
    assert r.final_dest(action) == dest
