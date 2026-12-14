import shutil
import subprocess
from pathlib import Path

import feedparser
import pytest
from mutagen.id3 import ID3

from media_manager import archive as archive_mod
from media_manager import paths
from media_manager.archive import Archive, archive_path
from media_manager.podcasts import feeds
from media_manager.shows import Show

FEED_URL = "https://feeds.example.com/private?token=SECRET123"
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def make_show(tmp_path, name="Test Show", metadata=None, folder=None):
    settings = {"metadata": metadata} if metadata else {}
    return Show(
        media_type="audio", library="Podcasts", library_path=tmp_path / "lib", name=name,
        folder=folder, source="", downloader="podcast", urls=({"url": FEED_URL, "filename": None},),
        season=1, match=(), enabled=True, convert=False, encoders=("x265",), subs=False,
        settings=settings,
    )


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "ARCHIVES", tmp_path / "archives")
    monkeypatch.setattr(archive_mod.paths, "ARCHIVES", tmp_path / "archives")


@pytest.fixture(scope="session")
def sample_mp3(tmp_path_factory):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    path = tmp_path_factory.mktemp("audio") / "sample.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
         "-t", "1", "-q:a", "9", str(path)], check=True)
    return path


def item(guid, title, date, enclosure=True, ext="mp3", mime="audio/mpeg"):
    name = f"{guid}.{ext}" if ext else guid
    enc = f'<enclosure url="https://cdn.example.com/{name}" type="{mime}" length="1"/>' if enclosure else ""
    guid_xml = f"<guid>{guid}</guid>" if guid else ""
    date_xml = f"<pubDate>{date}</pubDate>" if date else ""
    return f"<item><title>{title}</title>{guid_xml}{date_xml}{enc}</item>"


def rss(items, title="Feed Title", image=None):
    img = f"<image><url>{image}</url><title>x</title><link>https://x</link></image>" if image else ""
    return (f'<?xml version="1.0"?><rss version="2.0"><channel><title>{title}</title>'
            f"<link>https://example.com</link><description>d</description>{img}{''.join(items)}"
            "</channel></rss>")


def jan(day, year=2024):
    return f"Mon, {day:02d} Jan {year} 10:00:00 GMT"


def parse_of(xml):
    return lambda url: feedparser.parse(xml)


@pytest.fixture(scope="session")
def sample_m4a(tmp_path_factory):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    path = tmp_path_factory.mktemp("audio") / "sample.m4a"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
         "-t", "1", "-c:a", "aac", str(path)], check=True)
    return path


class Fetcher:
    def __init__(self, source=None, fail_urls=()):
        self.source, self.fail_urls, self.calls = source, set(fail_urls), []

    def __call__(self, url, dest):
        self.calls.append(url)
        if any(f in url for f in self.fail_urls):
            Path(dest).write_bytes(b"partial")
            raise OSError(f"boom fetching {url}")
        if "cover" in url:
            Path(dest).write_bytes(b"IMG")
        elif self.source is not None:
            shutil.copyfile(self.source, dest)
        else:
            Path(dest).write_bytes(b"data")


def run(show, xml, fetch, **kw):
    return feeds.download_feed(show, fetch=fetch, parse=parse_of(xml), sleep=lambda s: None, **kw)


def names(show, year="2024"):
    return sorted(p.name for p in (feeds.show_dir(show) / year).iterdir())


def test_track_numbers_per_year(tmp_path):
    show = make_show(tmp_path)
    xml = rss([item("c", "Third", jan(3)), item("a", "First", jan(1)), item("b", "Second", jan(2)),
               item("d", "Other", jan(1, 2023))])
    plan = feeds.plan_episodes(feedparser.parse(xml))
    by_guid = {e.guid: e for e in plan}
    assert [by_guid[g].track for g in "abc"] == [1, 2, 3]
    assert by_guid["d"].track == 1 and by_guid["d"].year == "2023"
    assert by_guid["a"].filename == "01 - First.mp3"


@pytest.mark.parametrize("count,padding", [(100, 2), (101, 3)])
def test_padding_100_vs_101(count, padding):
    items = [item(f"g{i}", f"T{i}", f"Mon, 01 Jan 2024 {i // 60:02d}:{i % 60:02d}:00 GMT") for i in range(count)]
    plan = feeds.plan_episodes(feedparser.parse(rss(items)))
    assert len(plan) == count and {e.padding for e in plan} == {padding}
    assert plan[0].filename.startswith("0" * (padding - 1) + "1 - ")


def test_filename_sanitized():
    xml = rss([item("a", 'Why?  A/B: "Test" &lt;x&gt; |  y', jan(1), ext="m4a")])
    (ep,) = feeds.plan_episodes(feedparser.parse(xml))
    assert ep.filename == "01 - Why AB Test x y.m4a"
    long = rss([item("a", "x" * 300, jan(1))])
    (ep,) = feeds.plan_episodes(feedparser.parse(long))
    assert ep.filename == "01 - " + "x" * 150 + ".mp3"


def test_skips_archived_guids(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    Archive(archive_path(show)).add("a")
    fetch = Fetcher(sample_mp3)
    result = run(show, rss([item("a", "One", jan(1)), item("b", "Two", jan(2))]), fetch)
    assert result.downloaded and len(fetch.calls) == 1
    assert names(show) == ["02 - Two.mp3"]


def test_entry_without_enclosure_or_guid_or_date(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    xml = rss([item("a", "NoEnc", jan(1), enclosure=False), item(None, "NoGuid", jan(2)),
               item("c", "NoDate", None), item("d", "Good", jan(4))])
    result = run(show, xml, Fetcher(sample_mp3))
    assert result.failed == []
    assert names(show) == ["02 - Good.mp3"]  # NoEnc keeps track 1; Good is entry 2 (NoGuid/NoDate unnumbered)
    assert "a" not in Archive(archive_path(show))
    assert "d" in Archive(archive_path(show))


def test_download_writes_part_then_renames(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    xml = rss([item("bad", "Bad", jan(1)), item("ok", "Ok", jan(2))])
    result = run(show, xml, Fetcher(sample_mp3, fail_urls=["bad.mp3"]))
    assert names(show) == ["02 - Ok.mp3"]  # no .part, no 01 .mp3
    assert any("01 - Bad" in f for f in result.failed)
    arch = Archive(archive_path(show))
    assert "bad" not in arch and "ok" in arch


def test_part_file_used_during_download(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    seen = []

    def fetch(url, dest):
        seen.append(str(dest))
        shutil.copyfile(sample_mp3, dest)

    run(show, rss([item("a", "One", jan(1))]), fetch)
    assert seen == [str(feeds.show_dir(show) / "2024" / "01 - One.mp3.part")]


def test_retries_three_times(tmp_path):
    show = make_show(tmp_path)
    sleeps = []
    attempts = []

    def fetch(url, dest):
        attempts.append(url)
        raise OSError("down")

    result = feeds.download_feed(show, fetch=fetch, parse=parse_of(rss([item("a", "One", jan(1))])),
                                 sleep=sleeps.append)
    assert len(attempts) == 3 and sleeps == [5, 5]
    assert len(result.failed) == 1 and not result.downloaded


@needs_ffmpeg
def test_tags_and_overrides(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    run(show, rss([item("a", "One", jan(5))]), Fetcher(sample_mp3))
    tags = ID3(feeds.show_dir(show) / "2024" / "01 - One.mp3")
    assert str(tags["TPE1"]) == "Feed Title" and str(tags["TPE2"]) == "Feed Title"
    assert str(tags["TALB"]) == "2024" and str(tags["TCON"]) == "Podcast"
    assert str(tags["TRCK"]) == "01" and str(tags["TDRC"]) == "2024-01-05"
    assert str(tags["TIT2"]) == "One"

    show2 = make_show(tmp_path, name="Other", metadata={"artist": "Me", "genre": "Comedy"})
    run(show2, rss([item("a", "One", jan(5))]), Fetcher(sample_mp3))
    tags = ID3(feeds.show_dir(show2) / "2024" / "01 - One.mp3")
    assert str(tags["TPE1"]) == "Me" and str(tags["TPE2"]) == "Me" and str(tags["TCON"]) == "Comedy"


def test_cover_downloaded_once(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    xml = rss([item("a", "One", jan(1)), item("b", "Two", jan(2))], image="https://img.example.com/cover.png?x=1")
    fetch = Fetcher(sample_mp3)
    run(show, xml, fetch)
    assert (feeds.show_dir(show) / "folder.png").read_bytes() == b"IMG"
    assert sum(1 for u in fetch.calls if "cover.png" in u) == 1
    apics = ID3(feeds.show_dir(show) / "2024" / "01 - One.mp3").getall("APIC")
    assert len(apics) == 1 and apics[0].data == b"IMG"
    fetch2 = Fetcher(sample_mp3)
    run(show, rss([item("c", "Three", jan(3))], image="https://img.example.com/cover.png"), fetch2)
    assert not any("cover.png" in u for u in fetch2.calls)


def test_duplicate_same_title_removed_smaller(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    year = feeds.show_dir(show) / "2024"
    year.mkdir(parents=True)
    small = year / "01 - One.m4a"
    small.write_bytes(b"x")
    run(show, rss([item("a", "One", jan(1))]), Fetcher(sample_mp3))
    assert not small.exists()
    assert (year / "01 - One.mp3").exists()


def test_duplicate_different_title_kept_and_warned(tmp_path, sample_mp3, capsys):
    show = make_show(tmp_path)
    year = feeds.show_dir(show) / "2024"
    year.mkdir(parents=True)
    (year / "01 - Old Name.mp3").write_bytes(b"x")
    run(show, rss([item("a", "One", jan(1))]), Fetcher(sample_mp3))
    assert names(show) == ["01 - Old Name.mp3", "01 - One.mp3"]
    assert "--- WARNING" in capsys.readouterr().out


def test_feed_url_never_printed(tmp_path, capsys):
    show = make_show(tmp_path)

    def parse(url):
        raise RuntimeError(f"cannot open {url}")

    result = feeds.download_feed(show, fetch=Fetcher(), parse=parse, sleep=lambda s: None)
    out = capsys.readouterr()
    assert "SECRET123" not in out.out + out.err
    assert not any("SECRET123" in f for f in result.failed)
    assert any("<feed url>" in f for f in result.failed)

    xml = rss([item("a", "One", jan(1))])

    def fetch(url, dest):
        raise OSError(f"bad {FEED_URL}")

    result = run(show, xml, fetch)
    out = capsys.readouterr()
    assert "SECRET123" not in out.out + out.err + "".join(result.failed)


def test_redact(tmp_path):
    show = make_show(tmp_path)
    assert feeds.redact(f"x {FEED_URL} y", show) == "x <feed url> y"
    assert "SECRET123" not in feeds.redact("token=SECRET123 only", show)


def test_unparsable_feed_is_a_failure(tmp_path):
    show = make_show(tmp_path)
    result = feeds.download_feed(show, fetch=Fetcher(), parse=lambda u: feedparser.parse("not xml at all"),
                                 sleep=lambda s: None)
    assert result.failed == ["Test Show: could not read the feed"]
    assert result.feed_title is None and result.downloaded == []


def test_feed_title_reported(tmp_path, sample_mp3):
    show = make_show(tmp_path)
    result = run(show, rss([item("a", "One", jan(1))]), Fetcher(sample_mp3))
    assert result.feed_title == "Feed Title"


def test_archive_written_after_tagging(tmp_path, sample_mp3, monkeypatch):
    show = make_show(tmp_path)
    order = []
    real_tag = feeds.tag_episode
    monkeypatch.setattr(feeds, "tag_episode", lambda *a, **k: (order.append("tag"), real_tag(*a, **k))[1])
    real_add = Archive.add
    monkeypatch.setattr(Archive, "add", lambda self, line: (order.append("archive"), real_add(self, line))[1])
    run(show, rss([item("a", "One", jan(1))]), Fetcher(sample_mp3))
    assert order == ["tag", "archive"]


def test_tag_failure_is_failure_and_not_archived(tmp_path):
    show = make_show(tmp_path)
    result = run(show, rss([item("a", "One", jan(1))]), Fetcher())  # b"data" is not audio
    assert len(result.failed) == 1
    assert "a" not in Archive(archive_path(show))
    assert not (feeds.show_dir(show) / "2024" / "01 - One.mp3").exists()


def test_html_error_page_is_failure_and_deleted(tmp_path):
    show = make_show(tmp_path)

    def fetch(url, dest):
        Path(dest).write_text("<html><body>404 not found</body></html>")

    result = run(show, rss([item("a", "One", jan(1))]), fetch)
    assert len(result.failed) == 1 and not result.downloaded
    assert not (feeds.show_dir(show) / "2024" / "01 - One.mp3").exists()
    assert "a" not in Archive(archive_path(show))


def test_binary_garbage_named_mp3_is_kept_with_warning(tmp_path, capsys):
    show = make_show(tmp_path)

    def fetch(url, dest):
        Path(dest).write_bytes(bytes([0, 255, 254, 1, 2, 3, 0, 200, 128]) * 40)

    result = run(show, rss([item("a", "One", jan(1))]), fetch)
    assert result.failed == [] and len(result.downloaded) == 1
    assert (feeds.show_dir(show) / "2024" / "01 - One.mp3").exists()
    assert "a" in Archive(archive_path(show))
    assert "--- WARNING: could not tag 01 - One.mp3" in capsys.readouterr().out


def test_m4a_enclosure_tagged_via_mp4(tmp_path, sample_m4a):
    from mutagen.mp4 import MP4
    show = make_show(tmp_path)
    result = run(show, rss([item("a", "One", jan(5), ext="m4a", mime="audio/mp4")]), Fetcher(sample_m4a))
    assert result.failed == []
    tags = MP4(feeds.show_dir(show) / "2024" / "01 - One.m4a")
    assert tags["\xa9nam"] == ["One"] and tags["\xa9ART"] == ["Feed Title"]
    assert tags["trkn"] == [(1, 0)]


def test_mislabelled_audio_is_tagged_by_content(tmp_path, sample_m4a):
    from mutagen.mp4 import MP4
    show = make_show(tmp_path)
    result = run(show, rss([item("a", "One", jan(5))]), Fetcher(sample_m4a))  # m4a bytes, .mp3 name
    path = feeds.show_dir(show) / "2024" / "01 - One.mp3"
    assert result.failed == [] and path.exists()
    assert MP4(path)["\xa9nam"] == ["One"]
    assert "a" in Archive(archive_path(show))


def test_tag_exception_on_real_audio_keeps_archives_and_warns(tmp_path, sample_mp3, monkeypatch, capsys):
    show = make_show(tmp_path)

    def broken(*a, **k):
        raise RuntimeError("cannot write tags")

    monkeypatch.setattr(feeds, "tag_episode", broken)
    result = run(show, rss([item("a", "One", jan(1))]), Fetcher(sample_mp3))
    assert result.failed == [] and len(result.downloaded) == 1
    assert (feeds.show_dir(show) / "2024" / "01 - One.mp3").exists()
    assert "a" in Archive(archive_path(show))
    assert "--- WARNING: could not tag 01 - One.mp3: cannot write tags" in capsys.readouterr().out


def test_extension_from_enclosure_type_when_url_has_none():
    for mime, ext in [("audio/mpeg", ".mp3"), ("audio/mp4", ".m4a"), ("audio/x-m4a", ".m4a"),
                      ("audio/aac", ".aac"), ("application/octet-stream", ".mp3")]:
        (ep,) = feeds.plan_episodes(feedparser.parse(rss([item("a", "One", jan(1), ext="", mime=mime)])))
        assert ep.filename.endswith(ext), (mime, ep.filename)


def test_episode_url_pieces_redacted_from_requests_style_errors(tmp_path, capsys):
    show = make_show(tmp_path)

    def fetch(url, dest):
        raise OSError("HTTPSConnectionPool(host='h', port=443): Max retries exceeded with url: "
                      "/ep/1.mp3?token=SECRET123")

    xml = rss([item("a", "One", jan(1)).replace("cdn.example.com/a.mp3", "cdn.example.com/ep/1.mp3?token=SECRET123")])
    result = run(show, xml, fetch)
    out = capsys.readouterr()
    assert "SECRET123" not in out.out + out.err + "".join(result.failed)


def test_short_query_not_redacted_in_feed_url(tmp_path):
    show = make_show(tmp_path)
    assert feeds.redact("a=1 is fine", show) == "a=1 is fine"


def test_part_removed_on_keyboard_interrupt(tmp_path):
    show = make_show(tmp_path)

    def fetch(url, dest):
        Path(dest).write_bytes(b"half")
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(show, rss([item("a", "One", jan(1))]), fetch)
    assert names(show) == []


def test_bozo_prints_exception_class_not_message(tmp_path, capsys):
    show = make_show(tmp_path)

    class Feed(dict):
        __getattr__ = dict.__getitem__

    def parse(url):
        return Feed(bozo=1, bozo_exception=ValueError(f"bad {FEED_URL}"), feed=Feed(), entries=[])

    result = feeds.download_feed(show, fetch=Fetcher(), parse=parse, sleep=lambda s: None)
    out = capsys.readouterr().out
    assert "(ValueError)" in out and "SECRET123" not in out
    assert result.failed == ["Test Show: could not read the feed"]


def _bozo_feed(entries, title=True):
    class Feed(dict):
        __getattr__ = dict.__getitem__

    def parse(url):
        inner = Feed(title="Feed Title") if title else Feed()
        return Feed(bozo=1, bozo_exception=ValueError(f"bad {FEED_URL}"), feed=inner, entries=entries)

    return parse


def test_bozo_feed_with_title_and_entries_is_read_anyway(tmp_path, capsys, sample_mp3):
    show = make_show(tmp_path)
    parsed = feedparser.parse(rss([item("a", "One", jan(1))]))
    base = _bozo_feed(parsed.entries)(None)
    base["feed"] = parsed.feed
    result = feeds.download_feed(show, fetch=Fetcher(sample_mp3), parse=lambda u: base, sleep=lambda s: None)
    out = capsys.readouterr().out
    assert "--- Test Show: feed reported ValueError; reading it anyway" in out
    assert "SECRET123" not in out and "bad " not in out
    assert result.failed == [] and len(result.downloaded) == 1


def test_bozo_feed_without_entries_still_fails(tmp_path, capsys):
    show = make_show(tmp_path)
    result = feeds.download_feed(show, fetch=Fetcher(), parse=_bozo_feed([]), sleep=lambda s: None)
    assert result.failed == ["Test Show: could not read the feed"]
    assert "(ValueError)" in capsys.readouterr().out


def test_healthy_empty_feed_is_not_a_failure(tmp_path, capsys):
    show = make_show(tmp_path)
    result = run(show, rss([]), Fetcher())
    assert result.failed == [] and result.downloaded == []
    assert result.feed_title == "Feed Title"
    assert "could not read" not in capsys.readouterr().out


# --- final-review fixes ---------------------------------------------------------

def test_existing_file_is_never_overwritten_and_is_archived(tmp_path, sample_mp3, capsys):
    show = make_show(tmp_path)
    existing = feeds.show_dir(show) / "2024" / "01 - One.mp3"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"YouTube version TXXX:SOURCE")
    fetch = Fetcher(sample_mp3)
    result = run(show, rss([item("a", "One", jan(1)), item("b", "Two", jan(2))]), fetch)
    assert existing.read_bytes() == b"YouTube version TXXX:SOURCE"
    assert fetch.calls == [fetch.calls[0]] and "b.mp3" in fetch.calls[0]  # only the second episode
    assert "a" in Archive(archive_path(show))
    assert result.failed == [] and result.downloaded == ["Test Show: 2024/02 - Two.mp3"]
    assert "Test Show: 2024/01 - One.mp3 already on disk; recorded in the archive" in capsys.readouterr().out


def test_existing_file_only_run_downloads_nothing(tmp_path):
    show = make_show(tmp_path)
    existing = feeds.show_dir(show) / "2024" / "01 - One.mp3"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    fetch = Fetcher()
    result = run(show, rss([item("a", "One", jan(1))]), fetch)
    assert fetch.calls == [] and result.downloaded == [] and result.failed == []
    assert not existing.with_name(existing.name + ".part").exists()


def test_redact_without_urls_returns_text_unchanged(tmp_path):
    import dataclasses
    show = dataclasses.replace(make_show(tmp_path), urls=())
    assert feeds.redact("some text", show) == "some text"


def test_redact_covers_every_url(tmp_path):
    import dataclasses
    show = dataclasses.replace(make_show(tmp_path), urls=(
        {"url": "https://a.example.com/one?token=AAAAAAAA", "filename": None},
        {"url": "https://b.example.com/two?token=BBBBBBBB", "filename": None}))
    text = feeds.redact("x https://a.example.com/one?token=AAAAAAAA y token=BBBBBBBB", show)
    assert "AAAAAAAA" not in text and "BBBBBBBB" not in text


def test_redact_scrubs_the_feed_path_token(tmp_path):
    import dataclasses
    show = dataclasses.replace(make_show(tmp_path), urls=(
        {"url": "https://feeds.example.com/rss/SUPERSECRETTOKEN/feed.xml", "filename": None},))
    text = feeds.redact("Max retries with url: /rss/SUPERSECRETTOKEN/feed.xml (Caused by)", show)
    assert "SUPERSECRETTOKEN" not in text


class FakeResponse:
    def __init__(self, status=200, reason="OK", content=b"", url="http://host/feed.xml", headers=None):
        self.status_code, self.reason, self.content, self.url = status, reason, content, url
        self.headers = headers or {}

    def raise_for_status(self):
        import requests
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error: {self.reason} for url: {self.url}",
                                     response=self)

    def iter_content(self, chunk_size):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_requests_fetch_error_is_status_and_reason_only(tmp_path, monkeypatch):
    redirected = "https://signed.example.com/final.mp3?sig=SECRET123"
    monkeypatch.setattr(feeds.requests, "get",
                        lambda *a, **k: FakeResponse(404, "Not Found", url=redirected))
    with pytest.raises(feeds.FetchError) as caught:
        feeds.requests_fetch("https://cdn.example.com/a.mp3", tmp_path / "a.part")
    assert str(caught.value) == "HTTP 404 Not Found"
    assert "SECRET123" not in str(caught.value) and caught.value.__suppress_context__


def test_requests_fetch_connection_error_is_class_and_host_only(tmp_path, monkeypatch):
    import requests

    def get(url, **kw):
        raise requests.ConnectionError("Max retries exceeded with url: /a.mp3?sig=SECRET123")

    monkeypatch.setattr(feeds.requests, "get", get)
    with pytest.raises(feeds.FetchError) as caught:
        feeds.requests_fetch("https://cdn.example.com/a.mp3?sig=SECRET123", tmp_path / "a.part")
    assert str(caught.value) == "ConnectionError (cdn.example.com)"


def test_default_parse_uses_timeout_and_resolves_relative_guids(monkeypatch):
    xml = rss([item("g-1", "One", jan(1))]).encode()
    seen = {}

    def get(url, **kw):
        seen.update(url=url, **kw)
        return FakeResponse(content=xml, url="http://host/feed.xml", headers={"content-type": "application/rss+xml"})

    monkeypatch.setattr(feeds.requests, "get", get)
    parsed = feeds._default_parse("http://host/feed.xml")
    assert seen["timeout"] == 60 and seen["headers"] == {"User-Agent": "PodcastDownloader/8.0"}
    assert parsed.entries[0].guid == "http://host/g-1"
    assert parsed.entries[0].guid == feedparser.parse(
        xml, response_headers={"content-location": "http://host/feed.xml"}).entries[0].guid


def test_feed_fetch_error_is_could_not_read_the_feed(tmp_path, monkeypatch, capsys):
    import requests
    show = make_show(tmp_path)

    def get(url, **kw):
        raise requests.ConnectionError(f"failed for {url}")

    monkeypatch.setattr(feeds.requests, "get", get)
    result = feeds.download_feed(show, fetch=Fetcher(), sleep=lambda s: None)
    out = capsys.readouterr()
    assert result.failed == ["Test Show: could not read the feed (ConnectionError)"]
    assert "SECRET123" not in out.out + out.err


def test_move_failure_fails_that_episode_only(tmp_path, sample_mp3, monkeypatch):
    show = make_show(tmp_path)
    real_replace = feeds.os.replace
    cleaned = []

    def replace(src, dst):
        if "01 - One" in str(dst):
            raise PermissionError(13, "in use")
        real_replace(src, dst)

    monkeypatch.setattr(feeds.os, "replace", replace)
    monkeypatch.setattr(feeds, "cleanup_duplicates", lambda d: cleaned.append(d))
    result = run(show, rss([item("a", "One", jan(1)), item("b", "Two", jan(2))]), Fetcher(sample_mp3))
    assert names(show) == ["02 - Two.mp3"]  # no .part left, second episode filed
    assert result.downloaded == ["Test Show: 2024/02 - Two.mp3"]
    assert len(result.failed) == 1 and "01 - One.mp3" in result.failed[0]
    assert "a" not in Archive(archive_path(show)) and "b" in Archive(archive_path(show))
    assert cleaned == [feeds.show_dir(show) / "2024"]


def test_feed_header_not_printed_by_download_feed(tmp_path, capsys):
    show = make_show(tmp_path)
    run(show, rss([]), Fetcher())
    assert f"--- {show.name} ---" not in capsys.readouterr().out
