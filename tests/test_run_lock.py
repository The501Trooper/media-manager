from media_manager import lock as run_lock


def test_second_acquire_fails_until_released(tmp_path):
    path = str(tmp_path / "x.lock")
    first = run_lock.acquire(path)
    assert first is not None
    assert run_lock.acquire(path) is None
    run_lock.release(first)
    again = run_lock.acquire(path)
    assert again is not None
    run_lock.release(again)


def test_acquire_wait_gets_lock_once_released(tmp_path):
    path = tmp_path / "x.lock"
    held = run_lock.acquire(path)
    slept = []

    def sleep(s):
        slept.append(s)
        if len(slept) == 3:
            run_lock.release(held)

    got = run_lock.acquire_wait(path, timeout=5, sleep=sleep)
    assert got is not None and len(slept) == 3
    run_lock.release(got)


def test_acquire_wait_times_out(tmp_path):
    path = tmp_path / "x.lock"
    held = run_lock.acquire(path)
    try:
        assert run_lock.acquire_wait(path, timeout=0.3, sleep=lambda s: None) is None
    finally:
        run_lock.release(held)
