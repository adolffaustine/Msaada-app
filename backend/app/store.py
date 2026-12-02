"""Tiny JSON file store with atomic writes + a thread lock."""
import json
import threading
from pathlib import Path
from .config import DATA_DIR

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