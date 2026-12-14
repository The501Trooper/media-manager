# Migrating from the old scripts

media-manager replaced a set of older scripts (youtube-sorter, a yt-dlp `Download.ps1`, podcast-downloader, floatplane-downloader and an ffmpeg `convert.ps1`). These notes describe how that switch was made with `tools/cutover.ps1`. They are kept for reference: a new install does not need them.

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
