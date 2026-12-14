"""Kodi-style NFO files read by the Plex NFO agent."""
import os
import re
import xml.etree.ElementTree as ET

DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _add(parent, tag, text, attrib=None):
    if text is None or text == "":
        return
    element = ET.SubElement(parent, tag, attrib or {})
    element.text = INVALID_XML_CHARS.sub("", str(text))


def _render(root):
    ET.indent(root, space="  ")
    return DECLARATION + ET.tostring(root, encoding="unicode") + "\n"


def runtime_minutes(duration):
    if not duration:
        return None
    return max(1, round(duration / 60))


def episode_nfo(*, title, channel, season, episode, upload_date, description, duration, video_id):
    root = ET.Element("episodedetails")
    _add(root, "title", title)
    _add(root, "showtitle", channel)
    _add(root, "season", season)
    _add(root, "episode", episode)
    _add(root, "aired", upload_date)
    _add(root, "premiered", upload_date)
    _add(root, "plot", description)
    _add(root, "runtime", runtime_minutes(duration))
    _add(root, "studio", channel)
    _add(root, "uniqueid", video_id, {"type": "youtube", "default": "true"})
    return _render(root)


def tvshow_nfo(*, channel, description, channel_id):
    root = ET.Element("tvshow")
    _add(root, "title", channel)
    _add(root, "plot", description)
    _add(root, "studio", channel)
    _add(root, "uniqueid", channel_id, {"type": "youtube", "default": "true"})
    return _render(root)


def read_uniqueid(path):
    """The <uniqueid> already recorded in an NFO file, or None.

    The Plex NFO agent derives a show's identity from this value, so an existing one
    must be reused: changing it makes Plex create a second show for the same folder.
    """
    if not os.path.exists(path):
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return None
    element = root.find("uniqueid")
    return element.text if element is not None else None


def write_nfo(path, content):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
