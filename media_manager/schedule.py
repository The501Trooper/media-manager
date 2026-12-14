"""When the scheduled `run` task (Task Scheduler) starts next, so run's convert step can stop in time."""
import subprocess
from datetime import datetime

TASK_PATH = "\\Tasks\\"
TASK_NAME = "Media Manager"


def next_run(run=subprocess.run) -> datetime | None:
    """The task's next start (timezone-aware), or None when it is unknown: no such task, the task
    is disabled, or Task Scheduler cannot be asked."""
    script = (f"$i = Get-ScheduledTaskInfo -TaskPath '{TASK_PATH}' -TaskName '{TASK_NAME}' -ErrorAction Stop; "
              "if ($i.NextRunTime) { $i.NextRunTime.ToString('o') }")
    try:
        done = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    try:
        return datetime.fromisoformat(done.stdout.strip())
    except ValueError:
        return None
