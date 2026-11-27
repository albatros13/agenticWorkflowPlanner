"""Reentrant locks for short storage transactions within one server process.

Locks are keyed by the resolved path and held in memory only; no lock files are created, so
this works on every platform. It protects one writer process per storage directory: run the
coordinator with a single worker. Acquire the project-store lock before the hand-off lock,
and never call an agent while holding either.
"""
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, RLock
from weakref import WeakValueDictionary

_registry_guard = Lock()
_locks = WeakValueDictionary()


@contextmanager
def file_lock(path: Path):
    key = str(Path(path).resolve())
    with _registry_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = RLock()
    with lock:  # the local reference keeps the entry alive while held
        yield
