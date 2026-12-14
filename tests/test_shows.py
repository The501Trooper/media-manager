import pytest

from media_manager import cli, paths, shows
from media_manager.shows import ConfigError


def write(tmp_path, text):
    path = tmp_path / "media.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def by_name(config):
    return {s.name: s for s in config.shows}


BASIC = """
video:
  TV Shows:
    path: P:/Videos/TV Shows
    shows:
      - {name: Game Changer (2019), url: u}
      - name: Off Show
        url: u
        enabled: false
audio:
  Podcasts:
    path: P:/Music/Podcasts
    shows:
      - name: Some Pod
        url: https://pod
"""


def test_resolution_order(tmp_path):
    path = write(tmp_path, """
sources:
  yt: {downloader: ytdlp, resolution: 720, subs: true}
video:
  TV:
    path: P:/TV
    source: yt
    resolution: 1080
    shows:
      - {name: A, url: u, subs: false}
      - {name: B, url: u}
""")
    got = by_name(shows.load(path))
    assert got["A"].settings["resolution"] == 1080
    assert got["A"].subs is False
    assert got["B"].subs is True
    assert got["B"].downloader == "ytdlp"


def test_url_and_urls_forms(tmp_path):
    path = write(tmp_path, """
video:
  TV:
    path: P:/TV
    shows:
      - {name: One, url: a}
      - name: Many
        urls: ["a", {url: b, filename: "X - S00E13 - %(title)s.%(ext)s"}]
""")
    got = by_name(shows.load(path))
    assert got["One"].urls == ({"url": "a", "filename": None},)
    assert got["Many"].urls == (
        {"url": "a", "filename": None},
        {"url": "b", "filename": "X - S00E13 - %(title)s.%(ext)s"},
    )


def test_defaults_per_media_type(tmp_path):
    got = by_name(shows.load(write(tmp_path, BASIC)))
    assert got["Game Changer (2019)"].season == "from_name"
    assert got["Some Pod"].season == "auto_year"
    assert got["Some Pod"].match == ("Some Pod",)
    assert got["Some Pod"].media_type == "audio"
    assert got["Some Pod"].library == "Podcasts"


def test_secret_tag(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("naddpod: https://x?auth=1\n", encoding="utf-8")
    monkeypatch.setattr(paths, "SECRETS_FILE", secrets)
    text = "audio:\n  P:\n    path: x\n    shows:\n      - {name: N, url: !secret %s}\n"
    got = by_name(shows.load(write(tmp_path, text % "naddpod")))
    assert got["N"].urls[0]["url"] == "https://x?auth=1"
    with pytest.raises(ConfigError) as e:
        shows.load(write(tmp_path, text % "naddpod2"))
    assert "naddpod2" in str(e.value)


def test_host_priority(tmp_path, monkeypatch):
    path = write(tmp_path, """
encoders:
  priority: {MEDIA-PC: [x265], HELPER-PC: [amf, x265], default: [nvenc, qsv, amf, x265]}
video:
  TV:
    path: P:/TV
    shows:
      - {name: A, url: u}
      - {name: B, url: u, encoders: [qsv]}
""")
    monkeypatch.setattr(shows.socket, "gethostname", lambda: "helper-pc")
    got = by_name(shows.load(path))
    assert got["A"].encoders == ("amf", "x265")
    assert got["B"].encoders == ("qsv", "x265")
    monkeypatch.setattr(shows.socket, "gethostname", lambda: "OTHER-PC")
    got = by_name(shows.load(path))
    assert got["A"].encoders == ("nvenc", "qsv", "amf", "x265")


def test_encoder_override_and_defaults(tmp_path):
    path = write(tmp_path, """
encoders:
  x265: {input: [], output: [-c:v, libx265, -crf, "20"]}
  mine: {input: [], output: [-c:v, foo]}
convert: {passes: 2}
video:
  TV:
    path: P:/TV
    encoders: [mine]
    shows: [{name: A, url: u}]
""")
    config = shows.load(path)
    assert config.encoders["x265"]["output"][-1] == "20"
    assert "nvenc" in config.encoders
    assert config.convert["passes"] == 2
    assert config.convert["max_size_ratio"] == 0.85
    assert config.convert["skip_below_kbps"] == 600
    assert config.shows[0].encoders == ("mine", "x265")


def test_empty_file_gives_defaults(tmp_path):
    config = shows.load(write(tmp_path, ""))
    assert config.shows == []
    assert config.convert["passes"] == 3


def test_download_defaults(tmp_path):
    config = shows.load(write(tmp_path, ""))
    assert config.download["staging_dir"] == "P:/Videos/Convert/Downloading"
    config = shows.load(write(tmp_path, "download: {staging_dir: D:/x}\n"))
    assert config.download["staging_dir"] == "D:/x"


def test_cookies_from_browser_is_a_setting_key(tmp_path):
    config = shows.load(write(tmp_path, """
sources:
  fp: {downloader: ytdlp, cookies_from_browser: false}
video:
  TV:
    path: P:/TV
    source: fp
    shows:
      - {name: A, url: u}
      - {name: B, url: u, cookies_from_browser: true}
"""))
    got = by_name(config)
    assert got["A"].settings["cookies_from_browser"] is False
    assert got["B"].settings["cookies_from_browser"] is True


def test_download_unknown_key(tmp_path):
    with pytest.raises(ConfigError) as e:
        shows.load(write(tmp_path, "download: {staging: x}\n"))
    assert "download" in str(e.value) and "staging" in str(e.value)


def test_download_staging_not_string(tmp_path):
    with pytest.raises(ConfigError) as e:
        shows.load(write(tmp_path, "download: {staging_dir: 3}\n"))
    assert "download.staging_dir" in str(e.value)


def test_convert_section_accepts_edge_values(tmp_path):
    config = shows.load(write(tmp_path, "convert: {max_size_ratio: 1, passes: 1, keep_source_dirs: []}\n"))
    assert config.convert["max_size_ratio"] == 1 and config.convert["passes"] == 1
    assert config.convert["keep_source_dirs"] == []


def test_sweep_limit_and_run_minutes_defaults_and_zero(tmp_path):
    config = shows.load(write(tmp_path, ""))
    assert config.convert["sweep_limit"] == 20 and config.convert["run_minutes"] == 120
    config = shows.load(write(tmp_path, "convert: {sweep_limit: 0, run_minutes: 0}\n"))
    assert config.convert["sweep_limit"] == 0 and config.convert["run_minutes"] == 0


def test_missing_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError, match="none.yaml"):
        shows.load(tmp_path / "none.yaml")


def test_undecodable_file_is_config_error(tmp_path):
    path = tmp_path / "media.yaml"
    path.write_bytes(b"video:\n  TV: \xff\xfe\x81\n")
    with pytest.raises(ConfigError, match="media.yaml"):
        shows.load(path)


def test_cli_shows_missing_config_exits_2(tmp_path, capsys):
    assert cli.cmd_shows(cli.parse_args(["shows", "--config", str(tmp_path / "nope.yaml")])) == 2
    assert "nope.yaml" in capsys.readouterr().out


SHOW = "video:\n  TV:\n    path: x\n    shows:\n      - %s\n"


@pytest.mark.parametrize("text, needles", [
    (SHOW % "{name: Foo, url: u, resoluton: 1}", ["Foo", "resoluton"]),
    (SHOW % "{name: Foo, url: u, source: nope}", ["nope"]),
    (SHOW % "{name: Foo, url: u, encoders: [bogus]}", ["bogus"]),
    ("encoders: {priority: [bogus]}\n" + SHOW % "{name: Foo, url: u}", ["bogus"]),
    (SHOW % "{name: Foo}", ["Foo", "url"]),
    ("video:\n  TV:\n    path: x\n    shows: [{name: Foo, url: u}, {name: Foo, url: u}]\n", ["Foo"]),
    ("video:\n  TV: {path: x, shows: []}\naudio:\n  TV: {path: y, shows: []}\n", ["TV"]),
    ("video:\n  TV:\n    shows: []\n", ["TV", "path"]),
    ("vidoe: {}\n", ["vidoe"]),
    ("convert: {pases: 1}\n", ["pases"]),
    ("encoders: {priority: {a: [x265]}}\n", ["default"]),
    ("convert: {keep_source_dirs: M:/Extra/Floatplane/To-Do}\n", ["keep_source_dirs"]),
    ("convert: {todo_dirs: [1]}\n", ["todo_dirs"]),
    ("convert: {max_size_ratio: null}\n", ["max_size_ratio"]),
    ("convert: {max_size_ratio: 0}\n", ["max_size_ratio"]),
    ("convert: {max_size_ratio: 1.5}\n", ["max_size_ratio"]),
    ("convert: {max_size_ratio: true}\n", ["max_size_ratio"]),
    ("convert: {passes: 0}\n", ["passes"]),
    ("convert: {passes: 2.5}\n", ["passes"]),
    ("convert: {passes: true}\n", ["passes"]),
    ("convert: {sweep_limit: -1}\n", ["sweep_limit"]),
    ("convert: {sweep_limit: 1.5}\n", ["sweep_limit"]),
    ("convert: {sweep_limit: true}\n", ["sweep_limit"]),
    ("convert: {run_minutes: -5}\n", ["run_minutes"]),
    ("convert: {run_minutes: null}\n", ["run_minutes"]),
    ("convert: {run_minutes: true}\n", ["run_minutes"]),
    ("convert: {skip_below_kbps: -1}\n", ["skip_below_kbps"]),
    ("convert: {skip_below_kbps: true}\n", ["skip_below_kbps"]),
    ("convert: {skip_below_kbps: 1.5}\n", ["skip_below_kbps"]),
    ("convert: {done_dir: [a]}\n", ["done_dir"]),
    ("convert: {review_dir: null}\n", ["review_dir"]),
    ("convert: {organize_script: 3}\n", ["organize_script"]),
    ("sources: {p: {downloader: podcast}}\naudio:\n  Pods:\n    path: x\n    source: p\n    shows:\n      - {name: Foo, urls: [a, b]}\n",
     ["Foo", "one feed url"]),
])
def test_load_errors(tmp_path, text, needles):
    with pytest.raises(ConfigError) as e:
        shows.load(write(tmp_path, text))
    for needle in needles:
        assert needle in str(e.value)


def test_select(tmp_path):
    got = shows.load(write(tmp_path, BASIC)).shows
    assert [s.name for s in shows.select(got)] == ["Game Changer (2019)", "Some Pod"]
    assert [s.name for s in shows.select(got, types=["audio"])] == ["Some Pod"]
    assert [s.name for s in shows.select(got, libraries=["tv SHOWS"])] == ["Game Changer (2019)"]
    assert [s.name for s in shows.select(got, only=["off show"])] == ["Off Show"]
    with pytest.raises(ConfigError, match="nope"):
        shows.select(got, only=["nope"])


def test_shows_command_exit_codes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "configure", lambda path=None: None)
    good = write(tmp_path, BASIC)
    assert cli.main(cli.parse_args(["shows", "--config", str(good)])) == 0
    out = capsys.readouterr().out
    assert "video/TV Shows/Game Changer (2019)  ytdlp  season from_name  enc x265" in out
    assert "Off Show" not in out
    bad = tmp_path / "bad.yaml"
    bad.write_text("vidoe: {}\n", encoding="utf-8")
    assert cli.main(cli.parse_args(["shows", "--config", str(bad)])) == 2
    assert "--- ERROR:" in capsys.readouterr().out
