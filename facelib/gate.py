"""
A limit on how many pictures the face model works on at the same moment.

With many candidates every one has its own analysis thread and its own face model. The model uses several processor
threads of its own, so on a busy computer dozens of them fight over the cores and everything (including the web server
that takes in the pictures) gets slower. Letting only a few model runs go at once keeps the cores busy without the
fight: the others wait a moment for their turn, and a picture that waits too long is replaced by a newer one.
`cfg.ANALYSIS_WORKERS` sets the limit (0 = automatic, -1 = none).
"""

import contextlib
import os
import threading

from . import config as cfg

_lock = threading.Lock()
_current = (None, None)                      # (limit, semaphore)


def limit():
    """How many model runs may go at once; 0 means no limit."""
    n = cfg.ANALYSIS_WORKERS
    if n < 0:
        return 0
    if n == 0:
        n = max(2, (os.cpu_count() or 2) // 2)
    return n


def inference():
    """A context manager to wrap one run of the face model in."""
    global _current
    n = limit()
    if n == 0:
        return contextlib.nullcontext()
    with _lock:
        if _current[0] != n:
            _current = (n, threading.BoundedSemaphore(n))
        return _current[1]
