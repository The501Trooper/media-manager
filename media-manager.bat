@echo off
REM Wrapper for Task Scheduler and the console. Usage: media-manager.bat sort --plex
REM --log writes all output (including tracebacks and yt-dlp/ffmpeg output) to logs\<command>-<date>-<time>.log
REM because a scheduled run has no console and Task Scheduler only records the exit code.
REM media-manager's own output is also shown in the console; yt-dlp/ffmpeg output goes only to the log.
pushd "%~dp0"
python -m media_manager --log %*
set RC=%ERRORLEVEL%
popd
exit /b %RC%
