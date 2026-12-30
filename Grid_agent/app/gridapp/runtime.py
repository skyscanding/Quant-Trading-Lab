from pathlib import Path

from PySide6.QtCore import QLockFile

ROOT = Path(__file__).resolve().parents[2]
CYCLE_SECONDS = 3


def lock_database(state):
    state.mkdir(exist_ok=True)
    lock = QLockFile(str(state / "grid.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise ValueError("The grid database is already in use.")
    return lock
