"""Disk-backed chat sessions (60-day TTL) keyed by a random session id."""
import re
import time
import json
import secrets
import store, config

_SID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_cache = {}


def new_sid() -> str:
    # "p-" is reserved for Customer Portal sessions (see main.py), so never generate it.
    while True:
        sid = secrets.token_urlsafe(24)
        if not sid.startswith("p-"):
            return sid


def safe_sid(sid) -> bool:
    return bool(sid) and bool(_SID_RE.match(sid))


def _path(sid):
    return store.sessions_dir() / f"{sid}.json"


def load(sid):
    if not safe_sid(sid):
        return None
    p = _path(sid)
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        _cache.pop(sid, None)
        return None
    hit = _cache.get(sid)
    if hit and hit[0] == mtime:  # unchanged on disk (other uvicorn workers write too)
        return hit[1]
    try:
        s = json.loads(p.read_text("utf-8"))
    except Exception:
        return None
    if time.time() - (s.get("lastSeen", 0)) > config.SESSION_TTL_SECONDS:
        return None
    _cache[sid] = (mtime, s)
    return s


def save(sid, sess):
    if not safe_sid(sid):
        return
    p = _path(sid)
    tmp = p.with_suffix(f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(sess, ensure_ascii=False), "utf-8")
    tmp.replace(p)
    _cache[sid] = (p.stat().st_mtime_ns, sess)


def create(auth: dict) -> str:
    sid = new_sid()
    save(sid, {"history": [], "lastSeen": time.time(), "auth": auth})
    return sid


def visible_history(history):
    from history_format import visible_history as _vh
    return _vh(history)