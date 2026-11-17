"""Reentrant advisory locks for short filesystem transactions on POSIX stores."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
from threading import Lock, RLock, local
from weakref import WeakValueDictionary

_registry_guard = Lock()
_locks = WeakValueDictionary()
_thread = local()


@contextmanager
def file_lock(path: Path):
    key = str(path.resolve())
    with _registry_guard:
        lock = _locks.setdefault(key, RLock())
    with lock:
        held = getattr(_thread, 'held', None)
        if held is None:
            held = _thread.held = set()
        if key in held:
            yield
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        # Lock files live outside deletable data directories and are never unlinked:
        # all workers must continue locking the same inode after a project deletion.
        with path.open('a') as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            held.add(key)
            try:
                yield
            finally:
                held.remove(key)
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
