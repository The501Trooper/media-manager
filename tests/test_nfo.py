import xml.etree.ElementTree as ET

from media_manager.plex import nfo

DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'


def parse(content):
    return ET.fromstring(content.encode("utf-8"))


def make_episode(**overrides):
    fields = dict(
        title="Yep, That’s a Folding iPhone", channel="TechLinked", season=2026, episode=91301,
        upload_date="2026-09-13", description="Line one\nLine two", duration=540, video_id="mikDGdoFGmw",
    )
    fields.update(overrides)
    return nfo.episode_nfo(**fields)


def test_episode_nfo_fields():
    content = make_episode()
    assert content.startswith(DECL)
    root = parse(content)
    assert root.tag == "episodedetails"
    assert root.findtext("title") == "Yep, That’s a Folding iPhone"
    assert root.findtext("showtitle") == "TechLinked"
    assert root.findtext("season") == "2026"
    assert root.findtext("episode") == "91301"
    assert root.findtext("aired") == "2026-09-13"
    assert root.findtext("premiered") == "2026-09-13"
    assert root.findtext("plot") == "Line one\nLine two"
    assert root.findtext("runtime") == "9"
    assert root.findtext("studio") == "TechLinked"
    uid = root.find("uniqueid")
    assert uid.text == "mikDGdoFGmw"
    assert uid.attrib == {"type": "youtube", "default": "true"}


def test_escaping_round_trips():
    title = 'A & B <C> "D" 🎮'
    content = make_episode(title=title)
    assert "&amp;" in content and "&lt;C&gt;" in content
    assert parse(content).findtext("title") == title


def test_invalid_xml_chars_removed():
    root = parse(make_episode(description="a\x0bb\x00c\x1fd"))
    assert root.findtext("plot") == "abcd"


def test_missing_optional_fields_omitted():
    root = parse(make_episode(description=None, duration=None))
    assert root.find("plot") is None
    assert root.find("runtime") is None


def test_runtime_minutes():
    assert nfo.runtime_minutes(540) == 9
    assert nfo.runtime_minutes(20) == 1
    assert nfo.runtime_minutes(0) is None
    assert nfo.runtime_minutes(None) is None


def test_tvshow_nfo():
    content = nfo.tvshow_nfo(channel="TechLinked", description="Tech news", channel_id="UCeeFfhMcJa1kjtfZAGskOCA")
    assert content.startswith(DECL)
    root = parse(content)
    assert root.tag == "tvshow"
    assert root.findtext("title") == "TechLinked"
    assert root.findtext("plot") == "Tech news"
    assert root.findtext("studio") == "TechLinked"
    assert root.find("uniqueid").text == "UCeeFfhMcJa1kjtfZAGskOCA"
    assert parse(nfo.tvshow_nfo(channel="X", description=None, channel_id="UC1")).find("plot") is None


def test_write_nfo(tmp_path):
    path = tmp_path / "a.nfo"
    content = make_episode(title="Café 🎮")
    nfo.write_nfo(str(path), content)
    assert path.read_text(encoding="utf-8") == content
