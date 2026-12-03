"""Staff & optional customer authentication, sensitive-site gating, and prompt context.
Customers chat anonymously by default; sites marked as sensitive by admin/NOC require
client login. Staff authenticate against the monitoring system (/users/login) or local accounts."""
import hashlib
import secrets
import time
import httpx
from . import config, store, liquidmatics

# Local staff accounts (e.g. line manager without a monitoring login).
STAFF_ACCOUNTS = [
    {"email": "afka.charles@liquidtech.co.tz", "name": "Afka Charles",
     "salt": "2255cad44e0d875937fa6550",
     "hash": "1f65ab753c4fe7a60b5472b5bd035a7964331bccd1cefa6979eed51a29c56b7a"},  # afkacharles
]


def _sha256(salt, password):
    return hashlib.sha256((salt + ":" + password).encode()).hexdigest()


def _hash_password(password: str):
    salt = secrets.token_hex(12)
    return salt, _sha256(salt, password)


# ---------- Sensitive sites (admin-managed) ----------
def list_sensitive_sites():
    items = store.load("sensitive-sites.json", [])
    return items if isinstance(items, list) else []


def add_sensitive_site(pattern: str, note: str = "", by: str = "staff"):
    pat = (pattern or "").strip()
    if not pat:
        return None
    items = list_sensitive_sites()
    if any(x.get("pattern", "").lower() == pat.lower() for x in items):
        return next(x for x in items if x.get("pattern", "").lower() == pat.lower())
    entry = {
        "id": secrets.token_hex(6),
        "pattern": pat,
        "note": (note or "").strip()[:200],
        "addedBy": by or "staff",
        "addedAt": int(time.time()),
    }
    items.append(entry)
    store.save("sensitive-sites.json", items)
    return entry


def remove_sensitive_site(rule_id: str) -> bool:
    items = list_sensitive_sites()
    new_items = [x for x in items if x.get("id") != rule_id]
    if len(new_items) == len(items):
        return False
    store.save("sensitive-sites.json", new_items)
    return True


def is_sensitive_site(site: dict = None, query: str = "") -> bool:
    rules = list_sensitive_sites()
    if not rules:
        return False
    fields = []
    if isinstance(site, dict):
        for k in ("cid", "customerName", "interface", "ip"):
            v = site.get(k)
            if v:
                fields.append(str(v).lower())
    if query:
        fields.append(query.strip().lower())
    if not fields:
        return False
    for r in rules:
        pat = (r.get("pattern") or "").strip().lower()
        if not pat:
            continue
        if any(pat in f or f == pat for f in fields):
            return True
    return False


def _matches_owned_site(candidate: dict, owned: dict) -> bool:
    c_cid = str(candidate.get("cid") or "").strip().lower()
    o_cid = str(owned.get("cid") or "").strip().lower()
    c_iface = str(candidate.get("interface") or "").strip().lower()
    o_iface = str(owned.get("interface") or "").strip().lower()
    if c_iface and o_iface and c_iface == o_iface:
        return True
    if c_cid and o_cid and c_cid == o_cid:
        return True
    c_name = str(candidate.get("customerName") or "").strip().lower()
    o_name = str(owned.get("customerName") or "").strip().lower()
    if c_name and o_name and (c_name == o_name or c_name in o_name or o_name in c_name):
        return True
    return False


def site_allowed_for_session(site: dict, sess_auth: dict, query: str = "") -> bool:
    role = (sess_auth or {}).get("role")
    if role == "staff":
        return True
    if not is_sensitive_site(site, query=query):
        return True
    if not (sess_auth or {}).get("authenticated"):
        return False
    owned_sites = (sess_auth or {}).get("sites") or []
    if not owned_sites:
        return False
    if site and any(_matches_owned_site(site, o) for o in owned_sites):
        return True
    if query:
        ql = query.strip().lower()
        return any(
            ql == str(o.get("cid") or "").lower()
            or ql in str(o.get("customerName") or "").lower()
            or ql == str(o.get("interface") or "").lower()
            for o in owned_sites
        )
    return False


# ---------- Client accounts (admin-managed) ----------
def _load_clients():
    items = store.load("client-accounts.json", None)
    if items is None:
        # Seed one default demo client account matching the login placeholder
        salt, h = _hash_password("demo1234")
        items = [{
            "id": "demo-meticulous",
            "email": "demo@meticulous.co.tz",
            "phone": "0700123456",
            "name": "Meticulous / Metropolitan Tanzania",
            "siteQuery": "Meticulous",
            "salt": salt,
            "hash": h,
            "createdBy": "system",
            "createdAt": int(time.time()),
        }]
        store.save("client-accounts.json", items)
    return items if isinstance(items, list) else []


def list_client_accounts():
    return [
        {k: v for k, v in c.items() if k not in ("salt", "hash")}
        for c in _load_clients()
    ]


def add_client_account(email: str, password: str, name: str, site_query: str, phone: str = "", by: str = "staff"):
    em = (email or "").strip().lower()
    ph = (phone or "").strip()
    nm = (name or "").strip()
    sq = (site_query or "").strip()
    if not (em or ph) or not password or not nm or not sq:
        return None
    items = _load_clients()
    if em and any((x.get("email") or "").lower() == em for x in items):
        return {"error": "An account with that email already exists."}
    salt, h = _hash_password(password)
    acc = {
        "id": secrets.token_hex(6),
        "email": em or None,
        "phone": ph or None,
        "name": nm,
        "siteQuery": sq,
        "salt": salt,
        "hash": h,
        "createdBy": by or "staff",
        "createdAt": int(time.time()),
    }
    items.append(acc)
    store.save("client-accounts.json", items)
    return {k: v for k, v in acc.items() if k not in ("salt", "hash")}


def remove_client_account(account_id: str) -> bool:
    items = _load_clients()
    new_items = [x for x in items if x.get("id") != account_id]
    if len(new_items) == len(items):
        return False
    store.save("client-accounts.json", new_items)
    return True


def _resolve_client_sites(site_query: str) -> list:
    terms = [t.strip() for t in (site_query or "").split(",") if t.strip()]
    seen = set()
    sites = []
    for term in terms:
        try:
            rows = liquidmatics.summarize_search_results(liquidmatics.search(term, 12))
            for r in rows:
                key = (r.get("cid") or "", r.get("interface") or "", r.get("customerName") or "")
                if key not in seen:
                    seen.add(key)
                    sites.append(r)
        except Exception:
            pass
    return sites


def customer_login(identifier: str, password: str):
    ident = (identifier or "").strip().lower()
    if not ident or not password:
        return {"ok": False, "error": "Please enter your email/phone and password."}
    for c in _load_clients():
        em = (c.get("email") or "").strip().lower()
        ph = (c.get("phone") or "").strip().lower()
        if ident in (em, ph) and ident:
            if _sha256(c["salt"], password) != c["hash"]:
                return {"ok": False, "error": "Invalid email/phone or password."}
            sites = _resolve_client_sites(c.get("siteQuery", ""))
            return {
                "ok": True,
                "identity": c["name"],
                "email": c.get("email"),
                "phone": c.get("phone"),
                "sites": sites,
            }
    return {"ok": False, "error": "Invalid email/phone or password."}


def staff_role_of(email: str) -> str:
    e = (email or "").lower()
    if e in config.LIQUID_MANAGERS:
        return "manager"
    if e in config.LIQUID_CTOS:
        return "cto"
    return "noc"


def is_manager_email(email: str) -> bool:
    return bool(email) and email.lower() in config.LIQUID_MANAGERS


def _try_local(identifier, password):
    idlc = identifier.strip().lower()
    for s in STAFF_ACCOUNTS:
        if s["email"].lower() == idlc:
            if _sha256(s["salt"], password) != s["hash"]:
                return {"ok": False, "error": "Invalid email or password."}
            return {"ok": True, "identity": s["name"], "email": s["email"],
                    "staffRole": staff_role_of(s["email"])}
    return None


def staff_login(identifier: str, password: str):
    """Local accounts first, then the monitoring system's /users/login."""
    if not identifier or not password:
        return {"ok": False, "error": "Missing credentials"}
    local = _try_local(identifier, password)
    if local:
        return local
    try:
        r = httpx.post(f"{config.LIQUIDMATICS_BASE}/users/login",
                       json={"email": identifier, "password": password}, timeout=20)
    except Exception:
        return {"ok": False, "error": "Could not reach the login service. Please try again."}
    if r.status_code != 200:
        return {"ok": False, "error": "Invalid email or password."}
    data = r.json() if r.content else {}
    if not data.get("token"):
        return {"ok": False, "error": "Login response was unexpected. Please try again."}
    name = data.get("name") or data.get("fullName") or (data.get("user") or {}).get("name") or identifier
    return {"ok": True, "identity": name, "email": identifier,
            "staffRole": staff_role_of(identifier), "token": data["token"]}


def customer_context_for_prompt(sess_auth: dict = None) -> str:
    """Per-session addendum for customers (either anonymous walk-in or logged-in)."""
    sess_auth = sess_auth or {}
    if sess_auth.get("authenticated"):
        identity = sess_auth.get("identity") or "Valued Customer"
        sites = sess_auth.get("sites") or []
        site_lines = []
        for idx, s in enumerate(sites, 1):
            parts = [
                s.get("customerName") or "Site",
                s.get("cid") or "",
                f"{s.get('type') or ''} {max(s.get('upMbps') or 0, s.get('downMbps') or 0) or ''} Mbps".strip(),
                s.get("area") or "",
                f"interface={s.get('interface')}" if s.get("interface") else "",
                f"ip={s.get('ip')}" if s.get("ip") else "",
            ]
            site_lines.append(f"  {idx}. " + " | ".join(p for p in parts if p))
        if len(sites) == 1:
            site_rule = (
                "This customer has ONLY ONE site location linked to their account:\n"
                + "\n".join(site_lines)
                + "\n- Do NOT ask them 'which site' or for their CID! Immediately use this site (call run_diagnosis directly when they ask about their connection or report an issue)."
            )
        elif len(sites) > 1:
            site_rule = (
                f"This customer has {len(sites)} site locations linked to their account:\n"
                + "\n".join(site_lines)
                + "\n- Do NOT ask them for a company name or CID. Only ask which of their listed site locations they need help with (unless they already named or hinted at it, e.g., city, area, speed, or branch)."
            )
        else:
            site_rule = "- No circuits were pre-loaded on their account; politely ask for their site name or CID if needed."
        return (
            "\n\n[SESSION CONTEXT]\n"
            f"Role: LOGGED-IN CUSTOMER — Account: {identity}\n"
            f"{site_rule}\n"
            "Tone: warm, natural human customer support without emojis. Mirror their language (Swahili/English).\n"
            "- Redact PPPoE usernames and full FTTH/residential IPs in replies (show last octet only, or omit).\n"
        )

    return (
        "\n\n[SESSION CONTEXT]\n"
        "Role: CUSTOMER (walk-in visitor — NOT logged in, no account linked).\n"
        "Tone: warm, natural human customer support without emojis. Mirror their language (Swahili/English).\n"
        "Rules for THIS session:\n"
        "- The chat UI HAS shown a welcome message inviting them to share a site name or CID.\n"
        "- Their first message is the answer to that welcome: a site name/CID -> search immediately; "
        "a greeting -> reply warmly in one natural sentence and ask for the site name or CID.\n"
        "- A CID can map to MORE THAN ONE circuit: when diagnosing, pass the chosen result's cid AND exact interfaceName "
        "(ipAddress for FTTH/GPON). If several sites match, list them cleanly by name, area, and service/speed and ask which one they mean — accept any natural answer (city/area like 'Dar', site name, speed, or number) without forcing a number.\n"
        "- If search_customer or run_diagnosis returns requiresLogin=true, politely explain that this site is protected/sensitive "
        "and requires signing in to their client account first (they can use the 'Sign in' button shown in the chat). Never reveal details of restricted sites.\n"
        "- Redact PPPoE usernames and full FTTH/residential IPs in replies (show last octet only, or omit).\n"
    )


def staff_context_for_prompt(identity: str) -> str:
    return (
        "\n\n[SESSION CONTEXT]\n"
        f"Role: STAFF (internal NOC/support engineer). Identity: {identity or 'unknown'}\n"
        "Be direct and technical but courteous. You MAY include PPPoE usernames, full IPs and BGP details. "
        "Open with: 'Which customer or site?'\n"
    )