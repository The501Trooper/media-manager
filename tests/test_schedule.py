import subprocess
from datetime import datetime, timedelta, timezone

from media_manager import schedule


class Done:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.returncode = stdout, returncode


def test_next_run_parses_task_scheduler_time():
    seen = []

    def fake(cmd, **kw):
        seen.append(cmd)
        return Done("2026-12-08T12:00:00.0000000-07:00\r\n")

    got = schedule.next_run(run=fake)
    assert got == datetime(2026, 12, 8, 12, tzinfo=timezone(timedelta(hours=-7)))
    assert seen[0][0] == "powershell" and "'Media Manager'" in seen[0][-1] and "'\\Tasks\\'" in seen[0][-1]


def test_next_run_none_when_unknown():
    assert schedule.next_run(run=lambda cmd, **kw: Done("")) is None  # disabled task: no next run
    assert schedule.next_run(run=lambda cmd, **kw: Done("", 1)) is None  # no such task
    assert schedule.next_run(run=lambda cmd, **kw: Done("garbage")) is None

    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 60)

    assert schedule.next_run(run=boom) is None
