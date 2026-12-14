import os

import pytest

from media_manager.plex import naming

ROOT = "M:\\YouTube"


@pytest.mark.parametrize("raw, expected", [
    ('a<b>c:d"e/f\\g|h?i*j', "a＜b＞c：d＂e／f＼g｜h？i＊j"),
    ("line\none\ttab", "line one tab"),
    ("bell\x07char\x7f", "bell char"),
    ("  lots    of   space  ", "lots of space"),
    ("ends with dots...", "ends with dots"),
    ("dots and spaces . . ", "dots and spaces"),
    ("emoji 🎮 ok", "emoji 🎮 ok"),
])
def test_sanitize(raw, expected):
    assert naming.sanitize(raw, "Untitled") == expected


@pytest.mark.parametrize("raw", ["", None, "   ", "...", "\x00\x01"])
def test_sanitize_empty_uses_fallback(raw):
    assert naming.sanitize(raw, "Untitled") == "Untitled"


@pytest.mark.parametrize("raw, expected", [("CON", "CON_"), ("nul", "nul_"), ("com1", "com1_"), ("LPT9", "LPT9_"), ("CONSOLE", "CONSOLE")])
def test_sanitize_reserved_names(raw, expected):
    assert naming.sanitize(raw, "x") == expected


def test_channel_folder_caps_length_and_falls_back():
    assert naming.channel_folder("TechLinked") == "TechLinked"
    assert len(naming.channel_folder("x" * 100)) == 60
    assert naming.channel_folder(("a" * 59) + " b") == "a" * 59
    assert naming.channel_folder(None) == "Unknown Channel"


def test_upload_date_from_info():
    assert naming.upload_date_from_info({"upload_date": "20260913"}) == "2026-09-13"
    # 2026-09-13 23:30 UTC
    assert naming.upload_date_from_info({"timestamp": 1789342200}) == "2026-09-13"
    assert naming.upload_date_from_info({}) is None


def test_episode_number_and_code():
    assert naming.episode_number("2026-09-13", 1) == 91301
    assert naming.episode_number("2026-01-02", 12) == 10212
    assert naming.episode_code(2026, 91301) == "S2026E091301"
    assert naming.episode_code(2026, 10212) == "S2026E010212"


def test_episode_number_past_99_uses_distinct_8_digit_range():
    assert naming.episode_number("2024-12-20", 100) == 11220100
    assert naming.episode_number("2026-01-01", 105) == 10101105
    # Would be 101105, the same as Oct 11's 5th episode, without the leading 1.
    assert naming.episode_number("2026-01-01", 105) != naming.episode_number("2026-10-11", 5)
    assert naming.episode_code(2024, 11220100) == "S2024E11220100"


def test_episodes_in_filenames_only_matching_season():
    names = [
        "TechLinked - S2026E091301 - 2026-09-13 - A [aaaaaaaaaaa].mp4",
        "TechLinked - S2026E091302 - 2026-09-13 - B [bbbbbbbbbbb].nfo",
        "TechLinked - S2026E10913100 - 2026-09-13 - D [ddddddddddd].mp4",
        "TechLinked - S2025E091301 - 2025-09-13 - C [ccccccccccc].mp4",
        "poster.jpg",
    ]
    assert naming.episodes_in_filenames(names, 2026) == {91301, 91302, 10913100}


def test_next_counter():
    assert naming.next_counter("2026-09-13", set()) == 1
    assert naming.next_counter("2026-09-13", {91301, 91302}) == 3
    assert naming.next_counter("2026-09-13", {91303}) == 4
    assert naming.next_counter("2026-09-13", {91201, 91401}) == 1
    assert naming.next_counter("2026-09-13", {91399}) == 100
    assert naming.next_counter("2026-09-13", {91399, 10913100}) == 101
    assert naming.next_counter("2026-09-13", {10912100}) == 1
    with pytest.raises(ValueError):
        naming.next_counter("2026-09-13", {10913999})


def test_episode_basename_normal():
    name = naming.episode_basename(ROOT, "TechLinked", 2026, 91301, "2026-09-13", "Yep, That’s a Folding iPhone?", "mikDGdoFGmw")
    assert name == "TechLinked - S2026E091301 - 2026-09-13 - Yep, That’s a Folding iPhone？ [mikDGdoFGmw]"


def test_episode_basename_truncates_title_only():
    folder = "F" * 60
    name = naming.episode_basename(ROOT, folder, 2026, 91301, "2026-09-13", "T" * 400, "mikDGdoFGmw")
    full = os.path.join(ROOT, folder, "Season 2026", name + ".webm")
    assert len(full) == 240
    assert name.startswith(f"{folder} - S2026E091301 - 2026-09-13 - TTT")
    assert name.endswith("… [mikDGdoFGmw]")


def test_episode_basename_missing_title():
    name = naming.episode_basename(ROOT, "C", 2026, 91301, "2026-09-13", None, "mikDGdoFGmw")
    assert name == "C - S2026E091301 - 2026-09-13 - Untitled [mikDGdoFGmw]"
