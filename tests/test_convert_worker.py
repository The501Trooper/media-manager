import threading
from pathlib import Path

from media_manager.archive import Archive, archive_path
from media_manager.convert import claims
from media_manager.convert import encoders as enc
from media_manager.convert import routing
from media_manager.convert.worker import ConvertWorker

from test_convert_runner import (CP, TODAY, FakeRun, clean_state, env,  # noqa: F401
                                no_temp_files, put)


def new_worker(env, run, config=None):
    return ConvertWorker(config or env["config"], run=run, today=TODAY)


def test_routes_submitted_file(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    worker = new_worker(env, FakeRun())
    worker.submit(src)
    summary = worker.close()
    assert (env["season"] / "Show - S01E03 - Pilot.mkv").read_bytes() == b"e" * 100
    assert Archive(archive_path(env["show"])).has_name(src.name)
    assert summary.converted == [src.name]
    assert not src.exists()


def test_uses_given_action(env):
    src = put(env["tmp"] / "dl" / "Video.mp4")
    dest = env["tmp"] / "YouTube" / "Chan" / "Video.mkv"
    archive = env["tmp"] / "arch.txt"
    action = routing.Action("encode", src, dest, archive, env["show"], "youtube library")
    worker = new_worker(env, FakeRun())
    worker.submit(src, action)
    summary = worker.close()
    assert dest.read_bytes() == b"e" * 100
    assert summary.converted == [src.name]
    assert not (env["season"] / "Video.mkv").exists()
    assert Archive(archive).has_name(src.name)


class FailFirst(FakeRun):
    def __call__(self, cmd, **kwargs):
        cmd = [str(c) for c in cmd]
        if cmd[0] == "ffmpeg" and cmd[-1] != "-" and "First" in cmd[cmd.index("-i") + 1]:
            Path(cmd[-1]).write_bytes(b"partial")
            self.calls.append(cmd)
            return CP(1)
        return super().__call__(cmd, **kwargs)


def test_failure_does_not_stop_queue(env):
    first = put(env["todo"] / "Show - S01E01 - First.webm")
    second = put(env["todo"] / "Show - S01E02 - Second.webm")
    worker = new_worker(env, FailFirst())
    worker.submit(first)
    worker.submit(second)
    summary = worker.close()
    assert len(summary.failed) == 1 and first.name in summary.failed[0]
    assert first.exists()
    assert summary.converted == [second.name]
    assert no_temp_files(env["tmp"])


def test_unexpected_exception_is_contained(env, monkeypatch):
    first = put(env["todo"] / "Show - S01E01 - First.webm")
    second = put(env["todo"] / "Show - S01E02 - Second.webm")
    real = routing.plan_file

    def plan(path, *args, **kwargs):
        if "First" in Path(path).name:
            raise RuntimeError("boom")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(routing, "plan_file", plan)
    worker = new_worker(env, FakeRun())
    worker.submit(first)
    worker.submit(second)
    summary = worker.close()
    assert len(summary.unplanned) == 1 and first.name in summary.unplanned[0]
    assert summary.converted == [second.name]
    assert first.exists()


class Blocking(FakeRun):
    def __init__(self):
        super().__init__()
        self.started, self.release = threading.Event(), threading.Event()

    def __call__(self, cmd, **kwargs):
        if str(cmd[0]) == "ffmpeg" and str(cmd[-1]) != "-":
            self.started.set()
            self.release.wait(10)
        return super().__call__(cmd, **kwargs)


def test_stop_skips_queued(env):
    files = [put(env["todo"] / f"Show - S01E0{i} - X{i}.webm") for i in (1, 2, 3)]
    run = Blocking()
    worker = new_worker(env, run)
    for f in files:
        worker.submit(f)
    assert run.started.wait(10)
    worker.stop()
    run.release.set()
    summary = worker.close()
    assert files[1].exists() and files[2].exists()
    names = {f.name for f in files[1:]}
    for lst in (summary.converted, summary.moved, summary.deleted, summary.failed, summary.unplanned):
        assert not names & {x.split(" (")[0] for x in lst}
    assert summary.skipped == 0
    assert no_temp_files(env["tmp"])


def test_close_twice(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    worker = new_worker(env, FakeRun())
    worker.submit(src)
    first = worker.close()
    assert worker.close() is first
    assert first.converted == [src.name]


def test_locked_file_skipped(env, monkeypatch):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    monkeypatch.setattr(enc, "is_locked", lambda p: True)
    run = FakeRun()
    worker = new_worker(env, run)
    worker.submit(src)
    summary = worker.close()
    assert summary.skipped == 1 and summary.converted == []
    assert src.exists() and run.encodes == []


def test_kept_source_dir(env):
    src = put(env["keep"] / "Show - S01E03 - Pilot.webm")
    worker = new_worker(env, FakeRun())
    worker.submit(src)
    summary = worker.close()
    assert summary.converted == [src.name]
    assert src.exists()
    assert (env["season"] / "Show - S01E03 - Pilot.mkv").exists()


def test_ctrl_c_interrupts_close_while_encode_runs(env):
    import _thread
    import time

    import pytest

    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    run = Blocking()
    worker = new_worker(env, run)
    worker.submit(src)
    assert run.started.wait(10)
    timer = threading.Timer(0.3, _thread.interrupt_main)
    timer.start()
    began = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            worker.close()
        assert time.monotonic() - began < 5  # the blocked encode would hold a plain join() for 10 s
    finally:
        timer.cancel()
        worker.stop()
        run.release.set()
        worker.close()


def test_deadline_leaves_files_not_yet_started(env, capsys):
    first = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    second = put(env["todo"] / "Show - S01E04 - Next.webm")
    now = [0.0]
    worker = ConvertWorker(env["config"], run=FakeRun(), today=TODAY, deadline=10.0, clock=lambda: now[0])
    worker.submit(first)
    while first.exists():  # let the first one finish before the deadline passes
        threading.Event().wait(0.01)
    now[0] = 10.0
    worker.submit(second)
    summary = worker.close()
    assert summary.converted == [first.name]
    assert second.exists() and worker.left == [second.name]
    assert "--- Convert: time budget reached; leaving the rest for the next run" in capsys.readouterr().out


def test_worker_skips_claimed_file(env):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    held = claims.take(src)
    worker = new_worker(env, FakeRun()); worker.submit(src); summary = worker.close()
    claims.give_back(held)
    assert src.exists() and summary.converted == [] and summary.skipped == 1


def test_worker_claim_error_skips_file(env, monkeypatch, capsys):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    other = put(env["todo"] / "Show - S01E04 - Next.webm")
    real = claims.take

    def take(p):
        if p.name == src.name:
            raise PermissionError("pending deletion")
        return real(p)

    monkeypatch.setattr(claims, "take", take)
    worker = new_worker(env, FakeRun())
    worker.submit(src)
    worker.submit(other)
    summary = worker.close()
    assert summary.skipped == 1 and summary.converted == [other.name] and src.exists()
    assert summary.unplanned == []
    assert f"--- Skipped (claim error): {src.name}: pending deletion" in capsys.readouterr().out


def test_worker_claims_before_lock_check(env, monkeypatch):
    src = put(env["todo"] / "Show - S01E03 - Pilot.webm")
    order = []
    real = claims.take
    monkeypatch.setattr(claims, "take", lambda p: (order.append("take"), real(p))[1])
    monkeypatch.setattr(enc, "is_locked", lambda p: (order.append("lock"), True)[1])
    worker = new_worker(env, FakeRun())
    worker.submit(src)
    summary = worker.close()
    assert order == ["take", "lock"] and summary.skipped == 1
