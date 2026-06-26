"""Helpers for safe Qt cross-thread signal usage with PySide6.

Two distinct hazards are addressed here:

1. **Dead receiver** — a queued signal is delivered to a slot whose owning widget
   was already destroyed. ``guard`` wraps the slot so it becomes a no-op once the
   C++ object behind ``receiver`` is gone.

2. **GC'd sender** — a ``QRunnable`` emits a signal across threads, then finishes and
   is auto-deleted by the thread pool. If no Python reference remains, PySide6 may
   collect the runnable's ``signals`` ``QObject`` (sometimes on the pool thread) while
   the queued ``QMetaCallEvent`` is still pending in the receiver's thread. Processing
   that event then dereferences freed memory → access violation (0xC0000005).
   ``retain`` holds the task alive until one of its terminal signals fires on the
   receiving thread, then drops it there.

``retain`` is only safe for **one-shot** tasks that emit exactly one terminal signal
(``done`` *or* ``error``). For loaders that emit several signals over their lifetime,
keep a plain attribute reference instead and let it be replaced on the next load.
"""
from __future__ import annotations

from collections.abc import Callable

from shiboken6 import isValid


def guard(receiver, fn: Callable) -> Callable:
    """Wrap *fn* so it is skipped when *receiver*'s underlying C++ object is deleted."""

    def _wrapped(*args, **kwargs):
        if isValid(receiver):
            return fn(*args, **kwargs)
        return None

    return _wrapped


def retain(owner, task, signal_names: tuple[str, ...] = ("done", "error", "loaded")) -> None:
    """Keep *task* alive on *owner* until one of its terminal signals fires.

    Use only for one-shot QRunnables (single ``done``/``error`` emission). The release
    slot is connected last, so it runs after the real handlers, on the receiving thread.
    """
    store = getattr(owner, "_retained_tasks", None)
    if store is None:
        store = set()
        owner._retained_tasks = store
    store.add(task)

    def _release(*_args, _t=task) -> None:
        store.discard(_t)

    sig = getattr(task, "signals", None)
    for name in signal_names:
        s = getattr(sig, name, None)
        if s is not None:
            try:
                s.connect(_release)
            except Exception:
                pass
