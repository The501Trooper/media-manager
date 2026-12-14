from pathlib import Path

import pytest
import yaml

from media_manager import cli, paths, shows
from media_manager.archive import OTHER_ARCHIVE, Archive, archive_path
from media_manager.migrate import archives as ma


def make_show(library, name, downloader="ytdlp", match=()):
    return shows.Show(media_type="video", library=library, library_path=Path("M:/x"), name=name, folder=None,
                      source="s", downloader=downloader, urls=(), season=1, match=tuple(match), enabled=True,
                      convert=True, encoders=("x265",), subs=False, settings={})


def config_of(*show_list):
    return shows.MediaConfig(shows=list(show_list), encoders={}, convert={})


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def lines_of(path):
    return sorted(Path(path).read_text(encoding="utf-8").split())


@pytest.fixture(autouse=True)
def clean_archives():
    import shutil
    import tempfile
    assert Path(tempfile.gettempdir()).resolve() in paths.ARCHIVES.resolve().parents
    shutil.rmtree(paths.ARCHIVES, ignore_errors=True)
    yield
    shutil.rmtree(paths.ARCHIVES, ignore_errors=True)


def test_shared_archive_seeds_every_show(tmp_path):
    a, b = make_show("TV Shows", "A"), make_show("TV Shows", "B")
    shared = write(tmp_path / "Dropout.txt", "youtube x1\nyoutube x2\n")
    migration = {"archives": {"TV Shows/A": [str(shared)], "TV Shows/B": [str(shared)]}}
    result = ma.migrate(config_of(a, b), migration, tmp_path / "none.txt", [], False)
    for show in (a, b):
        arc = Archive(archive_path(show))
        assert "youtube x1" in arc and "youtube x2" in arc
    assert result[str(archive_path(a))] == 2


def test_ffmpeg_lines_split_by_prefix(tmp_path):
    d20 = make_show("TV Shows", "Dimension 20 (2018)", match=["Dimension 20 (2018)"])
    live = make_show("TV Shows", "Dimension 20 Live (2024)", match=["Dimension 20 Live (2024)"])
    ff = write(tmp_path / "archive.txt",
               "Dimension 20 Live (2024) - S01E01 - a.mkv\r\nDimension 20 (2018) - S01E01 - b.mkv\r\nOther Show - S01E01.mkv\r\n\r\n")
    ma.migrate(config_of(d20, live), {}, ff, [], False)
    assert "Dimension 20 Live (2024) - S01E01 - a.mkv" in Archive(archive_path(live))
    assert "Dimension 20 Live (2024) - S01E01 - a.mkv" not in Archive(archive_path(d20))
    assert "Dimension 20 (2018) - S01E01 - b.mkv" in Archive(archive_path(d20))
    assert "Other Show - S01E01.mkv" in Archive(OTHER_ARCHIVE)


def test_ffmpeg_longest_prefix_wins_when_one_extends_the_other(tmp_path):
    x = make_show("TV Shows", "X", match=["A"])
    y = make_show("TV Shows", "Y", match=["A - B"])
    ff = write(tmp_path / "archive.txt", "A - B - S01E01.mkv\nA - S01E02.mkv\n")
    ma.migrate(config_of(x, y), {}, ff, [], False)
    assert "A - B - S01E01.mkv" in Archive(archive_path(y))
    assert "A - B - S01E01.mkv" not in Archive(archive_path(x))
    assert "A - S01E02.mkv" in Archive(archive_path(x))


def test_ffmpeg_match_is_folded_and_case_insensitive(tmp_path):
    show = make_show("TV Shows", "Show", match=["Show: Name (2020)"])
    ff = write(tmp_path / "archive.txt", "show\uff1a name (2020) - S01E01.mkv\n")
    ma.migrate(config_of(show), {}, ff, [], False)
    assert "show： name (2020) - S01E01.mkv" in Archive(archive_path(show))


def test_ffmpeg_lines_go_to_video_shows_not_podcasts(tmp_path):
    import dataclasses
    youtube = make_show("YouTube", "Distractible", match=["Distractible"])
    podcast = dataclasses.replace(make_show("Podcasts", "Distractible", downloader="podcast",
                                            match=["Distractible"]), media_type="audio")
    ff = write(tmp_path / "archive.txt", "Distractible - 2024-01-01 - x.mp4\n")
    ma.migrate(config_of(podcast, youtube), {}, ff, [], False)
    assert "Distractible - 2024-01-01 - x.mp4" in Archive(archive_path(youtube))
    assert not archive_path(podcast).exists()


def test_real_run_always_creates_other_archive(tmp_path):
    result = ma.migrate(config_of(), {}, tmp_path / "none.txt", [], False)
    assert OTHER_ARCHIVE.is_file() and OTHER_ARCHIVE.read_text(encoding="utf-8") == ""
    assert result[str(OTHER_ARCHIVE)] == 0
    ma.migrate(config_of(), {}, tmp_path / "none.txt", [], False)  # an existing one is left as it is
    assert OTHER_ARCHIVE.read_text(encoding="utf-8") == ""


def test_print_run_does_not_create_other_archive(tmp_path):
    ma.migrate(config_of(), {}, tmp_path / "none.txt", [], True)
    assert not OTHER_ARCHIVE.exists()


def test_cli_missing_media_yaml_exits_2(tmp_path, capsys):
    code = cli.main(cli.parse_args(["migrate-archives", "--print", "--config", str(tmp_path / "nope.yaml")]))
    assert code == 2
    assert "nope.yaml" in capsys.readouterr().out
    assert not paths.ARCHIVES.exists()


def test_library_archives_union_for_youtube_library_shows(tmp_path):
    yt = make_show("YouTube", "Chan", downloader="youtube_library")
    other = make_show("YouTube", "Plain")
    one, two = write(tmp_path / "1.txt", "youtube a\nyoutube b\n"), write(tmp_path / "2.txt", "youtube b\nyoutube c\n")
    ma.migrate(config_of(yt, other), {}, tmp_path / "none.txt", [one, two], False)
    assert all(f"youtube {x}" in Archive(archive_path(yt)) for x in "abc")
    assert len(lines_of(archive_path(yt))) == 6  # three lines, each split on its space by lines_of
    assert not archive_path(other).exists()


def test_podcast_archive_is_read_from_its_folder(tmp_path):
    pod = make_show("Podcasts", "Pod", downloader="podcast")
    write(tmp_path / "pod" / "archive.txt", "guid-1\nguid-2\n")
    migration = {"podcast_dirs": {"podcasts/POD": str(tmp_path / "pod")}}
    ma.migrate(config_of(pod), migration, tmp_path / "none.txt", [], False)
    assert "guid-1" in Archive(archive_path(pod)) and "guid-2" in Archive(archive_path(pod))


def test_unknown_show_null_dir_and_missing_file_warn_only(tmp_path, capsys):
    pod = make_show("Podcasts", "Pod", downloader="podcast")
    migration = {"archives": {"TV Shows/Gone": [str(tmp_path / "x.txt")], "Podcasts/Pod": [str(tmp_path / "missing.txt")]},
                 "podcast_dirs": {"Podcasts/Pod": None, "Podcasts/Gone": str(tmp_path)}}
    result = ma.migrate(config_of(pod), migration, tmp_path / "none.txt", [], False)
    out = capsys.readouterr().out
    # unknown show, missing file, null dir, unknown podcast, ffmpeg archive, Floatplane show not in media.yaml
    assert out.count("--- WARNING:") == 6
    assert sum(result.values()) == 0


def test_second_run_adds_nothing(tmp_path):
    show = make_show("TV Shows", "A", match=["A"])
    src = write(tmp_path / "s.txt", "l1\nl2\n")
    ff = write(tmp_path / "ff.txt", "A - S01E01.mkv\nzzz.mkv\n")
    migration = {"archives": {"TV Shows/A": [str(src)]}}
    first = ma.migrate(config_of(show), migration, ff, [], False)
    assert sum(first.values()) == 4
    second = ma.migrate(config_of(show), migration, ff, [], False)
    assert sum(second.values()) == 0


def test_print_only_writes_nothing(tmp_path):
    show = make_show("TV Shows", "A", match=["A"])
    ff = write(tmp_path / "ff.txt", "A - S01E01.mkv\nzzz.mkv\n")
    result = ma.migrate(config_of(show), {}, ff, [], True)
    assert sum(result.values()) == 2
    assert not paths.ARCHIVES.exists()


def test_cli_print_reports_and_returns_zero(tmp_path, capsys):
    media = write(tmp_path / "media.yaml", "")
    ff = write(tmp_path / "ff.txt", "zzz.mkv\n")
    code = cli.main(cli.parse_args(["migrate-archives", "--print", "--config", str(media),
                                    "--ffmpeg-archive", str(ff), "--library-archive", str(tmp_path / "no.txt")]))
    out = capsys.readouterr().out
    assert code == 0
    assert "_other.txt: would add 1" in out and "Total: would add 1" in out
    assert not OTHER_ARCHIVE.exists()


FP_SHOW = "TV Shows/Floatplane Exclusive (2017)"


def fp_show():
    return make_show("TV Shows", "Floatplane Exclusive (2017)")


def fp_db(tmp_path, text='{"tgYjwtR2w4": {"videoTitle": "a"}, "abc_DEF-12": {}}'):
    return write(tmp_path / "attachments.json", text)


def fp_migrate(tmp_path, db, print_only=False, extra=None, show=None):
    migration = {"floatplane": {"show": FP_SHOW, "db": str(db), **(extra or {})}}
    return ma.migrate(config_of(show or fp_show()), migration, tmp_path / "none.txt", [], print_only)


def test_floatplane_keys_become_archive_lines(tmp_path):
    show = fp_show()
    result = fp_migrate(tmp_path, fp_db(tmp_path), show=show)
    arc = Archive(archive_path(show))
    assert "floatplane tgYjwtR2w4" in arc and "floatplane abc_DEF-12" in arc
    assert result[str(archive_path(show))] == 2


def test_floatplane_second_run_adds_nothing(tmp_path):
    db = fp_db(tmp_path)
    fp_migrate(tmp_path, db)
    assert fp_migrate(tmp_path, db)[str(archive_path(fp_show()))] == 0


def test_floatplane_missing_or_bad_db_warns_and_adds_nothing(tmp_path, capsys):
    for text in (None, "{not json", "[1, 2]", "null"):
        db = tmp_path / "attachments.json"
        db.unlink(missing_ok=True)
        if text is not None:
            write(db, text)
        result = fp_migrate(tmp_path, db)
        out = capsys.readouterr().out
        assert "attachments.json" in out and "--- WARNING:" in out
        assert result.get(str(archive_path(fp_show())), 0) == 0
    assert not archive_path(fp_show()).exists()


def test_floatplane_show_not_in_media_yaml_warns(tmp_path, capsys):
    db = fp_db(tmp_path)
    result = ma.migrate(config_of(), {"floatplane": {"db": str(db)}}, tmp_path / "none.txt", [], False)
    assert "Floatplane Exclusive (2017)" in capsys.readouterr().out
    assert sum(result.values()) == 0


def test_floatplane_invalid_keys_skipped_with_one_warning(tmp_path, capsys):
    db = fp_db(tmp_path, '{"good1": {}, "bad key": {}, "x\\ny": {}, "": {}}')
    result = fp_migrate(tmp_path, db)
    out = capsys.readouterr().out
    warnings = [line for line in out.splitlines() if "WARNING: floatplane" in line]
    assert len(warnings) == 1 and "3 keys" in warnings[0]
    assert result[str(archive_path(fp_show()))] == 1
    assert "floatplane good1" in Archive(archive_path(fp_show()))


def test_floatplane_print_only_counts_and_writes_nothing(tmp_path):
    result = fp_migrate(tmp_path, fp_db(tmp_path), print_only=True)
    assert result[str(archive_path(fp_show()))] == 2
    assert not paths.ARCHIVES.exists()


def test_floatplane_db_argument_overrides_config(tmp_path):
    other = write(tmp_path / "other.json", '{"zzz": {}}')
    migration = {"floatplane": {"show": FP_SHOW, "db": str(fp_db(tmp_path))}}
    show = fp_show()
    result = ma.migrate(config_of(show), migration, tmp_path / "none.txt", [], False, floatplane_db=other)
    assert result[str(archive_path(show))] == 1


def test_floatplane_defaults_are_the_documented_ones():
    assert ma.FLOATPLANE_SHOW == FP_SHOW
    assert ma.FLOATPLANE_DB == Path("P:/Code/floatplane-downloader/db/attachments.json")


def test_cli_floatplane_db_option(tmp_path, capsys):
    media = write(tmp_path / "media.yaml", "")
    args = cli.parse_args(["migrate-archives", "--print", "--config", str(media), "--floatplane-db", str(tmp_path / "f.json")])
    assert args.floatplane_db == str(tmp_path / "f.json")


def test_cli_bad_media_yaml_exits_2(tmp_path, capsys):
    media = write(tmp_path / "media.yaml", "shows: [unclosed")
    assert cli.main(cli.parse_args(["migrate-archives", "--config", str(media)])) == 2
