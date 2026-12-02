"""NOC shift roster, agent presence, round-robin assignment (managers excluded),
and schedule-file storage."""
import time
import base64
from . import store, auth

DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
_presence = {}  # email -> {name, lastSeen}
ACTIVE_SECONDS = 5 * 60


def _load():
    r = store.load("roster.json", None)
    if not isinstance(r, dict):
        r = {"days": {d: [] for d in DAYS}, "members": {}, "rrIndex": 0, "scheduleFile": None, "updatedBy": None, "updatedAt": None}
    for d in DAYS:
        r["days"].setdefault(d, [])
    r.setdefault("members", {})
    return r


def _save(r):
    store.save("roster.json", r)


def today_key(now=None):
    t = time.localtime(now) if now else time.localtime()
    return DAYS[int(time.strftime("%w", t))]


def get_roster():
    return _load()


def set_roster(days: dict, by=None):
    r = _load()
    members = {}
    for d in DAYS:
        lst = days.get(d) if isinstance(days, dict) else None
        emails = []
        for x in (lst or []):
            email = (x.get("email") if isinstance(x, dict) else x or "").strip().lower()
            name = (x.get("name") if isinstance(x, dict) else None) or email
            if email:
                emails.append(email)
                members[email] = name
        r["days"][d] = emails
    r["members"].update(members)
    r["updatedBy"] = by
    r["updatedAt"] = int(time.time())
    _save(r)
    return r


def ping(email, name):
    if email:
        _presence[email.lower()] = {"name": name or email, "lastSeen": time.time()}


def active_agents():
    now = time.time()
    return [{"email": e, "name": v["name"]} for e, v in _presence.items() if now - v["lastSeen"] < ACTIVE_SECONDS]


def pick_assignee():
    r = _load()
    pool = [{"email": e, "name": r["members"].get(e, e)} for e in r["days"].get(today_key(), [])]
    pool = [p for p in pool if not auth.is_manager_email(p["email"])]
    if not pool:
        pool = [p for p in active_agents() if not auth.is_manager_email(p["email"])]
    if not pool:
        return None
    idx = (r.get("rrIndex", 0)) % len(pool)
    r["rrIndex"] = (idx + 1) % len(pool)
    _save(r)
    return pool[idx]


def save_schedule_file(filename, data_b64, by=None):
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (filename or "schedule"))[:80]
    stored = f"{int(time.time())}-{safe}"
    raw = data_b64.split(",", 1)[-1] if "," in data_b64 else data_b64
    (store.schedule_dir() / stored).write_bytes(base64.b64decode(raw))
    r = _load()
    r["scheduleFile"] = {"name": safe, "storedAs": stored, "by": by, "at": int(time.time())}
    _save(r)
    return r["scheduleFile"]


def schedule_file_path():
    r = _load()
    if not r.get("scheduleFile"):
        return None
    p = store.schedule_dir() / r["scheduleFile"]["storedAs"]
    return p if p.exists() else None