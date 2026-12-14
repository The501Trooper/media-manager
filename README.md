# media-manager

One command-line app for everything the old **youtube-sorter** and **yt-dlp** projects did.

| Command | Replaces |
|---|---|
| `media-manager sort [--plex]` | `youtube-sorter.py [--plex]` |
| `media-manager library [FILE]` | `YouTubeDownloader/download_list.py` |
| `media-manager jobs [FILE]` | `Download.py` + `jobs.yaml` |
| `media-manager podcasts [--print]` | `podcast-downloader/podcast_downloader.py` |
| `media-manager update` / `auth` | yt-dlp upgrades / YouTube sign-in |

## Running it

There are three ways to run any command:

```bat
:: From this folder, no install needed (output goes to the console):
python -m media_manager sort

:: From anywhere, e.g. Task Scheduler (always writes to logs\<command>-<date>-<time>.log, newest 5 kept per command):
P:\Code\media-manager\media-manager.bat sort --plex

:: Once, from this folder:  pip install -e .   then from anywhere:
media-manager sort
```

The examples below use the short `media-manager` form. Run `media-manager --help` or `media-manager <command> --help` to see every option.

Options that work with every command:

| Option | Effect |
|---|---|
| `--log` | Write all output (including yt-dlp/ffmpeg and tracebacks) to its own file, `logs/<command>-<date>-<time>.log` (e.g. `logs/run-20261201-080000.log`); the newest 5 per command are kept. media-manager's own output (headers, summaries, tracebacks) is also shown in the console; yt-dlp/ffmpeg output goes only to the file. The old `logs/run.log` is no longer written and can be deleted once nothing writes to it. Goes before or after the command name. |
| `--settings FILE` | Use another settings file instead of `config/settings.yaml`. Goes before the command name. |

## Commands

### `sort [--plex]`: sort the YouTube queue playlist

Adds new uploads from subscribed channels in `config/priority.json` (copy `config/priority.example.json`) to the YouTube watch-queue playlist. Then it orders the playlist by channel priority (the order of `priority.json`), channel name and upload date, and removes duplicates. Members-only videos, premieres and live streams are skipped and checked again next run.

With `--plex` it then mirrors the playlist into the Plex YouTube library:
- downloads new videos into `Channel\Season YYYY`, with NFOs, thumbnails and channel art;
- labels videos that left the playlist `Recycle` and deletes them on the next run;
- keeps the "YouTube Queue" Plex playlist in the same order;
- repairs duplicate shows.

A Plex, network or disk problem never fails the sort.

```bat
media-manager sort                  :: sort only
media-manager sort --plex           :: sort, then sync the Plex library
media-manager --log sort --plex     :: what the scheduled task runs (via media-manager.bat)
```

For a small first test of the Plex stage, set `max_downloads_per_run: 1` in the `plex` section of `settings.yaml`.

### `library [FILE]`: download a list into the Plex library

Downloads every video in a text file into the Plex library, with the same names, NFOs and artwork as `sort --plex`. These videos are never synced, recycled or deleted. Each line can be:
- a video ID or video URL;
- a playlist URL;
- a channel URL (`@name`, optionally with `/videos`, `/shorts` or `/streams`).

Blank lines and lines starting with `#` are ignored. Videos already in `data/download_archive.txt` are skipped, so re-running a list picks up only what's new.

By default the video file goes to `downloads.convert_dir` (the converter's to-do folder) and the NFO and thumbnail go straight into the season folder.

```text
# lists/videos.txt
dQw4w9WgXcQ
https://www.youtube.com/watch?v=dQw4w9WgXcQ
https://www.youtube.com/playlist?list=PLxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
https://www.youtube.com/@techlinked/shorts
```

```bat
media-manager library                                 :: read lists\videos.txt
media-manager library D:\lists\docs.txt               :: another list
media-manager library --no-convert                    :: video files straight into the library
media-manager library --max-height 720                :: cap the resolution
media-manager library --root D:\Plex\YouTube --archive D:\Plex\youtube-archive.txt
media-manager library --convert-dir P:\Videos\Convert\Other
```

### `jobs [FILE]`: run the yt-dlp download jobs

Runs each enabled item in `config/jobs.yaml` with yt-dlp. Each item's settings are resolved in the order defaults → its `preset` → the item itself. `config/jobs.example.yaml` documents every setting; copy it to `config/jobs.yaml` to start.

First it upgrades yt-dlp (see `update`). It continues after a failed job, sends one alert listing the failures, and exits with code 1. A broken jobs file is caught before anything downloads.

```yaml
# config/jobs.yaml (excerpt)
items:
  - name: Game Changer
    preset: dropout
    url: "https://watch.dropout.tv/game-changer/season:9"
    filename: "Game Changer (2019) - S08E%(playlist_index)02d - %(title)s.%(ext)s"
```

```bat
media-manager jobs                                    :: every enabled job
media-manager jobs --no-update                        :: skip the yt-dlp upgrade first
media-manager jobs --only "Game Changer" Batch        :: just these (by name, any case, even if disabled)
media-manager jobs --print                            :: show each yt-dlp command, download nothing
media-manager jobs --print --only Taskmaster          :: check one job's command
media-manager jobs config\jobs.example.yaml           :: run another jobs file
```

`jobs` runs from the project folder, so relative paths in `jobs.yaml` are relative to it. That covers `cookies: "./cookies/cookies-dropout.txt"` and `batch_file: lists/BatchVideos.txt`. `archive: DropoutArchive.txt` names a file in `data/archives/`.

### `convert`: encode the to-do folders and file them

Replaces `P:\Code\ffmpeg\convert.ps1`. For every file in `convert.todo_dirs` (from `media.yaml`), in name order, one at a time:
- a video whose name starts with `<show> - ` (a video show's `match` prefix; the longest one wins; `audio` shows such as a podcast feed of the same channel are never matched) is encoded to HEVC into `<library>\<show folder>\Season NN`, with `E__` numbered after the episodes already there and dated names given `SYYYYEMMDDNN` codes;
- a video for no show is encoded into `convert.done_dir`, and a subtitle goes there unchanged;
- a file already in its show's archive (`data/archives/<library>/<show>.txt`, or `_other.txt`) is deleted, or left alone in a `keep_source_dirs` folder;
- a file another program still has open is skipped until the next run.

Each encode is written to `.converting-<name>` and renamed only when ffmpeg succeeds; then the original name is archived and the source deleted (kept, and copied rather than moved, for folders in `convert.keep_source_dirs`). Nothing is ever overwritten: if the destination exists, the file fails and stays where it is. Files that fail, or that could not be planned (e.g. a season folder that cannot be listed), are reported in one alert and the run exits with code 1. A missing or broken `media.yaml` sends a "Convert not run" alert and exits with code 2.

The archives must be seeded first: a real run refuses to start (alert, exit code 2) until `data/archives/_other.txt` exists, which `media-manager migrate-archives` always creates. Without the seeded archives every file converted by the old `convert.ps1` would be converted again.

Renaming a show in `media.yaml` also needs its archive renamed (`data/archives/<library>/<show>.txt`), or every file of that show still in a to-do folder is converted again.

Encoders are tried in the show's `encoders` order (unmatched files use `encoders.priority` for this computer). Each hardware encoder (nvenc, qsv, amf) is tested once per run with a one-second test pattern and skipped if it doesn't work; x265 is always the last resort. If an encoder fails on a file, the same file is retried with the next one.

Size guard: when the encode is larger than `convert.max_size_ratio` (0.85) of the source, it is thrown away and the original is filed under its clean name in its own container instead.

Already-small sources: before encoding a video, `ffprobe` reads its overall bitrate; below `convert.skip_below_kbps` (default 600; 0 = always encode) re-encoding is not worth it, so it prints `--- Already small (<n> kbps); filing the original` and files the original exactly like the size guard does. An unreadable or unknown bitrate is encoded as usual. `convert --print` shows these as `move ... (already small (<n> kbps))`.

Inside `run` only, the converting steps (`download`'s converter and `convert`) have a time budget: they start no new file after `convert.next_run_margin_minutes` (default 60) before the next start of the `\Tasks\Media Manager` task, read from Task Scheduler (`--- Convert: starting new files until <time> (next run <time> minus N min)`), so the file in progress can finish before the next run begins. When the next start is unknown (task missing or disabled), `convert.run_minutes` (default 120; 0 = no limit) from the start of the step is used instead. Once the budget is used up, `convert` prints `--- Convert: time budget reached; N file(s) left for the next run`; `download` leaves its unconverted files in its staging folder (and swept to-do files where they are) and the next run's `download` converts them first. The standalone `convert` and `download` commands are never limited.

The folders are worked through again until a pass does nothing (at most `convert.passes`). Then, whenever `done_dir` holds any file (from this run or an earlier one), `convert.organize_script` (HandbrakeSort.ps1) runs once.

```bat
media-manager convert                                 :: everything in convert.todo_dirs
media-manager convert --print                         :: show what each file would do; touch nothing
media-manager convert --only "Distractible Podcast"   :: just this show's files (others, and unmatched files, are left)
media-manager convert --library YouTube --type video
media-manager convert --dir P:\Videos\Convert\Other   :: these folders instead of todo_dirs (repeatable)
media-manager --log convert                           :: what a scheduled task runs
```

`--print` plans every file against the folders as they are now, so two `E__` files for the same season both show the same next number; a real run numbers them one after the other.

### Convert helper on another PC

`convert --helper` lets a second PC (HELPER-PC) encode files from MEDIA-PC's queue while MEDIA-PC carries on as usual. It is started by hand and runs the same code, `media.yaml`, archives and locks straight from MEDIA-PC's share, so nothing is copied. Before encoding a file it takes a claim on it (a lock file under `locks\claims`, which every converter honours), so the two PCs never work on the same file. Ctrl+C is safe: the claim frees itself when the process ends, and the source file stays where it was.

One-time setup on the helper PC:

```bat
net use P: \\MEDIA-PC\Share /persistent:yes
net use M: \\NAS\Media /persistent:yes
pip install -r \\MEDIA-PC\Share\Code\media-manager\requirements.txt
```

Also install Python 3.13 and an ffmpeg build with AMF and libx265 on PATH. AMF has not been benchmarked: run `media-manager.bat bench` on a few real files first to check its size and quality, and tune `encoders.amf` in `media.yaml` if its encodes come out larger than `convert.max_size_ratio` of the source (such an encode is thrown away and the original filed as is).

Then start it, with the drives mapped, from a console:

```bat
P:\Code\media-manager\media-manager.bat convert --helper
```

It refuses to start (exit code 2, no alert) when the archives are not seeded, when a folder it needs is not reachable from that PC (the to-do folders, the staging folder and the video libraries; it names the missing ones), or when no encoder in this PC's `encoders.priority` passes a one-second test encode. Otherwise it prints `--- Helper on <hostname>: encoding with <encoder>` and works through the to-do folders and the staging folder, newest names first.

It takes only video files whose episode number is already final, and only files planned into a library, claiming each one first. It leaves for MEDIA-PC: `E__` files (their number is assigned in order), subtitles, files for no show or without an episode number, files that go to `review_dir` or `done_dir`, files in `convert.keep_source_dirs`, and already-small files. A file that fails is reported and not retried in that run. The helper takes no `convert.lock`, sends no alerts, never runs the organizer and cannot be combined with `--print`, `--dir`, `--type`, `--library` or `--only`. It exits when nothing is left that it may take (code 1 if a file failed). MEDIA-PC's `run`, `download` and `convert` keep running normally meanwhile and skip any file the helper has claimed.

### `download`: download the video shows and convert them as they arrive

Replaces `P:\Code\yt-dlp\Download.ps1` and the YouTube library downloads. Every enabled `media_type: video` show whose downloader is `ytdlp` or `youtube_library` is downloaded in `media.yaml` order. Files land in `download.staging_dir` (not a convert to-do folder), and a background worker converts each finished file into its library while the next one downloads. Shows with `convert: false` (Batch) are downloaded straight into their library.

- Files left in the staging folder by an interrupted run (finished videos and subtitles only; not `_youtube/`, `.converting-*`, partial downloads such as `.part` or `.part-FragN`, yt-dlp's per-format pieces such as `.f137.mp4` or `.temp.mp4`, or thumbnails) are converted first on the next run, so a retry needs nothing special. A YouTube library video whose encode failed is retried into the same channel folder its NFO and thumbnail are already in.
- A run that is not narrowed (no `--type`, `--library`, `--only`) also queues the files already in `convert.todo_dirs`, at most `convert.sweep_limit` of them per run (default 20, oldest by modification time first; 0 = no sweep; it prints `--- To-Do sweep: N of M files queued (sweep_limit K)`), unless `convert` is running (it holds `locks/convert.lock`), in which case it says so and leaves them to it. Download's own worker still encodes in that case, so two encodes can run at once.
- A leftover from the YouTube library lists (a video in a to-do or staging folder whose NFO is already in its channel folder) is encoded back beside that NFO and recorded in the archive of the first `youtube_library` show (in `media.yaml` order) with that library path.
- Batch reads `lists/BatchVideos.txt` in this project (`Download.ps1` read `P:\Code\yt-dlp\BatchVideos.txt`), and the cookie files named in `media.yaml` must be in this project's `cookies/` folder.
- `download` does not update yt-dlp: run `media-manager update` first (the phase 5 `run` will do both).
- Needs the seeded archives (`migrate-archives`), like `convert`. Exit codes: 0 success, 1 a show or file failed, 2 bad config or unseeded archives, 130 Ctrl+C. Alerts use the title `Download`.
- A URL whose yt-dlp run ends non-zero only because of single-item errors (HTTP 403 Forbidden, no suitable extractor, format not available, video unavailable, members-only, premieres and live events not started) counts as a warning, not a failure: it prints `--- <show>: N item(s) skipped (unavailable or unsupported); not a failure`, adds `, N item warning(s)` to the summary line and Success alert, and never sets exit code 1 or sends an Error alert. Any other `ERROR:` line, a login hint, or a non-zero exit with no `ERROR:` line is still a failure. The browser-cookies attempt is still retried with the cookies file first; only the last attempt is judged. It is only a warning when that attempt also made progress (a file finished, or an item reported as already in the archive): errors on every item with no progress look like expired cookies and stay a failure with the re-export hint.

```
media-manager download --print                  :: show each command; download nothing
media-manager download                          :: everything
media-manager download --only "Game Changer (2019)"
media-manager download --no-convert             :: no conversion; files go straight to convert.todo_dirs[0]
```

#### Floatplane

Floatplane Exclusive is an ordinary yt-dlp show that needs a login. Export your floatplane.com cookies (Netscape format) to the file named in the show's `cookies:` setting; it must contain the `sails.sid` cookie for floatplane.com. A show with a `cookies:` setting tries your browser's cookies first (`--cookies-from-browser`, the browser from `downloads.cookies_browser`, default firefox) and, if yt-dlp fails, retries with the cookies file; set `cookies_from_browser: false` on a show, source or library to use only the file. If the browser's cookies cannot be read, the file is used straight away. `--print` shows the browser command plus a `(backup: --cookies <file>)` line. Before yt-dlp runs, `download` checks for that cookie in the browser or the file (it never prints cookie values) and fails just that show with a hint naming both when it is in neither. If yt-dlp itself reports a login problem, the failure says so; re-export the cookies.

To trial it beside float.exe without downloading anything, run `media-manager download --simulate --only "Floatplane Exclusive (2017)"`. It lists what would download and changes nothing.

The show is `enabled: false` until the cut-over. To cut over:

1. Stop float.exe.
2. Let `convert` drain `M:\Extra\Floatplane\To-Do`.
3. Run `media-manager migrate-archives`, so attachments float.exe added since the last run are archived.
4. Set `enabled: true` on the Floatplane show in `media.yaml`.

Warning: before any real run, switch off both the old "Download - Internet" scheduled task and the YouTube Sorter task's library-list download (it uses `data/download_archive.txt` and would place duplicates), or they download the same videos.

### `podcasts`: download the podcasts and audio shows

Replaces `P:\Code\podcast-downloader` (the "Download Podcasts" scheduled task, every 12 hours). Every enabled `media_type: audio` show whose downloader is `podcast` (RSS) or `ytdlp` (Dimension 20; Music is disabled) runs in `media.yaml` order. An RSS show downloads its new episodes to `<library>/<show>/<year>/<NN> - <title>.<ext>`, tags them and, when its `youtube_replace` setting is enabled, swaps recent episodes for ad-free audio from the matching local YouTube videos. Dimension 20 downloads with yt-dlp into `<download.staging_dir>/_audio/<show>` and each file is filed into `<show>/<album>/` and tagged.

- Same layout, tags and YouTube replacement rules as podcast_downloader.py V8, with two deliberate changes: duplicate cleanup only removes a file whose track number *and* title match another in the same year folder (same number with a different title is kept and warned about), and the cover art is embedded once (V8 added a second, empty picture frame).
- Per-show tag overrides now live in `media.yaml` (`metadata:` on the show) instead of `metadata_overrides.json`. Archives are the per-show files in `data/archives/` (one GUID per line); the old per-folder `archive.txt` is no longer written. Run `migrate-archives` first.
- Feed URLs can hold access tokens (keep them in `config/secrets.yaml` as `!secret`). They are never printed, logged or put in alerts: errors show `<feed url>`. `--print` shows no URLs at all.
- A feed that parses with a title and episodes is read even when the parser flagged a problem (e.g. an encoding complaint): it prints `--- <show>: feed reported <ExceptionClass>; reading it anyway` (class name only). A feed with no title or no episodes is still `could not read the feed`.
- A show that crashes is reported (traceback with the URL removed) and counted as a failure; the other shows still run.
- Exit codes: 0 success, 1 a show or file failed, 2 bad config or unseeded archives, 130 Ctrl+C. Alerts use the title `Podcasts` (Success only when something was downloaded or replaced).

```
media-manager podcasts --print                  :: what each show would do; no network, no URLs
media-manager podcasts
media-manager podcasts --only "Dimension 20"
```

A file already on disk is never overwritten: an episode whose file exists is recorded in the archive and skipped, and a Dimension 20 file whose destination already holds a file of the same size just has its staging copy deleted (a different size is a failure). So the first run after the switch-over is safe even though the old tasks kept downloading until then. Switch-over steps:

1. Turn off the "Download Podcasts" scheduled task.
2. Comment out the Dimension 20 Podcast line in `P:\Code\yt-dlp\Download.ps1` (or switch phase 2 over first).
3. Move anything in `M:\Extra\podcast-downloader\Dimension 20` into `<download.staging_dir>\_audio\Dimension 20`, so it is filed.
4. Run `media-manager migrate-archives` (it only adds lines).
5. Run `media-manager podcasts --print` and check it.
6. Do the first real `media-manager podcasts` run and watch it.

### `migrate-archives [--print]`: seed the per-show archives

Run once before the first real `convert`. Merges the old projects' archives (the yt-dlp archives listed in `config/migration.yaml`, the old library downloader's archive, each podcast folder's `archive.txt`, and `P:\Code\ffmpeg\archive.txt`) into `data/archives/<library>/<show>.txt`; ffmpeg's lines go to the video show they start with, else to `_other.txt`. A real run always creates `data/archives/_other.txt`, which `convert` checks for. Running it again adds nothing.

### `bench FILE`: choose the encoder for a computer

Cuts `--seconds` (default 60) from the middle of FILE into a temp folder (the source is only read), encodes the clip with each encoder in `--encoders` (default: every defined encoder, from `media.yaml` when it loads, else the built-ins), and scores each with VMAF. An encoder that fails (e.g. QSV on a machine without Intel graphics) shows its error and the rest still run.

```bat
media-manager bench "P:\Videos\Convert\To-Do\some episode.mp4" --seconds 30 --encoders x265 nvenc
```

Run on MEDIA-PC (Distractible Podcast, 1080p, 30 s clip; the old converter may have been using the CPU at the same time):

| encoder | speed (x realtime) | size % of source clip | VMAF |
|---|---|---|---|
| x265 (crf 26) | 2.8x | 63% | 91.63 |
| nvenc (cq 28) | 8.6x | 154% | 95.25 |

nvenc is faster but needs more than 140% of the source size to reach the quality x265 gets at about 65%, so it saves no space. Chosen `encoders.priority`:

| computer | priority |
|---|---|
| MEDIA-PC | `[x265]` |
| HELPER-PC | `[amf, x265]` (pending its own bench) |
| default | `[nvenc, qsv, amf, x265]` |

On MEDIA-PC's Pascal-generation GPU nvenc produced about 154% of the source size, so the `default` entry's nvenc-first order suits newer GPUs only; on older ones the size guard keeps the originals instead.

### `run [--print]`: everything, alerts only on errors

The scheduled job (every 6 hours once scheduled). It runs, in this order: `update`, `sort --plex`, `podcasts`, `download`, `convert`. The two steps that convert go last, so a big batch of new videos never holds up the playlist sort or the podcasts, and both stop starting new files shortly before the next scheduled run (see the time budget under `convert`), so one run never makes the next ones skip. Files dropped during the run are converted by the last step, which also runs HandbrakeSort. Each step is the existing command with default arguments, under that command's own lock (`jobs.lock`, `library.lock`, `download.lock`, `podcasts.lock`, `convert.lock`), taken without waiting and released as soon as the step ends. A step whose lock is held is skipped (`--- <step>: another run holds <lock>; skipped`), which is not a failure. `run` itself holds `run.lock`, so two runs never overlap.

The YouTube library lists use the yt-dlp Python package, which is loaded when the run starts, so an update made by the run's own `update` step reaches them on the next run. The other downloads start a fresh yt-dlp and get it immediately.

A step that crashes prints its traceback and counts as an error; the next step still runs.

Before the steps, `run` checks that each library folder of the enabled shows is reachable (for example `M:\` when the NAS is offline, or when the run is not in the same elevated window that mapped the drive). If any is not, it prints `--- Library drive unreachable: <roots> (missing: <folders>)` (each distinct folder is checked once; naming the folders shows a misspelled one on a live drive), runs only `update` (the other steps print `--- <step>: skipped, library drive unreachable`), sends one `Error` alert titled `Media Manager - Library drive` (`Unreachable: <roots> (missing: <folders>)`, then `NAS offline, or run from an elevated window? Only update ran.`) and exits 1. With `--print` it only warns.

The steps send no alerts of their own during `run`; they are collected. At the end, **each step with errors sends its own `Error` alert**, titled `Media Manager - <Step>` (`Update`, `Sort`, `Download`, `Podcasts`, `Convert`). A step has errors when it produced an Error alert, crashed (`Crashed: <error>`) or exited with 1 or 2 (`Exited with code N; see the newest logs\run-*.log` when it sent no alert of its own). The body is that step's messages, separated by a blank line, with each failed item on its own `• ` line, cut off with `… (+N more lines)` if long. Steps that went fine send nothing: there are no Success alerts from `run`, and item warnings and skipped steps (lock held) are only in the log. A run interrupted with Ctrl+C sends nothing.

Every multi-item Error alert (from `run` or a single command) lists one item per line: `2 download(s) failed:` then `• <show>: <reason>` lines.

Exit code: 130 on Ctrl+C (no alert), otherwise the highest step exit code (0, 1 or 2).

`run --print` previews only: no `update`, `sort --plex: skipped in --print` (sort has no preview), then `download --print`, `podcasts --print`, `convert --print`. No alerts, no step locks.

```bat
media-manager run --print
media-manager --log run
```

### `update`: upgrade the downloader

Upgrades pip, yt-dlp (both the pip package and `yt-dlp -U`), yt-dlp-ejs and pyyaml. `jobs` runs this first unless given `--no-update`.

```bat
media-manager update
```

### `auth`: sign in to the YouTube Data API

Opens a browser for Google sign-in and saves the credentials to `secrets/token.pickle`, using `secrets/client_secrets.json`. Run it once, and again whenever `sort` alerts "Need to sign in to YouTube API". It's interactive, so never schedule it.

```bat
media-manager auth
```

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. Also returned when another run already holds the lock (the run does nothing) and when `sort` has to stop for sign-in (that sends an alert). |
| 1 | At least one job (or `convert` file) failed, or an unexpected error happened (the traceback is printed or logged). |
| 2 | Bad settings or jobs file, missing or broken `media.yaml`, unseeded archives (`convert`), unknown `--only` name, or `library` without a library root. |
| 130 | Interrupted with Ctrl+C. |

## Folders

```
config/    settings.yaml (secret: holds the Plex token), settings.example.yaml,
           priority.json (sorter channels, in priority order; from priority.example.json), jobs.yaml (from jobs.example.yaml)
secrets/   client_secrets.json, token.pickle            (YouTube Data API)
cookies/   yt-dlp cookie files; youtube-library.txt is the one sort --plex and library use
data/      archive.json (videos the sorter has seen), plex_library.json (Plex library state),
           download_archive.txt (library command), archives/ (jobs' --download-archive files)
lists/     videos.txt (library), BatchVideos.txt (the "Batch" job)
logs/      <command>-<date>-<time>.log (newest 5 per command), emergency playlist backups
locks/     run locks: sort and library share library.lock; jobs/update use jobs.lock
```

All paths come from `media_manager/paths.py` and are relative to this folder, never to the current directory. In `jobs.yaml`, relative paths (cookies, batch files) are relative to this folder, and `archive:` names a file inside `data/archives/`.

## Settings (`config/settings.yaml`)

The settings have four sections:
- `youtube`: the target playlist.
- `plex`: exactly the old `plex_config.json`.
- `downloads`: library cookies, browser and convert folder.
- `alerts`: ntfy (see below).

Every key is documented in `settings.example.yaml`. Unknown keys are an error, so typos are caught.

## Alerts (ntfy)

Alerts are sent with [ntfy](https://ntfy.sh), either to ntfy.sh or to your own server:

```yaml
alerts:
  server: "https://ntfy.example.com"   # or https://ntfy.sh
  topic: homelab
  token: "<access token>"               # only for a protected topic; null otherwise
  enabled: true                         # false (or no topic) prints alerts instead of sending them
  send_success: true                    # false skips the "finished successfully" messages
```

Each alert is titled `<program>: <type>`. The program is `YouTube Sorter` for `sort` and `yt-dlp Jobs` for `jobs`.

| Type | Priority | Icon | Sent when |
|---|---|---|---|
| Error | 4 (high) | 🚨 | YouTube sign-in needed, Plex sync skipped or failed, YouTube blocking downloads, a video failing 3 runs in a row, jobs failing, broken jobs file |
| Success | 2 (low) | ✅ | Every finished `sort` run, with the Plex summary |

A notification that can't be sent is printed (and logged with `--log`). It never fails the run.

To try it, subscribe to the topic in the ntfy app, then send a test:

```bat
python -c "from media_manager import cli, alerts; cli.configure(); alerts.notify('Info', 'Test from media-manager', 'media-manager')"
```

## Code layout

```
media_manager/
  cli.py, paths.py, settings.py, alerts.py, lock.py
  youtube/   sorter.py, api.py (Data API), scan.py (flat yt-dlp scans), rules.py, archive.py, priority.py
  plex/      sync.py (the --plex stage), client.py, state.py, naming.py, nfo.py, playlist_plan.py, recycle.py
  download/  ytdlp.py (single-video downloads), library_list.py, jobs.py
```

## Tests

```
python -m pytest
```

Tests run against a throwaway project folder (`MEDIA_MANAGER_HOME`, set in `tests/conftest.py`), so they never touch the real settings, state or cookies.

## Cut-over

Do this at the end of the project, when `run` is ready to replace the five scheduled tasks in `\Tasks\` (`YouTube Sorter`, `Download - Internet`, `Download - Floatplane`, `Download Podcasts`, `Convert Videos`) with one task, `Media Manager`.

```
powershell -ExecutionPolicy Bypass -File tools\cutover.ps1 -WhatIf     # preview, changes nothing
powershell -ExecutionPolicy Bypass -File tools\cutover.ps1             # for real, in an elevated PowerShell
```

The script refuses to run without elevation (`-WhatIf` works without it) and stops before changing anything if a source state file or `media-manager.bat` is missing (or `data\` / `config\` do not exist). A missing old task is only a warning. It is safe to re-run: a state file is copied only when its destination is not newer than its source (the copy keeps the source's modified time, so anything media-manager wrote later is newer and is never overwritten by the frozen old copies); add `-ForceStateCopy` to copy anyway. After `-Revert` and some days of the old tasks, a new cut-over therefore copies their newer state automatically. It:

1. exports the five tasks' XML to `logs\cutover-<timestamp>\`, and records which of them were enabled in `task-states.json` there;
2. stops, then disables, the five tasks, and waits up to 60 s for them to end. Stopping a task does not always end its children, so it then lists any `ffmpeg.exe`, `yt-dlp*.exe`, `python.exe` or `float.exe` process whose command line mentions an old project (`P:\Code\ffmpeg`, `P:\Videos\Convert`, `P:\Code\yt-dlp`, `podcast-downloader`, `youtube-sorter`, `floatplane-downloader`; any `float.exe`). If there are any it prints each (PID, name, and an ffmpeg's output file) and stops before copying state: end them, delete any partial ffmpeg output, and re-run. (`-WhatIf` only warns);
3. copies `archive.json` and `plex_library.json` from `P:\Code\youtube-sorter` into `data\`, and `priority.json` into `config\` if it differs, after backing up each overwritten file to the same folder (skipped as described above). Each copied JSON file must parse, otherwise the backup is restored and a warning is shown;
4. runs `media-manager.bat migrate-archives` as you, not elevated, through a one-off task `\Tasks\Media Manager - Archives` (an elevated window does not see your mapped drives such as `M:`), waits for it (up to 30 minutes), then removes the task. If `Media Manager - Backlog` is already running (it holds `convert.lock`, which `migrate-archives` would then silently skip on) this step is skipped with a warning and a checklist item to run it later; if the wait times out, the Backlog is not started and the checklist says to run `media-manager.bat convert` yourself. A non-zero result or a timeout is shown as a warning at the end; its output is in the newest `logs\migrate-archives-*.log`;
5. registers `\Tasks\Media Manager` **disabled**: `media-manager.bat run`, daily from 00:00 every 6 hours, plus at logon after 15 minutes; runs only while you are signed in; one instance at a time; no time limit;
6. starts the To-Do backlog conversion, `media-manager.bat convert`, as you through `\Tasks\Media Manager - Backlog`, without waiting: roughly 2-4 days of x265 for about 133 GB. The standalone `convert` has no sweep limit or time budget, holds `convert.lock` (scheduled runs skip their own convert/sweep meanwhile) and files YouTube-list leftovers next to their `.nfo`. It runs in a console window in your session: leave it open, and disconnect RDP rather than log off (closing the window or logging off stops the encode). While it runs, downloads made by `run` are still encoded by download's own worker, so two x265 encodes can run at once (safe, slower). media-manager's own ffmpeg (`.converting-*` output) and `media_manager` python processes are not treated as old processes on a re-run. Watch the newest `logs\convert-*.log`; when it has finished, remove the helper task with `Unregister-ScheduledTask -TaskPath '\Tasks\' -TaskName 'Media Manager - Backlog' -Confirm:$false`, after which the Floatplane To-Do folder can be emptied. A re-run of the script leaves a running Backlog task alone (warning only). Add `-SkipBacklog` to not start it;
7. prints the checklist and the task's next run time.

Recommended sequence:

1. Normal window: set `enabled: true` on Floatplane Exclusive in `media.yaml`; move the files in `M:\Extra\podcast-downloader\Dimension 20` into `P:\Videos\Convert\Downloading\_audio\Dimension 20`; if `P:\Code\youtube-sorter\token.pickle` is newer than `secrets\token.pickle`, copy it over (or run `media-manager.bat auth`); run `media-manager.bat update`.
2. Elevated: `tools\cutover.ps1 -WhatIf`, then for real. End any old processes it lists and delete partial ffmpeg output.
3. Normal window: check the newest `logs\migrate-archives-*.log` for "not found" warnings from `migrate-archives` (run automatically by the script), then `python -m media_manager run --print`. The To-Do backlog is already converting in the `Media Manager - Backlog` task (a scheduled `run` alone only queues `convert.sweep_limit` to-do files per run and converts for at most `convert.run_minutes`); with `-SkipBacklog`, start `media-manager.bat convert` in its own console instead.
4. Run `media-manager.bat run` once by hand and watch the newest `logs\run-*.log` and the single `Media Manager` alert.
5. Elevated: enable the task: `Enable-ScheduledTask -TaskPath '\Tasks\' -TaskName 'Media Manager'`.

To undo: `powershell -ExecutionPolicy Bypass -File tools\cutover.ps1 -Revert` disables `Media Manager` and restores the five old tasks' enabled/disabled state from the newest `logs\cutover-*\task-states.json` (all five are enabled if there is none). It warns about any `media_manager` python or ffmpeg process still finishing, which the old tasks could collide with until it ends, and if `Media Manager - Backlog` is still running (stop it in Task Scheduler if the old Convert Videos should take over). State files are not copied back.

## Switching over from the old projects

The old folders (`P:\Code\youtube-sorter`, `P:\Code\yt-dlp`) were copied, not moved, and still work, but their state does not sync with this project: once you switch, run only media-manager. Follow the [Cut-over](#cut-over) section, which replaces the five old scheduled tasks and copies their newer state. When happy, archive or delete the old folders.

Not carried over: `Download.ps1`, `Test.ps1` and `podcast.ps1`, which are superseded by `jobs.yaml`, plus the youtube-dl README copy. They remain in `P:\Code\yt-dlp`.
