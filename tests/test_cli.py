import pytest

from media_manager import cli, lock


@pytest.fixture
def quiet_config(monkeypatch):
    monkeypatch.setattr(cli, "configure", lambda path=None: None)


def test_main_runs_handler_under_its_lock(monkeypatch, tmp_path, quiet_config):
    lock_path = tmp_path / "locks" / "jobs.lock"
    seen = []

    def handler(args):
        seen.append(lock.acquire(lock_path))  # the lock is held, so a second acquire fails
        return 7

    monkeypatch.setitem(cli.COMMANDS, "jobs", (handler, lock_path))
    assert cli.main(cli.parse_args(["jobs"])) == 7
    assert seen == [None]
    handle = lock.acquire(lock_path)  # released afterwards
    assert handle is not None
    lock.release(handle)


def test_main_exits_quietly_when_locked(monkeypatch, tmp_path, quiet_config, capsys):
    lock_path = tmp_path / "library.lock"
    held = lock.acquire(lock_path)
    try:
        monkeypatch.setitem(cli.COMMANDS, "sort", (lambda args: pytest.fail("must not run"), lock_path))
        assert cli.main(cli.parse_args(["sort"])) == 0
        assert "in progress" in capsys.readouterr().out
    finally:
        lock.release(held)


def test_main_reports_bad_settings(tmp_path, capsys):
    bad = tmp_path / "settings.yaml"
    bad.write_text("nonsense: 1\n", encoding="utf-8")
    assert cli.main(cli.parse_args(["--settings", str(bad), "update"])) == 2
    assert "unknown section" in capsys.readouterr().out


def test_entry_point_exit_codes(monkeypatch):
    monkeypatch.setattr(cli, "main", lambda args: 3)
    with pytest.raises(SystemExit) as exc:
        cli.entry_point(["update"])
    assert exc.value.code == 3

    def boom(args):
        raise RuntimeError("x")

    monkeypatch.setattr(cli, "main", boom)
    with pytest.raises(SystemExit) as exc:
        cli.entry_point(["update"])
    assert exc.value.code == 1


def test_library_without_root(monkeypatch, capsys):
    monkeypatch.setattr(cli.library_list, "default_root", lambda: None)
    assert cli.cmd_library(cli.parse_args(["library"])) == 2
    assert "--root is required" in capsys.readouterr().out
