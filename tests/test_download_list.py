
from media_manager.download import library_list as dl


def write(tmp_path, text):
    path = tmp_path / "videos.txt"
    path.write_text(text, encoding="utf-8")
    return str(path)


def no_playlists(url):
    raise AssertionError(f"unexpected list lookup: {url}")


def test_reads_bare_ids_and_video_urls(tmp_path):
    path = write(tmp_path, "abcdefghijk\n# comment\n\nhttps://youtu.be/bbbbbbbbbbb\n")
    assert dl.read_video_ids(path, no_playlists) == ["abcdefghijk", "bbbbbbbbbbb"]


def test_playlist_url_expands_to_its_videos(tmp_path):
    path = write(tmp_path, "https://www.youtube.com/playlist?list=PLxyz\n")
    calls = []

    def expand(url):
        calls.append(url)
        return ["aaaaaaaaaaa", "bbbbbbbbbbb"]

    assert dl.read_video_ids(path, expand) == ["aaaaaaaaaaa", "bbbbbbbbbbb"]
    assert calls == ["https://www.youtube.com/playlist?list=PLxyz"]


def test_watch_url_inside_playlist_is_just_that_video(tmp_path):
    path = write(tmp_path, "https://www.youtube.com/watch?v=abcdefghijk&list=PLxyz&index=3\n")
    assert dl.read_video_ids(path, no_playlists) == ["abcdefghijk"]


def test_duplicates_across_videos_and_playlists_are_dropped(tmp_path):
    path = write(tmp_path, "aaaaaaaaaaa\nhttps://youtube.com/playlist?list=PLxyz\n")
    assert dl.read_video_ids(path, lambda _: ["aaaaaaaaaaa", "ccccccccccc"]) == ["aaaaaaaaaaa", "ccccccccccc"]


def test_empty_playlist_warns_and_continues(tmp_path, capsys):
    path = write(tmp_path, "https://youtube.com/playlist?list=PLempty\nabcdefghijk\n")
    assert dl.read_video_ids(path, lambda _: []) == ["abcdefghijk"]
    assert "no videos found in https://www.youtube.com/playlist?list=PLempty" in capsys.readouterr().out


def test_unrecognised_line_warns(tmp_path, capsys):
    path = write(tmp_path, "not a video\n")
    assert dl.read_video_ids(path, no_playlists) == []
    assert "no video ID, playlist or channel" in capsys.readouterr().out


def test_channel_links_expand_to_their_videos_tab(tmp_path):
    path = write(tmp_path, "\n".join([
        "https://www.youtube.com/@Stormfall33/videos",
        "https://youtube.com/@Stormfall33",
        "https://www.youtube.com/channel/UCabc123/shorts",
        "https://www.youtube.com/c/SomeName/streams?view=0",
        "https://www.youtube.com/user/OldName/featured",
        "https://m.youtube.com/@mobile",
    ]))
    calls = []

    def expand(url):
        calls.append(url)
        return []

    dl.read_video_ids(path, expand)
    assert calls == [
        "https://www.youtube.com/@Stormfall33/videos",
        "https://www.youtube.com/@Stormfall33/videos",
        "https://www.youtube.com/channel/UCabc123/shorts",
        "https://www.youtube.com/c/SomeName/streams",
        "https://www.youtube.com/user/OldName/videos",
        "https://www.youtube.com/@mobile/videos",
    ]


def test_shorts_video_url_is_not_mistaken_for_a_channel(tmp_path):
    path = write(tmp_path, "https://www.youtube.com/shorts/abcdefghijk\n")
    assert dl.read_video_ids(path, no_playlists) == ["abcdefghijk"]


def test_ids_from_lines():
    lines = ["abcdefghijk\n", "# c\n", "\n", "https://youtu.be/bbbbbbbbbbb\n",
             "https://www.youtube.com/playlist?list=PLx\n", "abcdefghijk\n"]
    assert dl.ids_from_lines(lines, lambda url: ["ccccccccccc"]) == ["abcdefghijk", "bbbbbbbbbbb", "ccccccccccc"]


def test_missing_archive_is_empty(tmp_path):
    assert dl.load_archive(str(tmp_path / "none.txt")) == set()


def test_archive_round_trips_in_yt_dlp_format(tmp_path):
    path = str(tmp_path / "archive.txt")
    dl.record_in_archive(path, "aaaaaaaaaaa")
    dl.record_in_archive(path, "bbbbbbbbbbb")
    with open(path, encoding="utf-8") as f:
        assert f.read() == "youtube aaaaaaaaaaa\nyoutube bbbbbbbbbbb\n"
    assert dl.load_archive(path) == {"aaaaaaaaaaa", "bbbbbbbbbbb"}


def test_archive_ignores_other_extractors_and_blank_lines(tmp_path):
    path = tmp_path / "archive.txt"
    path.write_text("youtube aaaaaaaaaaa\n\nvimeo 12345\nyoutube  bbbbbbbbbbb \n", encoding="utf-8")
    assert dl.load_archive(str(path)) == {"aaaaaaaaaaa", "bbbbbbbbbbb"}
