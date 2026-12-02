"""Per-user conversation index (chat-history list) keyed by role+identity."""
import time
import hashlib
from . import store


def user_key(auth: dict):
    if not auth or not auth.get("role"):
        return None
    ident = (auth.get("email") or auth.get("identity") or "anon").lower()
    return f"{auth['role']}:{ident}"


def _index_name(uk: str) -> str:
    h = hashlib.sha1(uk.encode()).hexdigest()[:32]
    return f"conversations/{h}.json"


def load_index(uk):
    return store.load(_index_name(uk), [])


def save_index(uk, lst):
    store.save(_index_name(uk), lst)


def derive_title(history):
    for m in history or []:
        if m.get("role") == "user" and isinstance(m.get("content"), str) and m["content"].strip():
            return m["content"].strip()[:48]
    return None


def touch(uk, sid, title):
    if not uk or not sid:
        return
    lst = load_index(uk)
    found = next((c for c in lst if c["sid"] == sid), None)
    now = time.time()
    if not found:
        found = {"sid": sid, "title": title, "createdAt": now, "lastSeen": now}
        lst.insert(0, found)
    found["lastSeen"] = now
    if title and not found.get("title"):
        found["title"] = title
    save_index(uk, lst)


def listed(uk, sessions_mod):
    lst = sorted(load_index(uk), key=lambda c: c.get("lastSeen", 0), reverse=True)
    out = []
    for c in lst:
        s = sessions_mod.load(c["sid"])
        agent_seq = (s or {}).get("agentSeq", 0)
        read_seq = (s or {}).get("readAgentSeq", 0)
        out.append({"sid": c["sid"], "title": c.get("title") or "New chat",
                    "lastSeen": c.get("lastSeen"), "unread": agent_seq > read_seq,
                    "handover": bool((s or {}).get("handover"))})
    return out


def rename(uk, sid, title):
    lst = load_index(uk)
    c = next((x for x in lst if x["sid"] == sid), None)
    if not c:
        return False
    if title:
        c["title"] = title[:60]
    save_index(uk, lst)
    return True


def delete(uk, sid):
    lst = load_index(uk)
    if not any(x["sid"] == sid for x in lst):
        return False
    save_index(uk, [x for x in lst if x["sid"] != sid])
    return True