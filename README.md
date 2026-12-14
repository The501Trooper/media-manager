# media-manager

**One YAML file and one command for keeping a Plex server fed.** media-manager downloads your shows and podcasts, encodes the videos to HEVC, and files everything into Plex-ready folders. It keeps a separate download archive for each show, so nothing is downloaded or converted twice.

<p align="center">
  <img src="docs/images/convert.svg" alt="media-manager convert encoding four files into their show and season folders" width="900">
</p>

It started as five separate scripts on a Windows home server (a yt-dlp downloader, a podcast downloader, a YouTube playlist sorter, a Floatplane downloader and an ffmpeg converter) and replaces all of them with a single CLI and a single config file.

## Features

- **One config for everything.** Every show, podcast and channel lives in `media.yaml`. Settings are inherited from defaults, to the show's source, to its library, to the show itself.
- **Video downloads with yt-dlp.** YouTube, Dropout, Floatplane and anything else yt-dlp supports. It uses your browser's cookies first and falls back to a cookies file.
- **Convert as it downloads.** A background worker encodes each finished download while the next one is downloading.
- **HEVC encoding with hardware fallback.** It tries NVENC, Quick Sync, AMF and x265 in your preferred order, tests each one before use, and retries a failed file with the next encoder. A size guard keeps the original when an encode wouldn't save space.
- **Plex-ready filing.** Files are matched to their show by name and moved to `Show {tvdb-…}/Season NN`. `E__` placeholders become the next free episode number. Anything it can't place goes to a review folder.
- **Podcasts.** RSS feeds are saved to `Show/Year/NN - Title.mp3` with tags and cover art. Private feed URLs stay in a secrets file and never appear in logs or alerts. Episodes can optionally be replaced with ad-free audio from matching local YouTube videos.
- **YouTube queue sorting.** Keeps a "watch later" playlist ordered by channel priority, and can mirror it into a Plex YouTube library with NFOs and artwork.
- **Built to run unattended.** `run` performs every step on a schedule, with locks so runs never overlap and a time budget so a long encode never delays the next run. It sends one [ntfy](https://ntfy.sh) alert per failing step and nothing when all is well.
- **Safe by default.** Every command has a `--print` preview. Nothing is ever overwritten, and encodes are written to a temporary name and renamed only once they succeed.

## How it works

```mermaid
flowchart LR
    subgraph sources [Sources]
        YT[YouTube / Dropout /<br>Floatplane]
        RSS[Podcast RSS]
        Drop[Files dropped in<br>a to-do folder]
    end
    Enc{"Encode to HEVC<br>nvenc · qsv · amf · x265"}
    Stage[Staging folder]
    Lib["Plex library<br>Show {tvdb-…}/Season NN"]
    Done[Done / review folder]
    Pod["Podcasts<br>Show/Year/NN - Title.mp3"]
    Archive[(Per-show archives)]
    YT -->|"download (yt-dlp)"| Stage
    Stage -->|background worker| Enc
    Drop -->|convert| Enc
    Enc --> Lib
    Enc -.->|no matching show| Done
    RSS -->|podcasts| Pod
    Lib --> Archive
    Pod --> Archive
```

Each show has an archive file at `data/archives/<library>/<show>.txt`. Downloads and conversions both check it, so a file that has already been handled is skipped, or deleted if it turns up in a to-do folder again.

## Screenshots

**Preview before touching anything.** Every command has `--print`:

<img src="docs/images/convert-print.svg" alt="convert --print showing one archived file to delete and four files to encode into their season folders" width="900">

**Check what's configured:**

<img src="docs/images/shows.svg" alt="media-manager shows listing video and audio shows with their downloader, season mode and encoder" width="640">

## Requirements

- **Windows 10 or 11.** Scheduling uses Task Scheduler, and the launcher is a `.bat` file. The core download and convert code is plain Python.
- **Python 3.10+**
- **[ffmpeg](https://ffmpeg.org/) and ffprobe** on your `PATH`
- **[yt-dlp](https://github.com/yt-dlp/yt-dlp)**, installed with the Python dependencies. `media-manager update` keeps it current.
- Optional:
  - a Plex server, for the YouTube library sync;
  - a Google Cloud OAuth client with the YouTube Data API enabled, for playlist sorting;
  - an ntfy topic, for alerts.

## Quick start

```bat
git clone https://github.com/The501Trooper/media-manager.git
cd media-manager
pip install -e .

copy media.example.yaml media.yaml
copy config\settings.example.yaml config\settings.yaml
```

1. **Describe your shows** in `media.yaml`. [`media.example.yaml`](media.example.yaml) explains every key. A minimal show looks like this:

   ```yaml
   video:
     TV Shows:
       path: D:/Media/TV
       source: youtube
       shows:
         - name: Kitchen Science (2021)
           url: https://www.youtube.com/@KitchenScience/videos
           match: [Kitchen Science]     # file-name prefixes that belong to this show
   ```

2. **Check the config:** `media-manager shows`
3. **Create the archives:** `media-manager migrate-archives`. `convert` and `download` refuse to start until `data/archives/_other.txt` exists.
4. **Preview a run:** `media-manager run --print`
5. **Run it:** `media-manager run`. To run it on a schedule, point Task Scheduler at `media-manager.bat run`, which writes each run to `logs/`.

Private values such as feed URLs with tokens go in `config/secrets.yaml` and are referenced as `url: !secret my_feed`.

## Commands

| Command | What it does |
|---|---|
| `run [--print]` | Everything, in order: `update`, `sort --plex`, `podcasts`, `download`, `convert`. Alerts only on errors. |
| `download [--print]` | Download every enabled video show and convert each file as it arrives |
| `convert [--print]` | Encode the to-do folders to HEVC and file each video into its show and season |
| `podcasts [--print]` | Download new podcast episodes and audio shows, tagged and numbered |
| `sort [--plex]` | Sort the YouTube watch-queue playlist; `--plex` mirrors it into a Plex library |
| `library [FILE]` | Download a list of videos, playlists or channels into the Plex YouTube library |
| `shows` | List the shows in `media.yaml` with their downloader, season mode and encoder |
| `bench FILE` | Time each encoder on a clip of FILE and score it with VMAF, to choose this PC's encoder |
| `convert --helper` | Let a second PC take encodes from the main machine's queue over the network |
| `update` | Upgrade yt-dlp and friends |
| `auth` | Sign in to the YouTube Data API (interactive) |

Add `--only "<show>"`, `--library <name>` or `--type video|audio` to narrow most commands, and `--log` to write output to `logs/`. `media-manager <command> --help` lists every option.

## Documentation

- **[Reference](docs/reference.md):** every command, setting, folder, exit code and alert in detail
- **[`media.example.yaml`](media.example.yaml):** the annotated show config
- **[`config/settings.example.yaml`](config/settings.example.yaml):** Plex, YouTube, download and alert settings
- **[Migration notes](docs/migration.md):** how the original scripts were cut over (historical)

## Development

```bat
pip install -e .[test]
python -m pytest
```

The tests run against a throwaway project folder, so they never touch your real config, archives or media.

## License

[MIT](LICENSE)
