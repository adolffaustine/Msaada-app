"""Tiny JSON file store with atomic writes + a thread lock."""
import json
import threading
import contextlib
try:
    import fcntl
except ImportError:  # non-POSIX: thread lock only
    fcntl = None
from pathlib import Path
from config import DATA_DIR

_lock = threading.RLock()


def _path(name: str) -> Path:
    return DATA_DIR / name


def load(name: str, default):
    p = _path(name)
    if not p.exists():
        return default
    try:
        with p.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(name: str, data) -> None:
    with _lock:
        p = _path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        tmp.replace(p)


def sessions_dir() -> Path:
    d = DATA_DIR / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def conv_dir() -> Path:
    d = DATA_DIR / "conversations"
    d.mkdir(parents=True, exist_ok=True)
    return d


def schedule_dir() -> Path:
    d = DATA_DIR / "schedule-files"
    d.mkdir(parents=True, exist_ok=True)
    return d

_held = {}


@contextlib.contextmanager
def file_lock(name: str = "global"):
    """Re-entrant lock that also works across uvicorn workers (flock on a file in DATA_DIR).
    Wrap read-modify-write sequences on shared JSON files with it."""
    with _lock:  # one thread at a time inside this process; also makes re-entry safe
        depth = _held.get(name, 0)
        fh = None
        if depth == 0 and fcntl is not None:
            fh = open(DATA_DIR / f".{name}.lock", "a")
            fcntl.flock(fh, fcntl.LOCK_EX)
            _held[name + ":fh"] = fh
        _held[name] = depth + 1
        try:
            yield
        finally:
            _held[name] = depth
            if depth == 0 and fcntl is not None:
                fh = _held.pop(name + ":fh", None)
                if fh:
                    fcntl.flock(fh, fcntl.LOCK_UN)
                    fh.close()
