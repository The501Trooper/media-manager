"""Convert files one at a time on a background thread while the caller keeps downloading.

Each submitted file is planned (routing.plan_file, against every show) right before it is
converted, unless the caller already has an Action for it. Failures never stop the queue.
stop() drops everything not yet started and keeps any encoder attempt from beginning.
`deadline` (a `clock()` time) leaves files not yet started where they are once it has passed (the
file in progress finishes); their names are in `left`.
"""

from __future__ import annotations

import queue
import subprocess
import threading
import time
import traceback
from datetime import date
from pathlib import Path

from ..shows import MediaConfig
from . import claims
from . import encoders as enc
from . import routing
from . import runner

_DONE = object()


class _Stopped(Exception):
    pass


class ConvertWorker:
    def __init__(self, config: MediaConfig, run=subprocess.run, today: date | None = None,
                 deadline: float | None = None, clock=time.monotonic):
        self.config = config
        self._run = run
        self._today = today or date.today()
        self._queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._summary = runner.Summary()
        self._cache: dict = {}
        self._closed = False
        self._deadline = deadline
        self._clock = clock
        self.left: list[str] = []  # not started: the time budget was used up
        self._thread = threading.Thread(target=self._loop, name="convert-worker", daemon=True)
        self._thread.start()

    def submit(self, src: Path, action: routing.Action | None = None) -> None:
        if self._closed:
            raise RuntimeError("worker is closed")
        self._queue.put((Path(src), action))

    def stop(self) -> None:
        self._stop.set()

    def close(self) -> runner.Summary:
        if not self._closed:
            self._closed = True
            self._queue.put(_DONE)
        # A timeout-less join() cannot be interrupted by Ctrl+C on Windows; poll instead.
        while self._thread.is_alive():
            self._thread.join(0.25)
        return self._summary

    def _guarded_run(self, cmd, **kwargs):
        if self._stop.is_set():
            raise _Stopped()
        return self._run(cmd, **kwargs)

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is _DONE:
                return
            if self._stop.is_set():
                continue
            if self._deadline is not None and self._clock() >= self._deadline:
                if not self.left:
                    print("--- Convert: time budget reached; leaving the rest for the next run", flush=True)
                self.left.append(item[0].name)
                continue
            try:
                self._handle(*item)
            except _Stopped:
                pass
            except Exception as e:  # never let one file kill the thread
                traceback.print_exc()
                self._summary.unplanned.append(f"{item[0].name} ({e})")

    def _handle(self, src: Path, action: routing.Action | None) -> None:
        summary = self._summary
        try:
            handle = claims.take(src)
        except OSError as e:
            print(f"--- Skipped (claim error): {src.name}: {e}")
            summary.skipped += 1
            return
        if handle is None:
            print(f"--- Skipped (claimed by another converter): {src.name}")
            summary.skipped += 1
            return
        try:
            if not src.exists():
                summary.skipped += 1
                return
            if enc.is_locked(src):  # after the claim: see runner.convert_all
                print(f"--- Skipped (in use): {src}")
                summary.skipped += 1
                return
            if action is None:
                try:
                    action = routing.plan_file(src, self.config.shows, self.config.convert, self._today, self._cache)
                except Exception as e:
                    traceback.print_exc()
                    print(f"--- WARNING: {src}: {e}")
                    summary.unplanned.append(f"{src.name} ({e})")
                    return
            probe = lambda name, encoder: enc.probe(name, encoder, run=self._guarded_run)
            try:
                outcome, _landed = runner.execute(action, self.config, self._guarded_run, probe)
            except (runner.Failed, OSError) as e:
                print(f"--- FAILED: {src.name}: {e}")
                summary.failed.append(f"{src.name} ({e})")
                return
            if outcome == "skipped":
                summary.skipped += 1
            else:
                getattr(summary, outcome).append(src.name)
        finally:
            claims.give_back(handle)
