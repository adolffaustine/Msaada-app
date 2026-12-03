"""CS-style support cases (Tanzania opco / Raha Helpdesk) with status history,
assignment, follow-up flags, customer-safe status, and external-ITSM stubs."""
import time
import functools
import store, config

OPEN_STATUSES = ["New", "Assigned", "In Progress", "Pending"]
VALID_STATUSES = OPEN_STATUSES + ["Resolved", "Closed", "Cancelled"]


def _locked(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        with store.file_lock("itsm"):
            return fn(*a, **kw)
    return wrapper


def _load():
    return store.load("tickets.json", [])


def _save(cases):
    store.save("tickets.json", cases)


def _next_reference():
    c = store.load("case-counter.json", {"seq": 1000})
    c["seq"] = int(c.get("seq", 1000)) + 1
    store.save("case-counter.json", c)
    return f"{config.ITSM_CASE_PREFIX}{str(c['seq']).zfill(7)}"


def _push_external(case):
    # INTEGRATION POINT — POST to the real ticketing API when ITSM_BASE_URL is set.
    if not config.ITSM_BASE_URL:
        return None
    return None


def _fetch_external_status(case):
    if not config.ITSM_BASE_URL:
        return None
    return None


@_locked
def create_case(**inp):
    now = int(time.time())
    ref = _next_reference()
    c = {
        "id": ref, "reference": ref, "externalRef": None,
        "opco": config.ITSM_OPCO, "assignedGroup": config.ITSM_ASSIGNED_GROUP,
        "status": "New", "createdAt": now, "updatedAt": now,
        "assigneeEmail": inp.get("assignee_email"), "assigneeName": inp.get("assignee_name"),
        "followUpDue": False, "lastFollowUpAlertAt": 0,
        "customerName": inp.get("customer_name"), "cid": inp.get("cid"),
        "contact": inp.get("contact"), "interface": inp.get("interface"),
        "summary": inp.get("summary", ""), "severity": inp.get("severity", "medium"),
        "preEscalationChecks": inp.get("pre_escalation_checks"),
        "loggedBy": inp.get("logged_by", "anon"), "loggedByIdentity": inp.get("logged_by_identity"),
        "sessionId": inp.get("session_id"),
        "statusHistory": [{"status": "New", "note": "Case logged via Msaada AI assistant.", "at": now, "by": "Msaada"}],
    }
    try:
        ext = _push_external(c)
        if ext and ext.get("externalRef"):
            c["externalRef"] = ext["externalRef"]
            if ext.get("status"):
                c["status"] = ext["status"]
    except Exception:
        pass
    cases = _load()
    cases.append(c)
    _save(cases)
    return c


def list_cases():
    return _load()


def find_by_reference(ref):
    if not ref:
        return None
    r = str(ref).strip().upper()
    return next((c for c in _load() if str(c.get("reference") or c.get("id") or "").upper() == r), None)


@_locked
def update_status(ref, status=None, note=None, by=None):
    cases = _load()
    r = str(ref or "").strip().upper()
    c = next((x for x in cases if str(x.get("reference") or x.get("id") or "").upper() == r), None)
    if not c:
        return None
    now = int(time.time())
    if status and status in VALID_STATUSES:
        c["status"] = status
    c["updatedAt"] = now
    c["followUpDue"] = False
    c["lastFollowUpAlertAt"] = 0
    c.setdefault("statusHistory", []).append({"status": c["status"], "note": note or "", "at": now, "by": by or "NOC"})
    _save(cases)
    return c


@_locked
def assign(ref, email=None, name=None, by=None):
    cases = _load()
    r = str(ref or "").strip().upper()
    c = next((x for x in cases if str(x.get("reference") or x.get("id") or "").upper() == r), None)
    if not c:
        return None
    now = int(time.time())
    c["assigneeEmail"] = email
    c["assigneeName"] = name or email
    c["updatedAt"] = now
    c["followUpDue"] = False
    c.setdefault("statusHistory", []).append({"status": c["status"], "note": f"Assigned to {c['assigneeName'] or 'unassigned'}.", "at": now, "by": by or "system"})
    _save(cases)
    return c


def due_for_follow_up(stale_seconds):
    now = int(time.time())
    return [c for c in _load() if c.get("status") in OPEN_STATUSES and (now - (c.get("updatedAt") or c.get("createdAt") or now)) >= stale_seconds]


@_locked
def mark_follow_up_alerted(ref):
    cases = _load()
    r = str(ref or "").strip().upper()
    c = next((x for x in cases if str(x.get("reference") or x.get("id") or "").upper() == r), None)
    if not c:
        return
    c["followUpDue"] = True
    c["lastFollowUpAlertAt"] = int(time.time())
    _save(cases)


def customer_safe_status(ref):
    c = find_by_reference(ref)
    if not c:
        return {"found": False}
    try:
        ext = _fetch_external_status(c)
        if ext and ext.get("status"):
            update_status(c["reference"], status=ext["status"], note=ext.get("note", "Status synced."), by="ITSM")
            c = find_by_reference(ref)
    except Exception:
        pass
    last = (c.get("statusHistory") or [None])[-1]
    return {"found": True, "reference": c["reference"], "status": c["status"],
            "assignedGroup": c["assignedGroup"], "opco": c["opco"], "severity": c["severity"],
            "createdAt": c["createdAt"], "updatedAt": c["updatedAt"],
            "lastUpdateNote": last["note"] if last else None}