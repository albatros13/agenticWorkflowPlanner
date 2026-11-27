"""The storage lock is portable (no fcntl), reentrant, and exclusive across threads."""
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from agents.file_lock import file_lock


def test_nested_acquisition_and_thread_exclusion(tmp_path):
    lock_path = tmp_path / '.locks' / 'p.lock'
    value = tmp_path / 'value'
    value.write_text('0')

    def increment(_):
        for _ in range(20):
            with file_lock(lock_path):
                with file_lock(lock_path):  # nested use in the same thread must not deadlock
                    number = int(value.read_text())
                    time.sleep(0.0005)
                    value.write_text(str(number + 1))

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(increment, range(4)))
    assert value.read_text() == '80'
    assert not (tmp_path / '.locks').exists()  # in-memory only: no lock files


def test_imports_without_fcntl():
    script = "import sys; sys.modules['fcntl'] = None\nfrom agents.file_lock import file_lock\nwith file_lock(__import__('pathlib').Path('x')): pass"
    subprocess.run([sys.executable, '-c', script], check=True, timeout=30)
