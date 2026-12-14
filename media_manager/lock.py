"""Single-instance run lock. Windows releases it automatically if the process dies."""
import msvcrt
import time


def acquire(path):
    """Return an open handle holding the lock, or None if another run holds it."""
    handle = open(path, "a+")
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def acquire_wait(path, timeout=30.0, sleep=time.sleep):
    """Retry `acquire` every 0.1 s for up to `timeout` seconds; None if it never frees up."""
    attempts = max(1, int(round(timeout / 0.1)))
    for attempt in range(attempts + 1):
        handle = acquire(path)
        if handle is not None:
            return handle
        if attempt < attempts:
            sleep(0.1)
    return None


def release(handle):
    handle.seek(0)
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        handle.close()
