"""Disk-backed chat sessions (60-day TTL) keyed by a random session id."""
import re
import time
import json
import secrets
from . import store, config

_SID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_cache = {}


def new_sid() -> str:
    return secrets.token_urlsafe(24)


def safe_sid(sid) -> bool:
    return bool(sid) and bool(_SID_RE.match(sid))


def _path(sid):
    return store.sessions_dir() / f"{sid}.json"


def load(sid):
    if not safe_sid(sid):
        return None
    if sid in _cache:
        return _cache[sid]
    p = _path(sid)
    if not p.exists():
        return None
    try:
        s = json.loads(p.read_text("utf-8"))
    except Exception:
        return None
    if time.time() - (s.get("lastSeen", 0)) > config.SESSION_TTL_SECONDS:
        return None
    _cache[sid] = s
    return s


def save(sid, sess):
    if not safe_sid(sid):
        return
    _cache[sid] = sess
    p = _path(sid)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(sess, ensure_ascii=False), "utf-8")
    tmp.replace(p)


def create(auth: dict) -> str:
    sid = new_sid()
    save(sid, {"history": [], "lastSeen": time.time(), "auth": auth})
    return sid


def visible_history(history):
    out = []
    for m in history or []:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            out.append({"role": "user", "text": m["content"]})
        elif m.get("role") == "assistant" and isinstance(m.get("content"), list):
            text = "".join(b.get("text", "") for b in m["content"] if b.get("type") == "text").strip()
            if text:
                out.append({"role": "bot", "text": text})
    return out