"""Msaada - FastAPI backend serving the React chat UI.

One backend, three parts:
  * chat      - /api/chat, /api/chat/stream (IFM/Claude routing in router.py, tools below)
  * customer  - sessions, conversation list, feedback, optional login
  * NOC       - /api/noc/*: live hand-over queue, cases, roster, knowledge, sensitive sites, clients
"""
import os, re, json, time, uuid, hmac, asyncio, threading
from typing import Optional
from fastapi import FastAPI, HTTPException, Request, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

import config  # loads .env

# LLM routing (see router.py): LLM_PROVIDER = split | claude | ifm.
from router import run_turn, MODE as LLM_MODE
from prompts import NO_RETRIEVAL

import auth, conversations, itsm, knowledge, lesson, liquidmatics, mailer, roster, sessions, store, vectorstore, websearch

PORT = int(os.environ.get("PORT", "4040"))

app = FastAPI(title="Msaada")
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])

_CLIENT_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


# ---------------------------------------------------------------- sessions
def _guest_auth() -> dict:
    return {"role": "customer", "authenticated": False, "identity": "Guest", "email": None,
            "sites": [], "userKey": None, "loggedInAt": time.time()}


def get_session(sid):
    s = sessions.load(sid) if sessions.safe_sid(sid) else None
    if s is not None and not s.get("auth"):  # session file written by the pre-merge backend
        s["auth"] = _guest_auth()
    return s


def create_customer_session(client_id: str) -> str:
    return sessions.create(_guest_auth())


def _is_auth_session(a: dict) -> bool:
    if not a:
        return False
    if "authenticated" in a:
        return bool(a.get("authenticated"))
    return a.get("role") == "staff" or (a.get("role") == "customer" and bool(a.get("email")))


def _public_sites(a: dict):
    return [{"customerName": x.get("customerName"), "cid": x.get("cid"), "area": x.get("area"), "type": x.get("type")}
            for x in (a.get("sites") or [])]


# ---------------------------------------------------------------- Customer Portal access
# The portal backend (never the browser) calls this service with the shared key in the
# x-portal-key header and a `scope` listing the CIDs the signed-in customer owns. In that
# mode the bot can only see and diagnose those links. Portal sessions use ids starting
# with "p-"; nobody without the key can read, write or reset them.
PORTAL_CHAT_KEY = os.environ.get("PORTAL_CHAT_KEY", "")
PORTAL_PREFIX = "p-"


def _is_portal(req: Request) -> bool:
    given = req.headers.get("x-portal-key", "")
    return len(PORTAL_CHAT_KEY) >= 24 and hmac.compare_digest(given.encode(), PORTAL_CHAT_KEY.encode())


def _guard_sid(sid, portal: bool):
    """Portal sessions belong to the portal only, and the portal may only use portal sessions."""
    if str(sid or "").startswith(PORTAL_PREFIX) != portal:
        raise HTTPException(403, "forbidden")


def _guard_customer(req: Request, sid):
    """Browser-facing endpoints: never touch portal sessions."""
    if sid:
        _guard_sid(sid, _is_portal(req))


# ---------------------------------------------------------------- live-handover queue
def queue_upsert(sid, sess, **patch):
    with store.file_lock("live-queue"):
        q = store.load("live-queue.json", {})
        prev = q.get(sid, {})
        q[sid] = {"sid": sid, "identity": (sess.get("auth") or {}).get("identity") or prev.get("identity") or "Guest",
                  "reason": patch.get("reason", prev.get("reason") or sess.get("humanReason")),
                  "since": prev.get("since") or time.time() * 1000,
                  "handover": patch.get("handover", prev.get("handover", False)),
                  "agentName": patch.get("agentName", prev.get("agentName")),
                  "status": patch.get("status", prev.get("status", "waiting")),
                  "lastActivityAt": time.time() * 1000}
        store.save("live-queue.json", q)


def queue_remove(sid):
    with store.file_lock("live-queue"):
        q = store.load("live-queue.json", {})
        if sid in q:
            del q[sid]
            store.save("live-queue.json", q)


def push_agent_message(sess, agent_name, text):
    # Plain assistant turn: the model sees what the agent said, and visible_history() shows it.
    sess.setdefault("history", []).append({"role": "assistant", "content": text})
    sess["agentSeq"] = sess.get("agentSeq", 0) + 1
    sess.setdefault("agentFeed", []).append({"seq": sess["agentSeq"], "agentName": agent_name or "Support agent",
                                             "text": text, "ts": time.time() * 1000})
    sess["agentFeed"] = sess["agentFeed"][-200:]


# ---------------------------------------------------------------- staff auth
def auth_staff(request: Request, x_session_id=None, x_admin_token=None):
    sid = x_session_id or request.query_params.get("staff")
    if sessions.safe_sid(sid):
        s = sessions.load(sid)
        if s and (s.get("auth") or {}).get("role") == "staff":
            a = s["auth"]
            return {"agentName": a.get("identity") or "NOC agent",
                    "email": (a.get("email") or "").lower() or None,
                    "manager": bool(a.get("manager")), "staffRole": a.get("staffRole")}
    tok = x_admin_token or request.query_params.get("token")
    if config.ADMIN_TOKEN and tok and hmac.compare_digest(str(tok), config.ADMIN_TOKEN):
        return {"agentName": "NOC agent", "email": None, "manager": True, "staffRole": "manager"}
    return None


def _require_staff(request, x_session_id, x_admin_token):
    a = auth_staff(request, x_session_id, x_admin_token)
    if not a:
        raise HTTPException(401, "unauthorized")
    return a


# ---------------------------------------------------------------- tools
def _protected_reply(sess_auth, card, searching: bool):
    req_login = not bool(sess_auth.get("authenticated"))
    if req_login:
        card["requiresLogin"] = True
    msg = ("This site is marked as protected/sensitive and requires client sign-in to access."
           if req_login else "This protected site is not linked to your signed-in client account.")
    return req_login, msg


# Internal network detail the assistant must never reveal to customers (switches, neighbours, route instances, ports).
_INTERNAL_KEYS = {"switchName", "neighborSwitch", "routeInstance", "port", "switch_name", "neighbor_switch", "route_instance", "customer_port"}


def _strip_internal(x):
    if isinstance(x, dict):
        return {k: _strip_internal(v) for k, v in x.items() if k not in _INTERNAL_KEYS}
    if isinstance(x, list):
        return [_strip_internal(v) for v in x]
    return x


def _hide_infra(handler, sess_auth=None):
    """Customers never see our switches/nodes: remove those fields from tool results before the model sees them.
    NOC staff sessions keep the full detail. HIDE_INFRA=0 turns this off."""
    if os.environ.get("HIDE_INFRA", "1") == "0" or (sess_auth or {}).get("role") == "staff":
        return handler

    def wrapped(name, args, card):
        return _strip_internal(handler(name, args, card))

    return wrapped


def build_tool_handler(sess_auth, sid):
    def handler(name, args, card):
        if name == "search_customer":
            q = args.get("query", "")
            rows = liquidmatics.summarize_search_results(liquidmatics.search(q, args.get("limit", 8)))
            allowed, blocked = [], []
            for r in rows:
                (allowed if auth.site_allowed_for_session(r, sess_auth, query=q) else blocked).append(r)
            if blocked or (not rows and auth.is_sensitive_site(query=q) and sess_auth.get("role") != "staff"
                           and not sess_auth.get("authenticated")):
                req_login, msg = _protected_reply(sess_auth, card, True)
                return {"results": allowed, "restrictedCount": len(blocked) if blocked else 1,
                        "requiresLogin": req_login, "message": msg}
            return {"results": allowed}

        if name == "run_diagnosis":
            # Pin the exact circuit: fill missing fields from a live search, matching the
            # supplied interface first (a CID can span multiple circuits).
            site = None
            term = args.get("cid") or args.get("interfaceName") or args.get("ipAddress")
            try:
                if term:
                    rows = liquidmatics.summarize_search_results(liquidmatics.search(term, 12))
                    iface = (args.get("interfaceName") or "").lower()
                    ip = (args.get("ipAddress") or "").lower()
                    cid = (args.get("cid") or "").lower()
                    if iface:
                        site = next((r for r in rows if str(r.get("interface") or "").lower() == iface), None)
                    if not site and ip:
                        site = next((r for r in rows if str(r.get("ip") or "").lower() == ip), None)
                    if not site and cid:
                        cidrows = [r for r in rows if str(r.get("cid") or "").lower() == cid]
                        site = cidrows[0] if len(cidrows) == 1 else None
                    if site:
                        if not args.get("interfaceName") and site.get("interface"):
                            args["interfaceName"] = site["interface"]
                        if not args.get("ipAddress") and site.get("ip"):
                            args["ipAddress"] = site["ip"]
                        if not args.get("linkType") and site.get("type"):
                            args["linkType"] = site["type"]
                        if not args.get("capacityMbps"):
                            cap = max(site.get("upMbps") or 0, site.get("downMbps") or 0)
                            if cap:
                                args["capacityMbps"] = cap
            except Exception:
                pass
            candidate = site or {"cid": args.get("cid"), "interface": args.get("interfaceName"), "ip": args.get("ipAddress")}
            if not auth.site_allowed_for_session(candidate, sess_auth, query=term or ""):
                req_login, msg = _protected_reply(sess_auth, card, False)
                return {"error": "login_required", "requiresLogin": req_login, "message": msg}
            raw = liquidmatics.diagnose(args.get("interfaceName"), args.get("linkType"), args.get("ipAddress"))
            summary, chart = liquidmatics.summarize_diagnosis(raw, args.get("capacityMbps"))
            if chart["sent_mbps"] or chart["recv_mbps"]:
                card["chart"] = {"interface": args.get("interfaceName") or args.get("ipAddress"),
                                 "capacity_mbps": args.get("capacityMbps"),
                                 "sent_mbps": chart["sent_mbps"], "recv_mbps": chart["recv_mbps"]}
            return summary

        if name == "log_ticket":
            assignee = roster.pick_assignee()
            ticket = itsm.create_case(
                customer_name=args.get("customerName"), cid=args.get("cid"),
                contact=args.get("contact"), interface=args.get("interface"),
                summary=args.get("summary", ""), severity=args.get("severity", "medium"),
                pre_escalation_checks=args.get("preEscalationChecks"),
                logged_by=sess_auth.get("role", "customer"),
                logged_by_identity=sess_auth.get("identity"), session_id=sid,
                assignee_email=(assignee or {}).get("email"), assignee_name=(assignee or {}).get("name"))
            card["ticket"] = {"id": ticket["reference"], "reference": ticket["reference"],
                              "severity": ticket["severity"], "status": ticket["status"],
                              "assignedGroup": ticket["assignedGroup"]}
            if ticket["severity"] == "high":
                card["requestHuman"] = card.get("requestHuman") or {"reason": f"High-severity case {ticket['reference']}"}
            try:
                mailer.send_ticket_email(ticket)
            except Exception as e:
                print("mailer error:", e)
            try:  # so recall_similar_cases can find it later
                vectorstore.add(
                    doc_id=ticket["reference"],
                    text=f"{ticket.get('customerName') or ''} {ticket.get('cid') or ''} {ticket.get('summary') or ''}",
                    metadata={"customerName": ticket.get("customerName"), "cid": ticket.get("cid"),
                              "severity": ticket.get("severity"), "interface": ticket.get("interface")})
            except Exception as e:
                print("vectorstore add error:", e)
            return {"ok": True, "reference": ticket["reference"], "status": ticket["status"],
                    "assignedGroup": ticket["assignedGroup"]}

        if name == "recall_similar_cases":
            hits = vectorstore.search(args.get("query", ""), k=args.get("limit", 3))
            return {"hits": hits, "count": len(hits)}

        if name == "check_ticket_status":
            ref = (args.get("reference") or "").strip()
            if not ref:
                return {"found": False}
            c = itsm.find_by_reference(ref)
            if c and c.get("sessionId"):
                # Customers may only check cases from their own conversations.
                uk = sess_auth.get("userKey")
                own = {x["sid"] for x in conversations.load_index(uk)} | {sid} if uk else {sid}
                if c["sessionId"] not in own and sess_auth.get("role") != "staff":
                    return {"found": False, "message": "I can only look up a case logged in this chat."}
            return itsm.customer_safe_status(ref)

        if name == "request_human":
            card["requestHuman"] = {"reason": (args.get("reason") or "Customer needs a live agent.")[:240]}
            return {"ok": True, "queued": True}

        if name == "log_resolution":
            entry = {"at": int(time.time()), "sessionId": sid,
                     "customerName": args.get("customerName"), "cid": args.get("cid"),
                     "symptom": (args.get("symptom") or "")[:400],
                     "resolution": (args.get("resolution") or "")[:1200],
                     "linkType": args.get("linkType")}
            with store.file_lock("resolutions"):
                items = store.load("resolutions.json", [])
                items.append(entry)
                store.save("resolutions.json", items)
            try:
                knowledge.add_lesson(entry["symptom"], entry["resolution"],
                                     link_type=entry.get("linkType"), source="self-resolved", by="Msaada")
            except Exception:
                pass
            return {"ok": True, "recorded": True}

        if name == "search_knowledge":
            res = knowledge.search(args.get("query", ""), 5)
            return {"results": res, "count": len(res)}

        if name == "web_search":
            return websearch.search(args.get("query", ""), 5)

        return {"error": f"unknown tool {name}"}

    return handler


def _tkey(ref):
    """PT-000005 / CS11537699 / CS0011537699 -> ('PT','5') / ('CS','11537699'): zero padding and dashes do not matter."""
    m = re.search(r"([A-Za-z]{2,3})\D*0*(\d+)", str(ref or ""))
    return (m.group(1).upper(), m.group(2)) if m else None


def _make_scoped_handler(cids: set, sess: dict, sid: str, tickets: list = None):
    """Portal mode: limit the bot to the signed-in customer's own links."""
    refs = sess.setdefault("scopeRefs", [])  # interfaces / IPs of links found in this session
    # The portal already signed this customer in and gave us the CIDs they own, so the
    # protected-site rules treat them as a signed-in owner of exactly those circuits.
    portal_auth = {**_guest_auth(), "authenticated": True, "identity": "Portal customer",
                   "sites": [{"cid": c} for c in cids]}
    base = build_tool_handler(portal_auth, sid)

    def handler(name: str, args: dict, card: dict) -> dict:
        if name == "search_customer":
            results = liquidmatics.search(args.get("query", ""), limit=max(int(args.get("limit", 8) or 8), 25))
            mine = [r for r in results if str(r.get("cid") or "").strip().lower() in cids]
            for r in mine:
                for ref in (r.get("interface"), (r.get("data") or {}).get("ip")):
                    if ref and ref not in refs:
                        refs.append(ref)
            return {"results": liquidmatics.summarize_search_results(mine[:8])}

        if name == "run_diagnosis":
            ref_if, ref_ip = args.get("interfaceName"), args.get("ipAddress")
            if not ((ref_if and ref_if in refs) or (ref_ip and ref_ip in refs)):
                return {"error": "That link is not on this account. Search for one of your own links first."}
            return base(name, args, card)

        if name == "log_ticket":
            # The portal owns tickets (PT-xxxxxx, emailed to ServiceNow, replies synced back), so the
            # chatbot only hands over a draft. The portal creates the ticket when this turn finishes.
            cid = str(args.get("cid") or "").strip().lower()
            if not cid or cid not in cids:
                return {"error": "Ask which of the customer's circuits this is about, then call log_ticket again with its cid."}
            if card.get("ticketDraft"):
                return {"ok": True, "status": "already_submitted"}
            card["ticketDraft"] = {k: (str(args.get(k))[:1500] if args.get(k) else None) for k in
                                   ("customerName", "cid", "contact", "interface", "summary", "severity", "preEscalationChecks")}
            return {"ok": True, "status": "submitted",
                    "note": "The ticket is created for the customer automatically and its reference is shown under your "
                            "message. Say it has been submitted and the team will follow up. Do NOT invent a reference number."}

        if name == "check_ticket_status":
            # the customer's tickets live in the portal, which sends them with every message (scope.tickets)
            def view(t):
                return {k: t.get(k) for k in ("ref", "caseNumber", "subject", "category", "status", "lastUpdate", "latestSupportUpdate")}
            key = _tkey(args.get("reference"))
            if key:
                hit = next((t for t in tickets if key in (_tkey(t.get("ref")), _tkey(t.get("caseNumber")))), None)
                if hit:
                    return {"found": True, **view(hit),
                            "note": "status: open = being worked on; resolved = support proposed a fix and waits for the customer to accept or reject it in the portal; closed = finished. Relay it in plain, friendly language."}
                return {"found": False, "note": "No ticket with that reference on this customer's account. Ask them to re-check it (portal tickets look like PT-000123; support cases like CS0012345), or offer their most recent tickets.",
                        "recent": [view(t) for t in tickets[:5]]}
            return {"found": False, "recent": [view(t) for t in tickets[:5]],
                    "note": "No reference given: these are the customer's most recent tickets. Ask which one they mean."}

        if name == "search_knowledge":
            return base(name, args, card)

        if name == "recall_similar_cases":
            return {"hits": [], "count": 0}  # past cases belong to other customers

        if name == "request_human":
            # The portal runs its own live chat (socket.io); the widget starts it automatically.
            card["requestHuman"] = {"reason": (args.get("reason") or "Customer asked for a person.")[:240]}
            return {"ok": True,
                    "note": "The customer is being connected to a human agent automatically. Reply with ONE short sentence only, "
                            "e.g. 'Sure, connecting you to a human agent.' Do NOT ask for more details, do NOT mention buttons, "
                            "and do NOT say agents are unavailable."}

        return {"error": f"unknown tool {name}"}  # web_search / log_resolution are not available in portal chats

    return handler


# ---------------------------------------------------------------- chat helpers
_TOOL_STATUS = {
    "search_customer": "Searching for your account...",
    "run_diagnosis": "Running live diagnosis on your link - please wait...",
    "log_ticket": "Opening a support case for you...",
    "recall_similar_cases": "Checking similar past cases...",
    "check_ticket_status": "Checking your case status...",
    "request_human": "Connecting you to a support engineer...",
    "log_resolution": "Wrapping up...",
    "search_knowledge": "Checking our support guide...",
    "web_search": "Looking that up...",
}
_BG_TASKS: set = set()


def _trim_history(history, max_messages: int = 50) -> list:
    """Slice history to max_messages without leaving orphaned tool results.

    Every tool result must follow the tool call that produced it (history is stored in the
    canonical format, see history_format.py). A naive [-50:] slice can cut off the call and keep
    the result, causing a 400 error. Real user turns have plain-string content, so drop leading
    messages until the history starts on one.
    """
    h = history[-max_messages:]
    while h and not (h[0].get("role") == "user" and isinstance(h[0].get("content"), str)):
        h = h[1:]
    return h


def _merge_pending_user(history: list, message: str):
    """If the history ends with a user message (sent while a human agent was live and never
    answered by the model), fold it into this turn so models never see two user turns in a row."""
    h = list(history)
    if h and h[-1].get("role") == "user" and isinstance(h[-1].get("content"), str):
        message = h.pop()["content"] + "\n" + message
    return h, message


def _resolve_chat_session(req: Request, b: dict):
    """Returns (sid, session, portal)."""
    portal = _is_portal(req)
    sid = b.get("sessionId")
    if portal:
        if not str(sid or "").startswith(PORTAL_PREFIX) or not sessions.safe_sid(sid):
            raise HTTPException(403, "forbidden")
        s = get_session(sid)
        if not s:
            sessions.save(sid, {"history": [], "lastSeen": time.time(),
                                "auth": {**_guest_auth(), "identity": "Portal customer"}})
            s = get_session(sid)
        return sid, s, True
    _guard_sid(sid, False)
    s = get_session(sid)
    if not s:
        client_id = (b.get("clientId") or "").strip()
        if not _CLIENT_RE.match(client_id):
            return None, None, False
        sid = create_customer_session(client_id)
        s = get_session(sid)
    return sid, s, False


def _append_handover_message(sid: str, s: dict, message: str):
    hist = s.setdefault("history", [])
    if hist and hist[-1].get("role") == "user" and isinstance(hist[-1].get("content"), str):
        hist[-1]["content"] += "\n" + message
    else:
        hist.append({"role": "user", "content": message})
    s["lastSeen"] = time.time()
    sessions.save(sid, s)
    queue_upsert(sid, s, status="live")
    return {"sessionId": sid, "reply": None, "handover": True}


def _finalize_chat_turn(sid: str, s: dict, a: dict, reply, history: list, card: dict):
    s["history"] = _trim_history(history)
    s["lastSeen"] = time.time()
    uk = a.get("userKey")
    if _is_auth_session(a) and uk:
        conversations.touch(uk, sid, conversations.derive_title(s["history"]))
    if card.get("requestHuman") and not s.get("needsHuman"):
        s["needsHuman"] = True
        s["humanReason"] = card["requestHuman"]["reason"]
        queue_upsert(sid, s, reason=s["humanReason"], status="waiting")
    sessions.save(sid, s)
    return {"sessionId": sid, "reply": reply, "card": card,
            "needsHuman": bool(s.get("needsHuman")), "handover": bool(s.get("handover"))}


def _handler_for(s: dict, sid: str, portal: bool, b: dict):
    if not portal:
        return _hide_infra(build_tool_handler(s["auth"], sid), s["auth"])
    scope = b.get("scope") or {}
    cids = {str(c).strip().lower() for c in (scope.get("cids") or []) if c}
    if not cids:
        raise HTTPException(400, "scope.cids is required")
    tickets = [t for t in (scope.get("tickets") or []) if isinstance(t, dict)][:40]
    return _hide_infra(_make_scoped_handler(cids, s, sid, tickets))


# ================= CUSTOMER =================
@app.post("/api/session/start")
async def session_start(req: Request):
    b = await req.json()
    client_id = (b.get("clientId") or "").strip()
    if not _CLIENT_RE.match(client_id):
        return JSONResponse({"error": "bad_client"}, 400)
    sid = b.get("sessionId")
    _guard_customer(req, sid)
    s = get_session(sid)
    if s and (s.get("auth") or {}).get("role") == "customer":
        a = s["auth"]
        return {"sessionId": sid, "authenticated": _is_auth_session(a), "identity": a.get("identity"),
                "sites": _public_sites(a)}
    return {"sessionId": create_customer_session(client_id), "authenticated": False, "identity": "Guest", "sites": []}


@app.post("/api/chat")
async def api_chat(req: Request):
    b = await req.json()
    message = (b.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "empty message")
    sid, s, portal = _resolve_chat_session(req, b)
    if portal:
        raise HTTPException(403, "forbidden")  # portal sessions only use /api/chat/stream
    if not s:
        return JSONResponse({"error": "bad_client"}, 400)
    if s.get("handover"):
        return _append_handover_message(sid, s, message)

    a = s["auth"]
    try:
        # Learning: remember what customers ask (never from portal chats).
        try:
            vectorstore.add(doc_id=f"prompt-{sid}-{int(time.time())}", text=message,
                            metadata={"sessionId": sid, "ts": int(time.time()), "source": "user_prompt"})
        except Exception as e:
            print("vectorstore prompt add error:", e)
        hist, message = _merge_pending_user(s["history"], message)
        reply, history, card = await run_turn(hist, message, _hide_infra(build_tool_handler(a, sid), a))
        return _finalize_chat_turn(sid, s, a, reply, history, card)
    except Exception as e:
        print("chat error:", e)
        return JSONResponse({"error": str(e), "sessionId": sid}, 500)


@app.post("/api/chat/stream")
async def api_chat_stream(req: Request):
    b = await req.json()
    message = (b.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "empty message")
    sid, s, portal = _resolve_chat_session(req, b)
    if not s:
        return JSONResponse({"error": "bad_client"}, 400)

    sse_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    if s.get("handover"):
        res = _append_handover_message(sid, s, message)

        async def _handover_gen():
            yield f"data: {json.dumps({'type': 'done', **res})}\n\n"
        return StreamingResponse(_handover_gen(), media_type="text/event-stream", headers=sse_headers)

    a = s["auth"]
    base_handler = _handler_for(s, sid, portal, b)
    hist, message = _merge_pending_user(s["history"], message)
    queue: asyncio.Queue = asyncio.Queue()
    _DONE = object()

    async def _streaming_tool_handler(name: str, args: dict, card: dict) -> dict:
        if name in _TOOL_STATUS:
            await queue.put({"type": "status", "text": _TOOL_STATUS[name]})
        return await asyncio.to_thread(base_handler, name, args, card)

    result: dict = {}

    async def _run():
        if portal:
            NO_RETRIEVAL.set(True)  # other customers' past cases must not reach a portal customer
        try:
            reply, history, card = await run_turn(hist, message, _streaming_tool_handler)
            result.update(reply=reply, history=history, card=card)
        except Exception as e:
            result["error"] = str(e)
            print("chat stream error:", e)
        finally:
            await queue.put(_DONE)

    async def generate():
        task = asyncio.create_task(_run())
        _BG_TASKS.add(task)  # strong reference so the task is not garbage-collected mid-run
        task.add_done_callback(_BG_TASKS.discard)
        # Comment lines are ignored by the client's parser, but keep proxies (nginx etc.) from
        # closing a stream that has been silent while a model is thinking.
        yield ": open\n\n"
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=10)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if event is _DONE:
                break
            yield f"data: {json.dumps(event)}\n\n"

        try:
            if "error" in result:
                yield f"data: {json.dumps({'type': 'error', 'message': result['error'], 'sessionId': sid})}\n\n"
            else:
                res = _finalize_chat_turn(sid, s, a, result["reply"], result["history"], result["card"])
                yield f"data: {json.dumps({'type': 'done', **res}, default=str)}\n\n"
        except Exception as e:
            # Never abort a stream that has already started - the browser reports that as
            # ERR_INCOMPLETE_CHUNKED_ENCODING. Send a clean error event instead.
            print("chat stream finalize error:", repr(e))
            yield f"data: {json.dumps({'type': 'error', 'message': 'internal error'})}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream", headers=sse_headers)


@app.get("/api/history")
async def api_history(request: Request, sessionId: str = ""):
    _guard_customer(request, sessionId)
    s = get_session(sessionId)
    return {"messages": sessions.visible_history(s["history"]) if s else []}


@app.post("/api/reset")
async def api_reset(req: Request):
    b = await req.json()
    sid = b.get("sessionId")
    if sid:
        _guard_customer(req, sid)
        s = get_session(sid)
        if s:
            s["history"], s["agentFeed"] = [], []
            sessions.save(sid, s)
    return {"ok": True}


@app.get("/api/updates")
async def api_updates(request: Request, sessionId: str = "", after: int = 0):
    _guard_customer(request, sessionId)
    s = get_session(sessionId)
    if not s:
        return {"messages": [], "handover": False, "seq": 0}
    feed = [m for m in (s.get("agentFeed") or []) if m["seq"] > after]
    if s.get("agentSeq", 0) != s.get("readAgentSeq", 0):
        s["readAgentSeq"] = s.get("agentSeq", 0)
        sessions.save(sessionId, s)
    return {"messages": feed, "handover": bool(s.get("handover")),
            "agentName": s.get("agentName"), "seq": s.get("agentSeq", 0)}


@app.get("/api/conversations")
async def conv_list(request: Request, sessionId: str = ""):
    _guard_customer(request, sessionId)
    s = get_session(sessionId)
    if not s:
        return {"authenticated": False, "conversations": []}
    a = s["auth"]
    uk = a.get("userKey")
    if not _is_auth_session(a) or not uk:
        return {"authenticated": False, "conversations": []}
    if conversations.derive_title(s.get("history")):
        conversations.touch(uk, sessionId, conversations.derive_title(s["history"]))
    return {"current": sessionId, "authenticated": True, "conversations": conversations.listed(uk, sessions)}


@app.post("/api/conversations/new")
async def conv_new(req: Request):
    b = await req.json()
    _guard_customer(req, b.get("sessionId"))
    s = get_session(b.get("sessionId"))
    if not s:
        client_id = (b.get("clientId") or "").strip()
        if _CLIENT_RE.match(client_id):
            return {"ok": True, "sessionId": create_customer_session(client_id)}
        return JSONResponse({"error": "no_session"}, 400)
    return {"ok": True, "sessionId": sessions.create(dict(s["auth"]))}


def _conv_owner(b: dict, req: Request):
    _guard_customer(req, b.get("sessionId"))
    s = get_session(b.get("sessionId"))
    a = (s or {}).get("auth") or {}
    uk = a.get("userKey")
    return uk if (_is_auth_session(a) and uk) else None


@app.post("/api/conversations/rename")
async def conv_rename(req: Request):
    b = await req.json()
    uk = _conv_owner(b, req)
    if not uk:
        return JSONResponse({"error": "no_session"}, 400)
    ok = conversations.rename(uk, b.get("sid"), (b.get("title") or "").strip())
    return {"ok": True} if ok else JSONResponse({"error": "not_found"}, 404)


@app.post("/api/conversations/delete")
async def conv_delete(req: Request):
    b = await req.json()
    uk = _conv_owner(b, req)
    if not uk:
        return JSONResponse({"error": "no_session"}, 400)
    if not conversations.delete(uk, b.get("sid")):
        return JSONResponse({"error": "not_found"}, 404)
    tgt = sessions.load(b.get("sid"))
    if tgt:
        tgt["history"], tgt["agentFeed"] = [], []
        sessions.save(b.get("sid"), tgt)
    return {"ok": True}


@app.post("/api/feedback")
async def feedback(req: Request):
    b = await req.json()
    _guard_customer(req, b.get("sessionId"))
    s = get_session(b.get("sessionId"))
    rating = b.get("rating")
    if not s or rating not in ("up", "down"):
        return JSONResponse({"error": "bad_request"}, 400)
    with store.file_lock("feedback"):
        items = store.load("feedback.json", [])
        items.append({"at": int(time.time()), "sessionId": b.get("sessionId"), "rating": rating,
                      "botText": (b.get("botText") or "")[:1500] or None,
                      "userText": (b.get("userText") or "")[:1000] or None})
        store.save("feedback.json", items)
    return {"ok": True}


# ---------------------------------------------------------------- login (needed by the NOC console and protected sites)
@app.post("/api/auth/login")
async def customer_login(req: Request):
    b = await req.json()
    result = await asyncio.to_thread(auth.customer_login, (b.get("identifier") or "").strip(), b.get("password") or "")
    if not result.get("ok"):
        return JSONResponse({"ok": False, "error": result.get("error", "Invalid credentials")}, 401)
    ident_key = (result.get("email") or result.get("phone") or result["identity"]).lower()
    a = {"role": "customer", "authenticated": True, "identity": result["identity"],
         "email": result.get("email"), "phone": result.get("phone"), "sites": result.get("sites") or [],
         "userKey": f"customer:{ident_key}", "loggedInAt": time.time()}
    return {"ok": True, "sessionId": sessions.create(a), "identity": a["identity"], "sites": _public_sites(a)}


@app.post("/api/auth/logout")
async def customer_logout(req: Request):
    b = await req.json()
    client_id = (b.get("clientId") or "").strip()
    if not _CLIENT_RE.match(client_id):
        return JSONResponse({"error": "bad_client"}, 400)
    return {"ok": True, "sessionId": create_customer_session(client_id)}


@app.post("/api/auth/staff-login")
async def staff_login(req: Request):
    b = await req.json()
    result = await asyncio.to_thread(auth.staff_login, (b.get("identifier") or "").strip(), b.get("password") or "")
    if not result.get("ok"):
        return JSONResponse({"ok": False, "error": result.get("error", "Invalid credentials")}, 401)
    a = {"role": "staff", "authenticated": True, "staffRole": result.get("staffRole", "noc"),
         "identity": result["identity"], "email": result.get("email"), "token": result.get("token"),
         "loggedInAt": time.time()}
    a["manager"] = auth.is_manager_email(a.get("email") or "")
    a["userKey"] = f"staff:{(a.get('email') or a['identity']).lower()}"
    return {"ok": True, "sessionId": sessions.create(a), "identity": a["identity"],
            "staffRole": a["staffRole"], "manager": a["manager"]}


@app.get("/api/auth/me")
async def me(request: Request, sessionId: str = ""):
    _guard_customer(request, sessionId)
    s = get_session(sessionId)
    a = (s or {}).get("auth") or {}
    if not _is_auth_session(a):
        return {"authenticated": False, "role": a.get("role") or "customer", "identity": a.get("identity") or "Guest", "sites": []}
    return {"authenticated": True, "role": a["role"], "staffRole": a.get("staffRole"), "identity": a.get("identity"),
            "manager": bool(a.get("manager")), "sites": _public_sites(a)}


# ================= NOC (staff) =================

@app.get("/api/noc/queue")
async def noc_queue(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    items = []
    for e in store.load("live-queue.json", {}).values():
        s = sessions.load(e["sid"])
        vis = sessions.visible_history(s["history"]) if s else []
        last = vis[-1] if vis else None
        items.append({**e, "messageCount": len(vis),
                      "lastPreview": (("Customer: " if last and last["role"] == "user" else "Msaada: ") + last["text"][:120]) if last else None})
    items.sort(key=lambda x: (not x.get("handover"), -(x.get("lastActivityAt") or 0)))
    return {"queue": items}


@app.get("/api/noc/session/{sid}")
async def noc_session(sid: str, request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    s = sessions.load(sid)
    if not s:
        raise HTTPException(404)
    return {"sid": sid, "identity": (s.get("auth") or {}).get("identity", "Guest"),
            "needsHuman": bool(s.get("needsHuman")), "handover": bool(s.get("handover")),
            "agentName": s.get("agentName"), "reason": s.get("humanReason"),
            "transcript": sessions.visible_history(s["history"]), "agentSeq": s.get("agentSeq", 0)}


@app.post("/api/noc/takeover")
async def noc_takeover(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    s = sessions.load(b.get("sid"))
    if not s:
        raise HTTPException(404)
    s["handover"], s["needsHuman"] = True, True
    s["agentName"] = ag["agentName"][:60]
    sessions.save(b["sid"], s)
    queue_upsert(b["sid"], s, handover=True, agentName=s["agentName"], status="live")
    return {"ok": True}


@app.post("/api/noc/reply")
async def noc_reply(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    text = (b.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "empty")
    s = sessions.load(b.get("sid"))
    if not s:
        raise HTTPException(404)
    s["handover"], s["needsHuman"] = True, True
    s["agentName"] = ag["agentName"][:60]
    push_agent_message(s, s["agentName"], text)
    sessions.save(b["sid"], s)
    queue_upsert(b["sid"], s, handover=True, agentName=s["agentName"], status="live")
    return {"ok": True, "seq": s["agentSeq"]}


@app.post("/api/noc/release")
async def noc_release(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    s = sessions.load(b.get("sid"))
    if not s:
        raise HTTPException(404)
    note = (b.get("note") or "").strip()
    if note:
        push_agent_message(s, ag["agentName"], note)
    s["handover"], s["needsHuman"] = False, False
    sessions.save(b["sid"], s)
    queue_remove(b["sid"])
    return {"ok": True}


@app.post("/api/noc/suggest-lesson")
async def noc_suggest_lesson(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    s = sessions.load(b.get("sid"))
    if not s:
        raise HTTPException(404)
    transcript = "\n".join((("Customer" if m["role"] == "user" else "Agent/Assistant") + ": " + m["text"])
                           for m in sessions.visible_history(s["history"]))[:7000]
    if not transcript.strip():
        return {"ok": True, "lesson": dict(lesson.EMPTY)}
    return {"ok": True, "lesson": await lesson.draft(transcript)}


@app.post("/api/noc/presence")
async def noc_presence(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    if ag.get("email"):
        roster.ping(ag["email"], ag["agentName"])
    return {"ok": True, "active": roster.active_agents()}


@app.get("/api/noc/roster")
async def noc_roster_get(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    return {"roster": roster.get_roster(), "today": roster.today_key(),
            "canEdit": bool(ag.get("manager")), "active": roster.active_agents()}


@app.post("/api/noc/roster")
async def noc_roster_set(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    if not ag.get("manager"):
        raise HTTPException(403, "manager_only")
    b = await request.json()
    return {"ok": True, "roster": roster.set_roster(b.get("days") or {}, by=ag["agentName"])}


@app.post("/api/noc/schedule")
async def noc_schedule_upload(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    if not ag.get("manager"):
        raise HTTPException(403, "manager_only")
    b = await request.json()
    if not b.get("dataBase64"):
        raise HTTPException(400, "no_file")
    meta = roster.save_schedule_file(b.get("filename"), b["dataBase64"], by=ag["agentName"])
    return {"ok": True, "file": {"name": meta["name"], "at": meta["at"]}}


@app.get("/api/noc/schedule/file")
async def noc_schedule_file(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    p = roster.schedule_file_path()
    if not p:
        raise HTTPException(404, "no_schedule")
    return FileResponse(str(p))


@app.get("/api/noc/cases")
async def noc_cases(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    cases = sorted(itsm.list_cases(), key=lambda c: c.get("updatedAt", 0), reverse=True)
    return {"cases": cases, "me": {"email": ag.get("email"), "manager": ag.get("manager"), "agentName": ag["agentName"]},
            "followUpMinutes": config.FOLLOWUP_MINUTES}


@app.get("/api/noc/case/{ref}")
async def noc_case(ref: str, request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    c = itsm.find_by_reference(ref)
    if not c:
        raise HTTPException(404)
    return {"case": c}


@app.post("/api/noc/assign")
async def noc_assign(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    c = itsm.assign(b.get("reference"), email=(b.get("email") or "").lower() or None,
                    name=b.get("name") or b.get("email"), by=ag["agentName"])
    if not c:
        raise HTTPException(404)
    return {"ok": True, "case": c}


@app.post("/api/noc/case/{ref}/status")
async def case_status(ref: str, request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    status, note = b.get("status"), b.get("note")
    if status and status not in itsm.VALID_STATUSES:
        raise HTTPException(400, "invalid_status")
    updated = itsm.update_status(ref, status=status, note=note, by=ag["agentName"])
    if not updated:
        raise HTTPException(404)
    if status in ("Resolved", "Closed") and (note or "").strip():
        try:  # learning: the resolution note becomes a lesson for future chats
            knowledge.add_lesson(updated.get("summary") or f"Case {updated['reference']}",
                                 note.strip(), source=updated["reference"], by=ag["agentName"])
        except Exception:
            pass
    return {"ok": True, "ticket": updated}


@app.get("/api/noc/resolutions")
async def noc_resolutions(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    items = sorted(store.load("resolutions.json", []), key=lambda x: x.get("at", 0), reverse=True)
    return {"resolutions": items}


@app.post("/api/noc/knowledge")
async def knowledge_add(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    if b.get("type") == "lesson":
        e = knowledge.add_lesson(b.get("q"), b.get("a"), link_type=b.get("linkType"),
                                 source=b.get("source", "manual"), by=ag["agentName"])
    else:
        e = knowledge.add_faq(b.get("q"), b.get("a"), tags=b.get("tags"), by=ag["agentName"])
    if not e:
        raise HTTPException(400, "q and a required")
    return {"ok": True, "entry": e, "stats": knowledge.stats()}


@app.get("/api/noc/sensitive-sites")
async def noc_sensitive_sites_list(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    return {"sites": auth.list_sensitive_sites()}


@app.post("/api/noc/sensitive-sites")
async def noc_sensitive_sites_add(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    entry = auth.add_sensitive_site(b.get("pattern"), b.get("note"), by=ag["agentName"])
    if not entry:
        raise HTTPException(400, "pattern_required")
    return {"ok": True, "site": entry, "sites": auth.list_sensitive_sites()}


@app.delete("/api/noc/sensitive-sites/{rule_id}")
async def noc_sensitive_sites_del(rule_id: str, request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    if not auth.remove_sensitive_site(rule_id):
        raise HTTPException(404)
    return {"ok": True, "sites": auth.list_sensitive_sites()}


@app.get("/api/noc/clients")
async def noc_clients_list(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    return {"clients": auth.list_client_accounts()}


@app.post("/api/noc/clients")
async def noc_clients_add(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    ag = _require_staff(request, x_session_id, x_admin_token)
    b = await request.json()
    res = await asyncio.to_thread(auth.add_client_account, b.get("email"), b.get("password"), b.get("name"),
                                  b.get("siteQuery"), phone=b.get("phone"), by=ag["agentName"])
    if not res:
        raise HTTPException(400, "missing_fields")
    if res.get("error"):
        raise HTTPException(400, res["error"])
    return {"ok": True, "client": res, "clients": auth.list_client_accounts()}


@app.delete("/api/noc/clients/{account_id}")
async def noc_clients_del(account_id: str, request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    if not auth.remove_client_account(account_id):
        raise HTTPException(404)
    return {"ok": True, "clients": auth.list_client_accounts()}


@app.get("/api/admin/tickets")  # kept from the old backend; returns the new case records
async def api_admin_tickets(request: Request, token: str = "", x_admin_token: str = Header(None)):
    if not auth_staff(request, None, x_admin_token or token):
        raise HTTPException(401, "unauthorized")
    return {"tickets": itsm.list_cases()}


# ---------------------------------------------------------------- health
@app.get("/healthz")
@app.get("/api/healthz")
async def healthz():
    return {"ok": True, "service": "msaada", "llm": LLM_MODE, "knowledge": knowledge.stats()}


# ---------------------------------------------------------------- follow-up watchdog
def _watchdog():
    while True:
        try:
            now = int(time.time())
            for c in itsm.due_for_follow_up(config.FOLLOWUP_MINUTES * 60):
                if now - c.get("lastFollowUpAlertAt", 0) < config.FOLLOWUP_MINUTES * 60:
                    continue
                itsm.mark_follow_up_alerted(c["reference"])
                try:
                    mailer.send_ticket_email({**c, "summary": (
                        f"[FOLLOW-UP DUE] No update on {c['reference']} for over {config.FOLLOWUP_MINUTES} min. "
                        f"Assignee: {c.get('assigneeName') or 'unassigned'}. Original: {(c.get('summary') or '')[:300]}")})
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(300)


_wd_lock_fh = None


@app.on_event("startup")
def _start_watchdog():
    """With several uvicorn workers only the one that gets the lock runs the watchdog."""
    global _wd_lock_fh
    try:
        import fcntl
        _wd_lock_fh = open(config.DATA_DIR / ".watchdog.lock", "a")
        fcntl.flock(_wd_lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:
        pass
    except OSError:
        return  # another worker already owns it
    threading.Thread(target=_watchdog, daemon=True).start()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
