from pathlib import Path

import pytest

from media_manager import alerts, cli, paths, settings
from media_manager.download import library_list
from media_manager.download import ytdlp as ytdlp_download
from media_manager.youtube import sorter


def write(tmp_path, text):
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_missing_file_gives_defaults(tmp_path):
    loaded = settings.load(str(tmp_path / "none.yaml"))
    assert loaded["youtube"] == settings.DEFAULTS["youtube"]
    assert loaded["downloads"]["cookies_browser"] == "firefox"
    assert loaded["plex"] is None


def test_values_override_defaults(tmp_path):
    loaded = settings.load(write(tmp_path, "downloads:\n  cookies_browser: chrome\n"))
    assert loaded["downloads"]["cookies_browser"] == "chrome"
    assert loaded["downloads"]["try_without_cookies"] is False


def test_unknown_section_rejected(tmp_path):
    with pytest.raises(settings.ConfigError, match="unknown section"):
        settings.load(write(tmp_path, "youtub: {}\n"))


def test_unknown_key_rejected(tmp_path):
    with pytest.raises(settings.ConfigError, match="cookie_browser"):
        settings.load(write(tmp_path, "downloads:\n  cookie_browser: chrome\n"))


def test_invalid_yaml_rejected(tmp_path):
    with pytest.raises(settings.ConfigError, match="not valid YAML"):
        settings.load(write(tmp_path, "downloads: [\n"))


def test_non_mapping_rejected(tmp_path):
    with pytest.raises(settings.ConfigError, match="mapping"):
        settings.load(write(tmp_path, "- a\n- b\n"))


def test_example_settings_are_valid():
    example = Path(__file__).resolve().parent.parent / "config" / "settings.example.yaml"
    loaded = settings.load(str(example))
    assert set(loaded["plex"]) >= {"server_url", "token", "library_section_id", "library_root"}
    assert {k: loaded[k] for k in settings.DEFAULTS} == settings.DEFAULTS


def test_configure_hands_each_module_its_section(tmp_path, monkeypatch):
    for module, name in [(sorter, "TARGET_PLAYLIST_ID"), (ytdlp_download, "COOKIES_FILE"),
                         (ytdlp_download, "COOKIES_BROWSER"), (ytdlp_download, "TRY_WITHOUT_COOKIES"),
                         (library_list, "DEFAULT_CONVERT_DIR"), (alerts, "SERVER"), (alerts, "TOPIC"),
                         (alerts, "TOKEN"), (alerts, "ENABLED"), (alerts, "SEND_SUCCESS")]:
        monkeypatch.setattr(module, name, getattr(module, name))  # restored after the test
    cli.configure(write(tmp_path, (
        "youtube: {target_playlist_id: PLabc}\n"
        "downloads: {cookies_file: cookies/x.txt, cookies_browser: chrome, try_without_cookies: true,"
        " convert_dir: 'D:/Convert'}\n"
        "alerts: {server: 'https://ntfy.example', topic: lab, token: tk, enabled: false, send_success: false}\n"
    )))
    assert sorter.TARGET_PLAYLIST_ID == "PLabc"
    assert ytdlp_download.COOKIES_FILE == str(paths.ROOT / "cookies" / "x.txt")
    assert ytdlp_download.COOKIES_BROWSER == "chrome" and ytdlp_download.TRY_WITHOUT_COOKIES is True
    assert library_list.DEFAULT_CONVERT_DIR == "D:/Convert"
    assert (alerts.SERVER, alerts.TOPIC, alerts.TOKEN) == ("https://ntfy.example", "lab", "tk")
    assert alerts.ENABLED is False and alerts.SEND_SUCCESS is False


@pytest.fixture
def ntfy(monkeypatch):
    """Alerts pointed at a fake server; returns the list of requests that were sent."""
    sent = []

    class Response:
        def close(self):
            pass

    monkeypatch.setattr(alerts, "SERVER", "https://ntfy.example/")
    monkeypatch.setattr(alerts, "TOPIC", "lab")
    monkeypatch.setattr(alerts, "TOKEN", None)
    monkeypatch.setattr(alerts, "ENABLED", True)
    monkeypatch.setattr(alerts, "SEND_SUCCESS", True)
    monkeypatch.setattr(alerts.urllib.request, "urlopen", lambda req, timeout: sent.append(req) or Response())
    return sent


def test_notify_posts_to_topic(ntfy):
    alerts.notify("Error", "boom", "YouTube Sorter")
    (req,) = ntfy
    assert req.full_url == "https://ntfy.example/lab" and req.get_method() == "POST"
    assert req.data == b"boom"
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers["title"] == "YouTube Sorter: Error"
    assert headers["priority"] == "4" and headers["tags"] == "rotating_light"
    assert headers["user-agent"] == alerts.USER_AGENT
    assert "authorization" not in headers


def test_notify_sends_token(ntfy, monkeypatch):
    monkeypatch.setattr(alerts, "TOKEN", "secret")
    alerts.notify("Success", "done", "P")
    headers = {k.lower(): v for k, v in ntfy[0].header_items()}
    assert headers["authorization"] == "Bearer secret"
    assert headers["priority"] == "2" and headers["tags"] == "white_check_mark"


def test_unknown_type_is_sent_as_info(ntfy):
    alerts.notify("Odd", "x", "P")
    assert dict(ntfy[0].header_items())["Tags"] == "information_source"


def test_success_can_be_muted(ntfy, monkeypatch):
    monkeypatch.setattr(alerts, "SEND_SUCCESS", False)
    alerts.notify("Success", "done", "P")
    alerts.notify("Error", "boom", "P")
    assert [r.data for r in ntfy] == [b"boom"]


@pytest.mark.parametrize("setting, value", [("ENABLED", False), ("TOPIC", None)])
def test_alerts_off_print_instead(ntfy, monkeypatch, capsys, setting, value):
    monkeypatch.setattr(alerts, setting, value)
    alerts.notify("Error", "boom", "Prog")
    assert ntfy == []
    assert "Prog Error: boom" in capsys.readouterr().out


def test_send_failure_never_raises(monkeypatch, capsys):
    monkeypatch.setattr(alerts, "ENABLED", True)
    monkeypatch.setattr(alerts, "TOPIC", "lab")

    def down(req, timeout):
        raise OSError("connection refused")

    monkeypatch.setattr(alerts.urllib.request, "urlopen", down)
    alerts.notify("Error", "boom", "P")
    assert "ntfy alert not sent (connection refused)" in capsys.readouterr().out


# --- paths ------------------------------------------------------------------------------

def test_tests_run_against_a_throwaway_home():
    real_root = Path(__file__).resolve().parent.parent
    assert paths.ROOT != real_root


def test_resolve():
    assert paths.resolve("a/b.txt") == paths.ROOT / "a" / "b.txt"
    assert paths.resolve("x.json", paths.DATA) == paths.DATA / "x.json"
    absolute = Path("C:/abs/file.txt")
    assert paths.resolve(absolute) == absolute


def test_state_files_live_under_data():
    from media_manager.plex import state
    from media_manager.youtube import archive
    assert Path(state._resolve(state.DEFAULT_PATH)) == paths.DATA / "plex_library.json"
    assert Path(archive._resolve(archive.DEFAULT_PATH)) == paths.DATA / "archive.json"
