"""Bound the caller's total wait, independent of transport retry/read timeouts."""
import queue
import threading
import time


def call_with_deadline(call, seconds):
    result = queue.Queue(maxsize=1)
    def request():
        try:
            result.put((True, call()))
        except Exception as exc:
            result.put((False, exc))
    # This thread only returns a response; parsing and file writes stay in the
    # caller, so a late response can never overwrite a profile after timeout.
    threading.Thread(target=request, daemon=True).start()
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("API request timed out")
        try:
            # Brief waits let Windows deliver a stop request promptly instead
            # of keeping the main thread in one long native wait.
            success, value = result.get(timeout=min(remaining, 0.1))
            break
        except queue.Empty:
            continue
    if not success:
        raise value
    return value
