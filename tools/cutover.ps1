<#
.SYNOPSIS
    Cut the scheduled tasks over from the five old tasks to the single Media Manager task.

.DESCRIPTION
    Run this once, in an elevated PowerShell, at the end of the project.
    Preview first:   powershell -ExecutionPolicy Bypass -File tools\cutover.ps1 -WhatIf
    Then for real:   (elevated)  powershell -ExecutionPolicy Bypass -File tools\cutover.ps1

    Steps: export the old tasks' XML, stop and disable them, check no old process is still running,
    copy the YouTube Sorter state files (backing up what is overwritten), run migrate-archives
    as the signed-in user (via a one-off task, so the M: drive is visible) and wait for it,
    register \Tasks\Media Manager DISABLED, start the To-Do backlog conversion as the signed-in
    user (task "Media Manager - Backlog", not waited for), print the manual checklist (the last
    item enables the task).

    -Revert disables Media Manager and re-enables the five old tasks (state files are not copied back).
    -SkipBacklog does not start the backlog conversion.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [switch]$Revert,
    [switch]$ForceStateCopy,  # copy the old state files even over newer files
    [switch]$SkipBacklog      # do not start the backlog conversion (Media Manager - Backlog)
)

$ErrorActionPreference = 'Stop'

# ---- Paths and names -------------------------------------------------------
$ProjectDir   = 'P:\Code\media-manager'
$Bat          = Join-Path $ProjectDir 'media-manager.bat'
$LogsDir      = Join-Path $ProjectDir 'logs'
$OldSorterDir = 'P:\Code\youtube-sorter'
$TaskPath     = '\Tasks\'
$NewTaskName  = 'Media Manager'
$OldTaskNames = @('YouTube Sorter', 'Download - Internet', 'Download - Floatplane', 'Download Podcasts', 'Convert Videos')

# Source, destination, copy-only-if-different, must-parse-as-JSON
$StateFiles = @(
    @{ Src = Join-Path $OldSorterDir 'archive.json';      Dst = Join-Path $ProjectDir 'data\archive.json';      OnlyIfDifferent = $false; CheckJson = $true },
    @{ Src = Join-Path $OldSorterDir 'plex_library.json'; Dst = Join-Path $ProjectDir 'data\plex_library.json'; OnlyIfDifferent = $false; CheckJson = $true },
    @{ Src = Join-Path $OldSorterDir 'priority.json';     Dst = Join-Path $ProjectDir 'config\priority.json';   OnlyIfDifferent = $true;  CheckJson = $false }
)

# Command-line fragments that mark a process as belonging to the old projects.
$OldProcessNeedles = @('P:\Code\ffmpeg', 'P:\Videos\Convert', 'P:\Code\yt-dlp', 'podcast-downloader', 'youtube-sorter', 'floatplane-downloader')

function Fail([string]$Message) {
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

# ---- Elevation check (first) ----------------------------------------------
$identity  = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$isAdmin   = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    if ($WhatIfPreference) {
        Write-Warning 'Not elevated: previewing only. A real run needs an elevated PowerShell.'
    }
    else {
        Fail 'This script changes scheduled tasks: run this in an elevated PowerShell (Run as administrator).'
    }
}

function Get-TaskOrNull([string]$Name) {
    Get-ScheduledTask -TaskPath $TaskPath -TaskName $Name -ErrorAction SilentlyContinue
}

function Get-Sha256([string]$Path) {
    # Read-only; keep -WhatIf from turning the hash lookup into noise.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($Path))) }
    finally { $sha.Dispose() }
}

function Test-Contains([string]$Text, [string]$Needle) {
    $Text.IndexOf($Needle, [StringComparison]::OrdinalIgnoreCase) -ge 0
}

function Get-CandidateProcesses {
    # Read-only. Name filter first, command-line filtering is up to the caller.
    $WhatIfPreference = $false   # only stops the CIM module import from printing "What if" alias noise
    @(Get-CimInstance Win32_Process -Filter "Name = 'ffmpeg.exe' OR Name = 'python.exe' OR Name = 'float.exe' OR Name LIKE 'yt-dlp%.exe'")
}

function Get-LastArgument([string]$CommandLine) {
    if ($CommandLine -match '"([^"]+)"\s*$') { return $Matches[1] }
    $parts = @($CommandLine -split '\s+' | Where-Object { $_ })
    if ($parts.Count -gt 0) { return $parts[$parts.Count - 1] }
    return ''
}

function Get-OldProcesses {
    # ffmpeg.exe, yt-dlp*.exe, python.exe and float.exe processes that belong to the old projects.
    $found = @()
    foreach ($p in Get-CandidateProcesses) {
        $cmd = [string]$p.CommandLine
        # media-manager's own processes (e.g. the Backlog convert) are not old: it also reads P:\Videos\Convert.
        if ($p.Name -eq 'python.exe' -and (Test-Contains $cmd 'media_manager')) { continue }
        if ($p.Name -eq 'ffmpeg.exe' -and (Test-Contains (Split-Path (Get-LastArgument $cmd) -Leaf) '.converting-')) { continue }
        $hit = ($p.Name -eq 'float.exe')
        foreach ($needle in $OldProcessNeedles) {
            if (Test-Contains $cmd $needle) { $hit = $true }
        }
        if ($hit) { $found += $p }
    }
    $found
}

function Format-Process($p) {
    $text = "PID $($p.ProcessId)  $($p.Name)"
    if ($p.Name -eq 'ffmpeg.exe') { $text += "  output: $(Get-LastArgument ([string]$p.CommandLine))" }
    $text
}

function Invoke-AsUser {
    # Run media-manager.bat <Arguments> through a one-off task as the signed-in user (limited, interactive), so
    # it sees that user's mapped drives (M:) which this elevated window does not. Collects problems in $script:warnings.
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$Arguments,
        [switch]$Wait,
        [int]$TimeoutMinutes = 30
    )
    $taskName = "Media Manager - $Name"
    $existing = Get-TaskOrNull $taskName
    if ($existing -and $existing.State -eq 'Running') {
        $script:warnings += "$TaskPath$taskName is already running; left alone (it was not re-registered or restarted)."
        return
    }
    if (-not $PSCmdlet.ShouldProcess("$TaskPath$taskName", "Register and start as $($env:USERDOMAIN)\$($env:USERNAME) - media-manager.bat $Arguments")) { return }

    $action   = New-ScheduledTaskAction -Execute $Bat -Argument $Arguments -WorkingDirectory $ProjectDir
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
    $userPrincipal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskPath $TaskPath -TaskName $taskName -Action $action -Settings $settings `
        -Principal $userPrincipal -Description "media-manager $Arguments (started by cutover.ps1)" -Force | Out-Null
    Start-ScheduledTask -TaskPath $TaskPath -TaskName $taskName | Out-Null

    if (-not $Wait) {
        Write-Host "Started $TaskPath$taskName (media-manager.bat $Arguments). Watch the newest logs\$Arguments-*.log."
        Write-Host "  When it has finished, remove it:  Unregister-ScheduledTask -TaskPath '$TaskPath' -TaskName '$taskName' -Confirm:`$false"
        return
    }

    Write-Host "Waiting for $TaskPath$taskName (media-manager.bat $Arguments); output is in the newest logs\$Arguments-*.log ..."
    $deadline = (Get-Date).AddMinutes($TimeoutMinutes)
    $timedOut = $false
    while ($true) {
        Start-Sleep -Seconds 5
        $current = Get-TaskOrNull $taskName
        if (-not $current) {
            $script:warnings += "$TaskPath$taskName disappeared while waiting (removed by hand?); its result is unknown (check the newest logs\$Arguments-*.log)."
            return
        }
        $state = $current.State
        if ($state -ne 'Running' -and $state -ne 'Queued') { break }
        if ((Get-Date) -gt $deadline) { $timedOut = $true; break }
    }
    if ($timedOut) {
        $script:warnings += "$TaskPath$taskName was still running after $TimeoutMinutes minutes; left running (check the newest logs\$Arguments-*.log; remove it with Unregister-ScheduledTask when it ends)."
        return 'timeout'
    }
    $result = (Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $taskName).LastTaskResult
    if ($result -eq 0) { Write-Host "$taskName finished OK." }
    else { $script:warnings += "$taskName finished with result code $result (check the newest logs\$Arguments-*.log)." }
    Unregister-ScheduledTask -TaskPath $TaskPath -TaskName $taskName -Confirm:$false
}

# ---- Revert ----------------------------------------------------------------
if ($Revert) {
    # Restore the old tasks' enabled/disabled state from the newest cut-over backup, else enable all five.
    $wanted = @{}
    $stateFile = Get-ChildItem -LiteralPath $LogsDir -Directory -Filter 'cutover-*' -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending |
        ForEach-Object { Join-Path $_.FullName 'task-states.json' } |
        Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if ($stateFile) {
        Write-Host "Restoring the original task states from $stateFile"
        # No @(...) around the pipeline: on PowerShell 5.1 that wraps the array in one more array.
        $entries = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
        foreach ($e in $entries) { $wanted[$e.Name] = [bool]$e.Enabled }
    }
    else {
        Write-Host 'No task-states.json found in logs\cutover-*; enabling all five old tasks.'
    }

    if (Get-TaskOrNull $NewTaskName) {
        if ($PSCmdlet.ShouldProcess("$TaskPath$NewTaskName", 'Stop and disable')) {
            Stop-ScheduledTask -TaskPath $TaskPath -TaskName $NewTaskName -ErrorAction SilentlyContinue
            Disable-ScheduledTask -TaskPath $TaskPath -TaskName $NewTaskName | Out-Null
        }
    }
    else {
        Write-Warning "$TaskPath$NewTaskName does not exist; nothing to disable."
    }

    # Read-only: a stopped run may still be finishing a file (stopping the task does not end its children).
    $stillRunning = @()
    foreach ($p in Get-CandidateProcesses) {
        $cmd = [string]$p.CommandLine
        if ($p.Name -eq 'python.exe' -and (Test-Contains $cmd 'media_manager')) { $stillRunning += $p }
        elseif ($p.Name -eq 'ffmpeg.exe' -and ((Test-Contains $cmd 'P:\Videos\Convert\Downloading') -or (Test-Contains $cmd '.converting-'))) { $stillRunning += $p }
    }
    if ($stillRunning.Count -gt 0) {
        Write-Warning 'media-manager processes are still running and finishing their work; the re-enabled old tasks may collide with them until they end:'
        foreach ($p in $stillRunning) { Write-Warning ('  ' + (Format-Process $p)) }
    }

    $backlog = Get-TaskOrNull 'Media Manager - Backlog'
    if ($backlog -and $backlog.State -eq 'Running') {
        Write-Warning "$($TaskPath)Media Manager - Backlog is still running and will keep converting with media-manager; stop it in Task Scheduler if the old Convert Videos should take over."
    }

    foreach ($name in $OldTaskNames) {
        if (Get-TaskOrNull $name) {
            $enable = if ($wanted.ContainsKey($name)) { $wanted[$name] } else { $true }
            if ($enable) {
                if ($PSCmdlet.ShouldProcess("$TaskPath$name", 'Enable')) {
                    Enable-ScheduledTask -TaskPath $TaskPath -TaskName $name | Out-Null
                }
            }
            else {
                if ($PSCmdlet.ShouldProcess("$TaskPath$name", 'Disable (it was disabled before the cut-over)')) {
                    Disable-ScheduledTask -TaskPath $TaskPath -TaskName $name | Out-Null
                }
            }
        }
        else {
            Write-Warning "$TaskPath$name does not exist; cannot restore it."
        }
    }
    if ($WhatIfPreference) { Write-Host 'Preview only; nothing changed.' }
    else { Write-Host 'Reverted. State files were NOT copied back to the old projects.' }
    exit 0
}

# ---- Verify before any change ---------------------------------------------
$missing = @()
foreach ($f in $StateFiles) {
    if (-not (Test-Path -LiteralPath $f.Src)) { $missing += $f.Src }
}
if (-not (Test-Path -LiteralPath $Bat)) { $missing += $Bat }
if ($missing.Count -gt 0) {
    Fail ("Missing required file(s), nothing was changed:`n  " + ($missing -join "`n  "))
}
foreach ($d in @((Join-Path $ProjectDir 'data'), (Join-Path $ProjectDir 'config'))) {
    if (-not (Test-Path -LiteralPath $d -PathType Container)) { $missing += $d }
}
if ($missing.Count -gt 0) {
    Fail ("Missing folder(s), nothing was changed:`n  " + ($missing -join "`n  "))
}

$presentOld = @()
foreach ($name in $OldTaskNames) {
    if (Get-TaskOrNull $name) { $presentOld += $name }
    else { Write-Warning "$TaskPath$name does not exist (already removed?); skipping it." }
}

$stamp     = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupDir = Join-Path $LogsDir "cutover-$stamp"
$warnings  = @()

# ---- 1. Export the old tasks' XML -----------------------------------------
if ($PSCmdlet.ShouldProcess($backupDir, 'Create backup folder')) {
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
}
# Only the first record is the original state: on any later run the old tasks may already be disabled.
$earlierStates = Get-ChildItem -LiteralPath $LogsDir -Directory -Filter 'cutover-*' -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending |
    ForEach-Object { Join-Path $_.FullName 'task-states.json' } |
    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if ($earlierStates) {
    Write-Host "Keeping the original task states from $(Split-Path $earlierStates -Parent)"
}
elseif ($PSCmdlet.ShouldProcess("$backupDir\task-states.json", 'Record the old tasks enabled/disabled state')) {
    $states = @(foreach ($name in $presentOld) {
        [pscustomobject]@{ Name = $name; Enabled = [bool](Get-TaskOrNull $name).Settings.Enabled }
    })
    Set-Content -LiteralPath (Join-Path $backupDir 'task-states.json') -Value (ConvertTo-Json -InputObject $states) -Encoding ASCII
}
foreach ($name in $presentOld) {
    if ($PSCmdlet.ShouldProcess("$TaskPath$name", "Export XML to $backupDir")) {
        $xml  = Export-ScheduledTask -TaskPath $TaskPath -TaskName $name
        $file = Join-Path $backupDir (($name -replace '[\\/:*?"<>|]', '_') + '.xml')
        Set-Content -LiteralPath $file -Value $xml -Encoding Unicode
    }
}

# ---- 2. Stop then disable the old tasks -----------------------------------
foreach ($name in $presentOld) {
    if ($PSCmdlet.ShouldProcess("$TaskPath$name", 'Stop')) {
        Stop-ScheduledTask -TaskPath $TaskPath -TaskName $name -ErrorAction SilentlyContinue
    }
    if ($PSCmdlet.ShouldProcess("$TaskPath$name", 'Disable')) {
        Disable-ScheduledTask -TaskPath $TaskPath -TaskName $name | Out-Null
    }
}

# Wait for the stopped tasks to end (read-only checks).
if (-not $WhatIfPreference) {
    foreach ($name in $presentOld) {
        $tries = 0
        while ((Get-TaskOrNull $name).State -eq 'Running' -and $tries -lt 30) { Start-Sleep -Seconds 2; $tries++ }
        if ((Get-TaskOrNull $name).State -eq 'Running') { Write-Warning "$TaskPath$name is still running after 60 s." }
    }
}

# Stopping a task does not always end the processes it started: look for them (read-only).
$oldProcesses = @(Get-OldProcesses)
if ($oldProcesses.Count -gt 0) {
    $lines = @($oldProcesses | ForEach-Object { '  ' + (Format-Process $_) })
    if ($WhatIfPreference) {
        Write-Warning ("Old processes are running; a real run would stop here until they are ended:`n" + ($lines -join "`n"))
    }
    else {
        Fail ("Old processes are still running. The old tasks are already disabled; end these processes (Task Manager)," +
            " delete any partial ffmpeg output file listed, then re-run this script. State files were not copied.`n" + ($lines -join "`n"))
    }
}

# ---- 3. Copy the YouTube Sorter state files -------------------------------
# Copy-Item keeps the source's modified time, so anything media-manager wrote later is newer than its source.
foreach ($f in $StateFiles) {
    $dstExists = Test-Path -LiteralPath $f.Dst
    if (-not $ForceStateCopy) {
        if ($dstExists -and (Get-Item -LiteralPath $f.Dst).LastWriteTime -gt (Get-Item -LiteralPath $f.Src).LastWriteTime) {
            Write-Warning "$($f.Dst) is newer than its source; not copying (use -ForceStateCopy to override)."
            continue
        }
    }
    if ($f.OnlyIfDifferent -and $dstExists) {
        $same = (Get-Sha256 $f.Src) -eq (Get-Sha256 $f.Dst)
        if ($same) {
            Write-Host "Unchanged, not copied: $($f.Dst)"
            continue
        }
    }
    $backup = Join-Path $backupDir (Split-Path $f.Dst -Leaf)
    $backedUp = $false
    if ($dstExists) {
        if ($PSCmdlet.ShouldProcess($f.Dst, "Back up to $backupDir")) {
            Copy-Item -LiteralPath $f.Dst -Destination $backup -Force
            $backedUp = $true
        }
    }
    if ($PSCmdlet.ShouldProcess($f.Dst, "Copy from $($f.Src)")) {
        Copy-Item -LiteralPath $f.Src -Destination $f.Dst -Force
        if ($f.CheckJson) {
            try {
                Get-Content -LiteralPath $f.Dst -Raw | ConvertFrom-Json | Out-Null
            }
            catch {
                if ($backedUp) {
                    Copy-Item -LiteralPath $backup -Destination $f.Dst -Force
                    $warnings += "$($f.Src) did not parse as JSON ($($_.Exception.Message)); restored the previous $($f.Dst) from the backup."
                }
                else {
                    Remove-Item -LiteralPath $f.Dst -Force
                    $warnings += "$($f.Src) did not parse as JSON ($($_.Exception.Message)); removed the bad copy (there was no previous $($f.Dst))."
                }
            }
        }
    }
}

# ---- 4. migrate-archives ---------------------------------------------------
# Run as the signed-in user (a task), because an elevated window does not see the user's mapped drives (M:).
# migrate-archives and convert share convert.lock: with the Backlog running, migrate-archives would exit 0 without doing anything.
$archivesSkipped  = $false
$archivesTimedOut = $false
$runningBacklog = Get-TaskOrNull 'Media Manager - Backlog'
if ($runningBacklog -and $runningBacklog.State -eq 'Running') {
    $archivesSkipped = $true
    $warnings += "$($TaskPath)Media Manager - Backlog is running (it holds convert.lock): skipped migrate-archives."
}
else {
    $archivesResult = Invoke-AsUser -Name 'Archives' -Arguments 'migrate-archives' -Wait
    if ($archivesResult -eq 'timeout') { $archivesTimedOut = $true }
}

# ---- 5. Register the Media Manager task (disabled) ------------------------
if ($PSCmdlet.ShouldProcess("$TaskPath$NewTaskName", 'Register disabled (replaces an existing one)')) {
    $action = New-ScheduledTaskAction -Execute $Bat -Argument 'run' -WorkingDirectory $ProjectDir

    $daily = New-ScheduledTaskTrigger -Daily -At '00:00'
    $rep   = New-ScheduledTaskTrigger -Once -At '00:00' -RepetitionInterval (New-TimeSpan -Hours 6) -RepetitionDuration (New-TimeSpan -Days 1)
    $daily.Repetition = $rep.Repetition

    $logon       = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $logon.Delay = 'PT15M'

    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable `
        -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Disable
    $taskPrincipal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

    Register-ScheduledTask -TaskPath $TaskPath -TaskName $NewTaskName -Action $action -Trigger @($daily, $logon) `
        -Settings $settings -Principal $taskPrincipal -Description 'media-manager: update, sort, download, podcasts, convert' -Force | Out-Null
}

# ---- 6. Start the To-Do backlog conversion --------------------------------
# The standalone convert is unlimited, holds convert.lock (scheduled runs skip their own convert/sweep meanwhile)
# and files YouTube-list leftovers next to their .nfo. Not waited for: it takes days.
if ($SkipBacklog) {
    Write-Host 'Skipping the backlog conversion (-SkipBacklog).'
}
elseif ($archivesTimedOut) {
    $warnings += 'migrate-archives is still running (it holds convert.lock): not starting the backlog conversion.'
}
else {
    Invoke-AsUser -Name 'Backlog' -Arguments 'convert'
}

# ---- 7. Checklist and next run --------------------------------------------
$Checklist = @()
if ($archivesSkipped) {
    $Checklist += 'After the Backlog task finishes, run  media-manager.bat migrate-archives  in a normal window, then check the newest logs\migrate-archives-*.log for "not found" warnings.'
}
elseif ($archivesTimedOut) {
    $Checklist += 'When the Archives task ("Media Manager - Archives") has finished (check the newest logs\migrate-archives-*.log for "not found" warnings), remove it if it is still registered, then run  media-manager.bat convert  in a normal window to drain the To-Do folders.'
}
else {
    $Checklist += 'Check the newest logs\migrate-archives-*.log for "not found" warnings from migrate-archives.'
}
if ($SkipBacklog) {
    $Checklist += 'The backlog conversion was skipped: if the To-Do folders hold a large backlog, start  media-manager.bat convert  in its own console to drain it.'
}
elseif ($archivesTimedOut) {
    # covered by the item above
}
else {
    $Checklist += 'The Backlog task ("Media Manager - Backlog") is converting the To-Do folders: about 2-4 days of x265 for ~133 GB. It runs in a console window in your session: leave it open, and disconnect RDP rather than log off (closing the window or logging off stops the encode). While it runs, downloads made by  run  are still encoded by download''s own worker, so two x265 encodes may run at once (safe, slower). Watch the newest logs\convert-*.log. When it finishes, remove it:  Unregister-ScheduledTask -TaskPath ''\Tasks\'' -TaskName ''Media Manager - Backlog'' -Confirm:$false  (the Floatplane To-Do folder can then be emptied). A re-run of this script leaves a running Backlog task alone.'
}
$Checklist += @(
    'If P:\Code\youtube-sorter\token.pickle is newer than P:\Code\media-manager\secrets\token.pickle, copy it over (or run  media-manager.bat auth).',
    'Set "enabled: true" on Floatplane Exclusive in media.yaml.',
    'Move anything in M:\Extra\podcast-downloader\Dimension 20 into P:\Videos\Convert\Downloading\_audio\Dimension 20.',
    'Check the plan:  media-manager.bat run --print',
    'Run  media-manager.bat run  once by hand; watch the newest logs\run-*.log and the single "Media Manager" alert.',
    'Then, in an elevated PowerShell, enable the task:  Enable-ScheduledTask -TaskPath ''\Tasks\'' -TaskName ''Media Manager'''
)
Write-Host ''
Write-Host 'Manual checklist:'
$i = 1
foreach ($line in $Checklist) { Write-Host ("  {0}. {1}" -f $i, $line); $i++ }
Write-Host ''
if (Get-TaskOrNull $NewTaskName) {
    $info = Get-ScheduledTaskInfo -TaskPath $TaskPath -TaskName $NewTaskName
    Write-Host "Media Manager is registered but DISABLED; enable it as the last checklist item. Next run once enabled: $($info.NextRunTime)"
}
else {
    Write-Host 'Media Manager next run: (task not registered yet)'
}
foreach ($w in $warnings) { Write-Warning $w }
Write-Host "Backups: $backupDir"
Write-Host 'To undo: powershell -ExecutionPolicy Bypass -File tools\cutover.ps1 -Revert'
