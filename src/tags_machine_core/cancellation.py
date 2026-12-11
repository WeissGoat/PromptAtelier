from concurrent.futures import CancelledError
from contextlib import contextmanager
import threading


@contextmanager
def cancellable_lock(lock, cancel_event: threading.Event | None):
    if cancel_event is None:
        with lock:
            yield
        return
    while not cancel_event.is_set():
        if lock.acquire(timeout=0.1):
            try:
                if cancel_event.is_set():
                    raise CancelledError()
                yield
                return
            finally:
                lock.release()
    raise CancelledError()
