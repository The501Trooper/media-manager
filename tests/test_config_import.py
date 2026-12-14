import json

import pytest
import yaml

from media_manager import paths, shows
from media_manager.migrate import config_import as ci

# Excerpts of the real P:/Code/yt-dlp/Download.ps1 (shortened; same shapes).
DOWNLOAD_PS1 = """Set-Location -Path "P:\\Code\\yt-dlp"
yt-dlp -U

# BATCH ---------------------------------------------------------------

#yt-dlp --write-subs --sub-langs "en" --embed-thumbnail --embed-metadata --referer "https://www.youtube.com/" -f 'bestvideo[height<=1080]+bestaudio' --cookies ./cookies/cookies.txt --download-archive archives/TmpArchive.txt -o "M:/To-Do/%(title)s.%(ext)s" -a BatchVideos.txt
yt-dlp --embed-thumbnail --embed-metadata -f 'bestvideo[height<=1080]+bestaudio' --download-archive archives/TmpArchive.txt -o "M:/To-Do/%(title)s.%(ext)s" -a BatchVideos.txt

# YOUTUBE -------------------------------------------------------------

#Channel Super Fun
yt-dlp --embed-thumbnail --embed-metadata --referer "https://www.youtube.com/" --break-on-existing -f 'bestvideo[height>=720]+bestaudio' --cookies ./cookies/cookies.txt --download-archive archives/ChannelSuperFunArchive.txt -o "P:/Videos/Convert/To-Do/Channel Super Fun (2014) - S%(upload_date>%Y)sE - %(title)s.%(ext)s" https://www.youtube.com/@ChannelSuperFun/videos

#Taskmaster
yt-dlp --embed-thumbnail --embed-metadata --referer "https://www.youtube.com/" -f 'bestvideo[height>=720]+bestaudio' --cookies ./cookies/cookies.txt --download-archive archives/TaskmasterArchive.txt -o "P:/Videos/Convert/To-Do/Taskmaster (2015) - S22E - %(title)s.%(ext)s" https://www.youtube.com/playlist?list=PLx

# DROPOUT -------------------------------------------------------------

#Game Changer
yt-dlp --write-subs --sub-langs "en" --embed-thumbnail --embed-metadata --referer "https://watch.dropout.tv/" --cookies ./cookies/cookies-dropout.txt -f 'bestvideo[height<=720]+bestaudio' --download-archive archives/DropoutArchive.txt -o "P:/Videos/Convert/To-Do/Game Changer (2019) - S08E%(playlist_index)02d - %(title)s.%(ext)s" https://watch.dropout.tv/game-changer/season:9

#Play It By Ear
yt-dlp --write-subs --sub-langs "en" --embed-thumbnail --embed-metadata --referer "https://watch.dropout.tv/" --cookies ./cookies/cookies-dropout.txt -f 'bestvideo[height<=720]+bestaudio' --download-archive archives/DropoutArchive.txt -o "P:/Videos/Convert/To-Do/Play It By Ear (2022)  - S03E%(playlist_index)02d - %(title)s.%(ext)s" https://watch.dropout.tv/play-it-by-ear/season:3

#Very Important People
yt-dlp --write-subs --sub-langs "en" --embed-thumbnail --embed-metadata --referer "https://watch.dropout.tv/" --cookies ./cookies/cookies-dropout.txt -f 'bestvideo[height<=720]+bestaudio' --download-archive archives/DropoutArchive.txt -o "P:/Videos/Convert/To-Do/Very Important People (2023) - S03E%(playlist_index)02d - %(title)s.%(ext)s" https://watch.dropout.tv/very-important-people/season:3

#Dimension 20 Podcast (Cover Art: https://watch.dropout.tv/dimension-20-new)
yt-dlp --embed-thumbnail --referer "https://watch.dropout.tv/" --cookies ./cookies/cookies-dropout.txt -f 'ba' -x --audio-format mp3 --download-archive archives/DropoutArchive.txt -o "M:/Extra/podcast-downloader/Dimension 20/%(playlist_index)02d - Toylight - %(title)s.%(ext)s" https://watch.dropout.tv/dimension-20-audio-only/season:29;

#Dropout Presents
yt-dlp --write-subs --sub-langs "en" --embed-thumbnail --embed-metadata --referer "https://watch.dropout.tv/" --cookies ./cookies/cookies-dropout.txt -f 'bestvideo[height<=720]+bestaudio' --download-archive archives/DropoutArchive.txt -o "P:/Videos/Convert/To-Do/Dropout Presents (2024) - S02E04 - %(title)s.%(ext)s" https://watch.dropout.tv/a/videos/one
yt-dlp --write-subs --sub-langs "en" --embed-thumbnail --embed-metadata --referer "https://watch.dropout.tv/" --cookies ./cookies/cookies-dropout.txt -f 'bestvideo[height<=720]+bestaudio' --download-archive archives/DropoutArchive.txt -o "P:/Videos/Convert/To-Do/Dropout Presents (2024) - S00E13 - %(title)s.%(ext)s" https://watch.dropout.tv/a/videos/two


# MUSIC ---------------------------------------------------------------
#yt-dlp --embed-metadata --referer "https://www.youtube.com/" --cookies ./cookies/cookies.txt --verbose -f "bestaudio" --extract-audio --download-archive archives/MusicArchive.txt -o "M:/To-Do/Music {}/%(artist)s/%(album)s/%(title)s.%(ext)s" https://music.youtube.com/playlist?list=PLa #CD Playlist
#yt-dlp --embed-metadata --referer "https://www.youtube.com/" --cookies-from-browser chrome --verbose -f "bestaudio" --extract-audio --download-archive archives/MusicArchive.txt -o "M:/To-Do/Music {}/%(artist)s/%(album)s/%(title)s.%(ext)s" https://music.youtube.com/playlist?list=PLa #CD Playlist (Explicit)
#yt-dlp --embed-metadata --referer "https://www.youtube.com/" --cookies ./cookies/cookies.txt --verbose -f "bestaudio" --extract-audio --download-archive archives/MusicLofiHipHipArchive.txt -o "M:/To-Do/Music {}/LoFi Girl/Lofi Hip Hop - Beats To Relax/%(playlist_index)s - %(title)s.%(ext)s" https://music.youtube.com/playlist?list=PLb #Lofi - Lofi Hip Hop
"""

VIDEOS_TXT = """https://www.youtube.com/playlist?list=PLtoget #To-Get Playlist
https://www.youtube.com/@distractible/videos #Distractible
https://www.youtube.com/playlist?list=PLltt1 #LTT - AMD Ultimate Tech Upgrade
https://www.youtube.com/playlist?list=PLltt2 #LTT - Tech House
https://www.youtube.com/playlist?list=PLvldl1 #Viva La Dirt League - Bored
https://www.youtube.com/playlist?list=PLvldl2 #Viva La Dirt League - Epic NPC Man
"""

RSS_FEEDS = """#Distractible
https://feeds.example.com/distractible

# WAN Show
https://feeds.example.com/wan

#The Rest is Science
https://feeds.example.com/science

#Powerwash Pals
https://feeds.example.com/distractible

#Go My Favorite Sports Team
#https://feeds.example.com/gomfst

#TOO MANY TABS
https://www.patreon.com/rss/pearlmania500?auth=FAKE&show=1 | Too Many Tabs (Patreon)

#Naddpod Patreon
https://www.patreon.com/rss/naddpod?auth=FAKE&show=2

#Sleep With Me - Main Feed
https://feeds.supercast.com/feeds/FAKETOKEN | Sleep With Me (Plus)
"""

SHOWS_JSON = {
    "KeepSourceFolders": ["M:\\Extra\\Floatplane\\To-Do"],
    "Libraries": {"TV": {"Path": "M:\\TV Shows"}, "YouTube": {"Path": "M:\\YouTube"}},
    "Shows": [
        {"ShowTitle": "Floatplane Exclusive (2017) {tvdb-361316}", "ShowTitleShort": "Floatplane Exclusive (2017)",
         "CurrentSeason": "AUTO_YEAR", "ExcludeSubtitles": False, "Library": "TV"},
        {"ShowTitle": "Floatplane Exclusive (2017) {tvdb-361316}", "ShowTitleShort": "FP Exclusives",
         "CurrentSeason": "AUTO_YEAR", "ExcludeSubtitles": False, "Library": "TV"},
        {"ShowTitle": "The Angry Video Game Nerd (2004) {tvdb-85287}",
         "ShowTitleShort": "the angry video game nerd (2004)", "CurrentSeason": "18",
         "ExcludeSubtitles": True, "Library": "TV"},
        {"ShowTitle": "Very Important People (2023) {tvdb-440147}",
         "ShowTitleShort": "very important people (2023)", "CurrentSeason": "03",
         "ExcludeSubtitles": True, "Library": "TV"},
        {"ShowTitle": "Viva La Dirt League", "ShowTitleShort": "Viva La Dirt League",
         "CurrentSeason": "AUTO_YEAR", "ExcludeSubtitles": False, "Library": "YouTube"},
        {"ShowTitle": "Viva La Dirt League", "ShowTitleShort": "viva la dirt league",
         "CurrentSeason": "AUTO_YEAR", "ExcludeSubtitles": False, "Library": "YouTube"},
        {"ShowTitle": "Linus Tech Tips", "ShowTitleShort": "Linus Tech Tips",
         "CurrentSeason": "AUTO_YEAR", "ExcludeSubtitles": False, "Library": "YouTube"},
    ],
}


def job_for(jobs, needle):
    return next(j for j in jobs if needle in (j["output"] or ""))


# --- parse_download_ps1 ---------------------------------------------------------------------

def test_game_changer_line():
    jobs = ci.parse_download_ps1(DOWNLOAD_PS1)
    gc = job_for(jobs, "Game Changer")
    assert gc["url"] == "https://watch.dropout.tv/game-changer/season:9"
    assert gc["subs"] is True
    assert gc["sub_langs"] == "en"
    assert gc["archive"] == "archives/DropoutArchive.txt"
    assert gc["format"] == "bestvideo[height<=720]+bestaudio"
    assert gc["cookies"] == "./cookies/cookies-dropout.txt"
    assert gc["referer"] == "https://watch.dropout.tv/"
    assert gc["enabled"] is True
    assert gc["name"] == "Game Changer"


def test_dimension_20_podcast_line():
    pod = job_for(ci.parse_download_ps1(DOWNLOAD_PS1), "podcast-downloader")
    assert pod["audio_only"] is True
    assert pod["audio_format"] == "mp3"
    assert pod["url"] == "https://watch.dropout.tv/dimension-20-audio-only/season:29"  # trailing ; stripped
    assert pod["name"].startswith("Dimension 20 Podcast")


def test_commented_music_line_is_disabled_and_named_by_trailing_comment():
    jobs = ci.parse_download_ps1(DOWNLOAD_PS1)
    music = [j for j in jobs if j["section"] == "MUSIC"]
    assert [j["name"] for j in music] == ["CD Playlist", "CD Playlist (Explicit)", "Lofi - Lofi Hip Hop"]
    assert all(j["enabled"] is False for j in music)
    assert music[0]["url"] == "https://music.youtube.com/playlist?list=PLa"
    assert music[1]["extra_args"] == ["--cookies-from-browser", "chrome", "--verbose"]


def test_batch_line():
    jobs = ci.parse_download_ps1(DOWNLOAD_PS1)
    batch = [j for j in jobs if j["section"] == "BATCH"]
    assert [j["enabled"] for j in batch] == [False, True]
    assert batch[1]["batch_file"] == "BatchVideos.txt"
    assert batch[1]["url"] is None


def test_play_it_by_ear_double_space_preserved():
    pibe = job_for(ci.parse_download_ps1(DOWNLOAD_PS1), "Play It By Ear")
    assert "Play It By Ear (2022)  - S03E" in pibe["output"]


def test_lines_without_output_are_ignored():
    jobs = ci.parse_download_ps1(DOWNLOAD_PS1)
    assert all(j["output"] for j in jobs)
    assert len(jobs) == 13


# --- the whole import -----------------------------------------------------------------------

@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """Write fixture inputs, point the outputs at tmp_path, and return a runner."""
    inputs = tmp_path / "in"
    inputs.mkdir()
    (inputs / "Download.ps1").write_text(DOWNLOAD_PS1, encoding="utf-8")
    (inputs / "videos.txt").write_text(VIDEOS_TXT, encoding="utf-8")
    (inputs / "rss_feeds.txt").write_text(RSS_FEEDS, encoding="utf-8")
    (inputs / "shows.json").write_text(json.dumps(SHOWS_JSON), encoding="utf-8")
    podcasts = inputs / "Podcasts"
    for folder in ("Distractible", "The WAN Show", "The Rest Is Science", "Too Many Tabs (Patreon)", "Dimension 20"):
        (podcasts / folder).mkdir(parents=True)
    (podcasts / "Distractible" / "metadata_overrides.json").write_text(json.dumps({
        "artist": "Distractible", "genre": "Podcast",
        "youtube_replace": {"enabled": True, "min_minutes": 35}}), encoding="utf-8")
    out = tmp_path / "out"
    monkeypatch.setattr(paths, "MEDIA", out / "media.yaml")
    monkeypatch.setattr(paths, "CONFIG", out / "config")
    monkeypatch.setattr(paths, "SECRETS_FILE", out / "config" / "secrets.yaml")

    def go(*extra):
        argv = ["--download-ps1", str(inputs / "Download.ps1"), "--videos", str(inputs / "videos.txt"),
                "--feeds", str(inputs / "rss_feeds.txt"), "--shows-json", str(inputs / "shows.json"),
                "--podcasts-root", str(podcasts), *extra]
        code = ci.main(argv)
        return code, capsys.readouterr().out

    go.out = out
    go.podcasts = podcasts
    return go


def loaded(run):
    config = shows.load(paths.MEDIA)
    return {(s.library, s.name): s for s in config.shows}, config


def filename_of(show, i=0):
    """A URL's output template: its own, else the show's `filename` setting."""
    return show.urls[i]["filename"] or show.settings.get("filename")


def test_round_trip_loads(run):
    code, _ = run()
    assert code == 0
    by_key, config = loaded(run)
    libraries = {s.library for s in config.shows}
    assert libraries == {"TV Shows", "YouTube", "Other", "Podcasts", "Music"}
    gc = by_key[("TV Shows", "Game Changer (2019)")]
    assert (gc.source, gc.downloader, gc.season, gc.subs) == ("dropout", "ytdlp", "from_name", True)
    assert gc.settings["format"] == "bestvideo[height<=720]+bestaudio"
    assert gc.settings["cookies"] == "cookies/cookies-dropout.txt"
    assert filename_of(gc) == "Game Changer (2019) - S08E%(playlist_index)02d - %(title)s.%(ext)s"
    assert str(gc.library_path).replace("\\", "/") == "M:/TV Shows"
    assert config.encoders  # encoder section loads
    assert config.convert["keep_source_dirs"] == ["M:/Extra/Floatplane/To-Do"]
    text = paths.MEDIA.read_text(encoding="utf-8")
    assert text.startswith("# Generated on ")


def test_play_it_by_ear_name_collapsed_filename_kept(run):
    run()
    by_key, _ = loaded(run)
    pibe = by_key[("TV Shows", "Play It By Ear (2022)")]
    assert filename_of(pibe).startswith("Play It By Ear (2022)  - S03E")


def test_dropout_presents_is_one_show_with_two_urls(run):
    run()
    by_key, _ = loaded(run)
    dp = by_key[("TV Shows", "Dropout Presents (2024)")]
    assert [u["url"] for u in dp.urls] == ["https://watch.dropout.tv/a/videos/one", "https://watch.dropout.tv/a/videos/two"]
    assert dp.urls[1]["filename"].startswith("Dropout Presents (2024) - S00E13")


def test_dimension_20_audio_batch_and_music(run):
    run()
    by_key, _ = loaded(run)
    d20 = by_key[("Podcasts", "Dimension 20")]
    assert (d20.source, d20.media_type) == ("dropout", "audio")
    assert d20.settings["audio_only"] is True
    assert d20.settings["audio_format"] == "mp3"
    assert d20.settings["album"] == "Toylight"
    assert d20.settings["format"] == "ba"
    assert d20.subs is False
    assert filename_of(d20) == "%(playlist_index)02d - Toylight - %(title)s.%(ext)s"
    batch = by_key[("Other", "Batch")]
    assert batch.settings["batch_file"] == "lists/BatchVideos.txt"
    assert batch.convert is False
    assert batch.urls == ()
    assert batch.settings["format"] == "bestvideo[height<=1080]+bestaudio"
    music = [s for (lib, _), s in by_key.items() if lib == "Music"]
    assert {s.name for s in music} == {"CD Playlist", "CD Playlist (Explicit)", "Lofi - Lofi Hip Hop"}
    assert not any(s.enabled for s in music)
    lofi = by_key[("Music", "Lofi - Lofi Hip Hop")]
    assert filename_of(lofi) == "LoFi Girl/Lofi Hip Hop - Beats To Relax/%(playlist_index)s - %(title)s.%(ext)s"
    assert by_key[("Music", "CD Playlist (Explicit)")].settings["extra_args"] == [
        "--cookies-from-browser", "chrome", "--verbose"]


def test_source_settings_shared_and_overridden(run):
    run()
    raw = yaml.load(paths.MEDIA.read_text(encoding="utf-8"), Loader=shows._Loader)
    dropout = raw["sources"]["dropout"]
    assert dropout["referer"] == "https://watch.dropout.tv/"
    assert dropout["cookies"] == "cookies/cookies-dropout.txt"
    assert raw["sources"]["youtube_library"] == {"downloader": "youtube_library"}
    assert raw["sources"]["rss"] == {"downloader": "podcast"}
    assert raw["sources"]["manual"] == {"downloader": "none"}
    by_key, _ = loaded(run)
    csf = by_key[("TV Shows", "Channel Super Fun (2014)")]
    tm = by_key[("TV Shows", "Taskmaster (2015)")]
    assert csf.settings.get("break_on_existing") is True
    assert not tm.settings.get("break_on_existing")


def test_videos_txt_grouped_by_comment_prefix(run):
    run()
    by_key, _ = loaded(run)
    ltt = by_key[("YouTube", "LTT")]
    assert ltt.downloader == "youtube_library"
    assert ltt.season == "auto_year"
    assert [u["url"] for u in ltt.urls] == ["https://www.youtube.com/playlist?list=PLltt1",
                                            "https://www.youtube.com/playlist?list=PLltt2"]
    assert ("YouTube", "To-Get Playlist") in by_key
    assert ("YouTube", "Distractible") in by_key


def test_shows_json_merges(run):
    run()
    by_key, _ = loaded(run)
    fp = by_key[("TV Shows", "Floatplane Exclusive (2017)")]
    assert fp.folder == "Floatplane Exclusive (2017) {tvdb-361316}"
    assert fp.match == ("Floatplane Exclusive (2017)", "FP Exclusives")
    assert (fp.source, fp.downloader, fp.season, fp.subs) == ("manual", "none", "auto_year", True)
    avgn = by_key[("TV Shows", "The Angry Video Game Nerd (2004)")]
    assert avgn.season == 18 and avgn.subs is False
    # merged into the Download.ps1 show: keeps its season/source, gains folder
    vip = by_key[("TV Shows", "Very Important People (2023)")]
    assert (vip.source, vip.season, vip.folder) == ("dropout", "from_name", "Very Important People (2023) {tvdb-440147}")
    assert vip.match == ("Very Important People (2023)",)
    # two shows.json entries merge into the videos.txt show
    vldl = by_key[("YouTube", "Viva La Dirt League")]
    assert vldl.downloader == "youtube_library"
    assert len(vldl.urls) == 2
    assert vldl.match == ("Viva La Dirt League",)
    lt = by_key[("YouTube", "Linus Tech Tips")]
    assert lt.downloader == "none" and lt.season == "auto_year"


def test_feeds_resolution_metadata_and_secrets(run):
    code, out = run()
    assert code == 0
    by_key, _ = loaded(run)
    names = {name for lib, name in by_key if lib == "Podcasts"}
    assert names == {"Dimension 20", "Distractible", "WAN Show", "The Rest Is Science", "Powerwash Pals",
                     "Too Many Tabs (Patreon)", "Naddpod Patreon", "Sleep With Me (Plus)"}
    dist = by_key[("Podcasts", "Distractible")]
    assert dist.downloader == "podcast"
    assert dist.settings["metadata"] == {"artist": "Distractible", "genre": "Podcast"}
    assert dist.settings["youtube_replace"] == {"enabled": True, "min_minutes": 35}
    assert by_key[("Podcasts", "Powerwash Pals")].urls[0]["url"] == "https://feeds.example.com/distractible"
    # secrets: resolved through !secret, never written to media.yaml or printed
    tmt = by_key[("Podcasts", "Too Many Tabs (Patreon)")]
    assert "auth=FAKE" in tmt.urls[0]["url"]
    text = paths.MEDIA.read_text(encoding="utf-8")
    assert "auth=" not in text
    assert "!secret podcast_naddpod_patreon" in text
    assert "auth=" not in out
    secrets = yaml.safe_load(paths.SECRETS_FILE.read_text(encoding="utf-8"))
    assert set(secrets) == {"podcast_too_many_tabs_patreon", "podcast_naddpod_patreon",
                            "podcast_sleep_with_me_plus"}
    # a tokenised host without auth= is a secret too
    assert secrets["podcast_sleep_with_me_plus"] == "https://feeds.supercast.com/feeds/FAKETOKEN"
    assert "!secret podcast_sleep_with_me_plus" in text
    assert "supercast" not in text and "FAKETOKEN" not in out
    assert by_key[("Podcasts", "Sleep With Me (Plus)")].urls[0]["url"] == "https://feeds.supercast.com/feeds/FAKETOKEN"
    # unresolved folders are warned about and recorded as null
    migration = yaml.safe_load((paths.CONFIG / "migration.yaml").read_text(encoding="utf-8"))
    dirs = migration["podcast_dirs"]
    assert dirs["Podcasts/Distractible"] == (run.podcasts / "Distractible").as_posix()
    assert dirs["Podcasts/WAN Show"] is None
    assert dirs["Podcasts/Naddpod Patreon"] is None
    assert "WAN Show" in out and "Powerwash Pals" in out


@pytest.mark.parametrize("url, private", [
    ("https://feeds.supercast.com/feeds/FAKETOKEN", True),
    ("https://pocketbeacon.memberfulcontent.com/rss/1", True),
    ("https://www.patreon.com/rss/x?show=1", True),
    ("https://feeds.example.com/x?auth=FAKE", True),
    ("https://feeds.megaphone.fm/ABC", False),
    ("https://memberfulcontent.com.example.org/rss", False),
])
def test_private_feed_hosts(url, private):
    assert ci._is_private_feed(url) is private


def test_secrets_file_keeps_existing_keys(run):
    paths.SECRETS_FILE.parent.mkdir(parents=True)
    paths.SECRETS_FILE.write_text("other_key: keep-me\n", encoding="utf-8")
    run()
    secrets = yaml.safe_load(paths.SECRETS_FILE.read_text(encoding="utf-8"))
    assert secrets["other_key"] == "keep-me"
    assert "podcast_naddpod_patreon" in secrets


def test_migration_archives(run):
    run()
    migration = yaml.safe_load((paths.CONFIG / "migration.yaml").read_text(encoding="utf-8"))
    archives = migration["archives"]
    assert archives["TV Shows/Game Changer (2019)"] == ["P:/Code/yt-dlp/archives/DropoutArchive.txt"]
    assert archives["Other/Batch"] == ["P:/Code/yt-dlp/archives/TmpArchive.txt"]
    assert archives["Podcasts/Dimension 20"] == ["P:/Code/yt-dlp/archives/DropoutArchive.txt"]
    assert archives["Music/CD Playlist"] == ["P:/Code/yt-dlp/archives/MusicArchive.txt"]


def test_refuses_to_overwrite_without_force(run):
    paths.MEDIA.parent.mkdir(parents=True)
    paths.MEDIA.write_text("# mine\n", encoding="utf-8")
    code, out = run()
    assert code == 1
    assert paths.MEDIA.read_text(encoding="utf-8") == "# mine\n"
    assert "--force" in out
    code, _ = run("--force")
    assert code == 0
    assert shows.load(paths.MEDIA).shows
