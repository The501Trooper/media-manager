"""config/settings.yaml: the app's settings, one section per area.

Every section is optional except "plex" (needed only by the Plex stage and the library
command). Missing keys fall back to DEFAULTS; unknown keys are an error so typos are caught.
"""
import yaml

from . import paths

DEFAULTS = {
    "youtube": {
        "target_playlist_id": "YOUR_PLAYLIST_ID",
    },
    "downloads": {
        "cookies_file": "cookies/youtube-library.txt",
        "cookies_browser": "firefox",
        "try_without_cookies": False,
        "convert_dir": "P:/Videos/Convert/To-Do",
    },
    "alerts": {
        "server": "https://ntfy.sh",
        "topic": None,          # no topic = alerts are printed, not sent
        "token": None,
        "enabled": True,
        "send_success": True,   # false: only Error/Warning/Info alerts are sent
    },
}
# The plex section is validated by plex.sync.load_config, which owns its keys and defaults.
FREE_SECTIONS = {"plex"}


class ConfigError(Exception):
    pass


def load(path=None):
    """Return {section: {key: value}} with defaults filled in."""
    path = paths.resolve(path or paths.SETTINGS)
    data = {}
    if path.exists():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as e:
            raise ConfigError(f"{path.name} is not valid YAML: {e}") from e
        if not isinstance(data, dict):
            raise ConfigError(f"{path.name} must be a mapping of sections")
    unknown = set(data) - set(DEFAULTS) - FREE_SECTIONS
    if unknown:
        raise ConfigError(f"{path.name}: unknown section(s) {', '.join(sorted(unknown))}")

    result = {}
    for section, defaults in DEFAULTS.items():
        values = data.get(section) or {}
        bad = set(values) - set(defaults)
        if bad:
            raise ConfigError(f"{path.name}: unknown setting(s) in {section}: {', '.join(sorted(bad))}")
        result[section] = {**defaults, **values}
    for section in FREE_SECTIONS:
        result[section] = data.get(section)
    return result
