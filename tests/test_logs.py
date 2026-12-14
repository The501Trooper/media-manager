import datetime
import io
from pathlib import Path

import pytest

from media_manager import cli, paths

NOW = datetime.datetime(2026, 12, 1, 8, 0, 0)


@pytest.fixture
def logs(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "LOGS", tmp_path / "logs")
    (tmp_path / "logs").mkdir()
    return tmp_path / "logs"


def test_log_path_name_format(logs):
    assert cli.log_path("run", NOW) == logs / "run-20261201-080000.log"
    assert cli.log_path("migrate-archives", NOW) == logs / "migrate-archives-20261201-080000.log"


def test_log_path_adds_suffix_on_same_second_collision(logs):
    (logs / "run-20261201-080000.log").write_text("x")
    assert cli.log_path("run", NOW) == logs / "run-20261201-080000-2.log"
    (logs / "run-20261201-080000-2.log").write_text("x")
    assert cli.log_path("run", NOW) == logs / "run-20261201-080000-3.log"


def make(logs, *names):
    for name in names:
        (logs / name).write_text("x")


def names(logs):
    return sorted(p.name for p in logs.iterdir())


def test_prune_keeps_newest_five_of_that_command_only(logs):
    runs = [f"run-2026120{d}-080000.log" for d in range(1, 9)]
    make(logs, *runs, "convert-20261201-070000.log", "run.log", "notes.txt")
    cli.prune_logs("run", 5, logs / runs[-1])
    assert names(logs) == sorted(runs[3:] + ["convert-20261201-070000.log", "run.log", "notes.txt"])


def test_prune_orders_collision_suffix_after_base_name(logs):
    older = ["run-20261201-080000.log", "run-20261201-080001.log", "run-20261201-080002.log",
             "run-20261201-080003.log", "run-20261201-080004.log"]
    make(logs, *older, "run-20261201-080004-2.log")
    cli.prune_logs("run", 5, logs / "run-20261201-080004-2.log")
    assert names(logs) == sorted(older[1:] + ["run-20261201-080004-2.log"])


def test_prune_never_deletes_current_file(logs):
    make(logs, *(f"run-2026120{d}-080000.log" for d in range(1, 8)))
    current = logs / "run-20261201-080000.log"  # oldest, but it is the one in use
    cli.prune_logs("run", 5, current)
    assert current.exists()


def test_prune_does_not_match_longer_command_names(logs):
    make(logs, *(f"run-2026120{d}-080000.log" for d in range(1, 8)), "run-extra-20261201-080000.log")
    cli.prune_logs("run", 5, logs / "run-20261207-080000.log")
    assert (logs / "run-extra-20261201-080000.log").exists()


def test_prune_skips_file_that_cannot_be_deleted(logs, monkeypatch):
    runs = [f"run-2026120{d}-080000.log" for d in range(1, 9)]
    make(logs, *runs)
    real_unlink = Path.unlink

    def unlink(self, *a, **k):
        if self.name == runs[0]:
            raise PermissionError("in use")
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", unlink)
    cli.prune_logs("run", 5, logs / runs[-1])
    assert names(logs) == sorted([runs[0]] + runs[3:])


def test_tee_writes_to_log_and_console():
    log, console = io.StringIO(), io.StringIO()
    tee = cli.Tee(log, console)
    tee.write("hello\n")
    tee.flush()
    assert log.getvalue() == console.getvalue() == "hello\n"
    assert tee.isatty() is False


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_tee_survives_console_failure(error):
    class Broken(io.StringIO):
        def write(self, s):
            raise error("no console")

        def flush(self):
            raise error("no console")

    log = io.StringIO()
    tee = cli.Tee(log, Broken())
    tee.write("one\n")
    tee.flush()
    tee.write("two\n")
    assert log.getvalue() == "one\ntwo\n"


def test_tee_without_console():
    log = io.StringIO()
    tee = cli.Tee(log, None)
    tee.write("x\n")
    tee.flush()
    assert log.getvalue() == "x\n"


def test_prune_with_no_logs_folder(tmp_path):
    cli.prune_logs("run", 5, tmp_path / "nope" / "run-20261201-080000.log")
