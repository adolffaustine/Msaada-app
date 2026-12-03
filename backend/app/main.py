"""FastAPI app v2 — anonymous customer chat (no login) + /staff console APIs."""
import re
import json
import time
import asyncio
import threading
from fastapi import FastAPI, Request, HTTPException, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from . import (config, auth, liquidmatics, sessions, conversations, itsm,
               knowledge, roster, websearch, mailer, claude_agent, store)

app = FastAPI(title="Msaada")
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])

_CLIENT_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


# ---------- sessions ----------
def get_session(sid):
    return sessions.load(sid) if sessions.safe_sid(sid) else None


def create_customer_session(client_id: str) -> str:
    a = {"role": "customer", "authenticated": False, "identity": "Guest", "email": None,
         "sites": [], "userKey": None, "loggedInAt": time.time()}
    return sessions.create(a)


# ---------- live-handover queue ----------
def queue_upsert(sid, sess, **patch):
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
    q = store.load("live-queue.json", {})
    if sid in q:
        del q[sid]
        store.save("live-queue.json", q)


def push_agent_message(sess, agent_name, text):
    sess.setdefault("history", []).append({"role": "assistant", "content": [{"type": "text", "text": text}],
                                           "human": True, "agentName": agent_name or "Support agent"})
    sess["agentSeq"] = sess.get("agentSeq", 0) + 1
    sess.setdefault("agentFeed", []).append({"seq": sess["agentSeq"], "agentName": agent_name or "Support agent",
                                             "text": text, "ts": time.time() * 1000})
    sess["agentFeed"] = sess["agentFeed"][-200:]


# ---------- staff auth ----------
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
    if config.ADMIN_TOKEN and tok == config.ADMIN_TOKEN:
        return {"agentName": "NOC agent", "email": None, "manager": True, "staffRole": "manager"}
    return None


def _require_staff(request, x_session_id, x_admin_token):
    a = auth_staff(request, x_session_id, x_admin_token)
    if not a:
        raise HTTPException(401, "unauthorized")
    return a


# ---------- tool handler ----------
def build_tool_handler(sess_auth, sid):
    def handler(name, args, card):
        if name == "search_customer":
            q = args.get("query", "")
            rows = liquidmatics.summarize_search_results(
                liquidmatics.search(q, args.get("limit", 8)))
            allowed = []
            blocked = []
            for r in rows:
                if auth.site_allowed_for_session(r, sess_auth, query=q):
                    allowed.append(r)
                else:
                    blocked.append(r)
            if blocked or (not rows and auth.is_sensitive_site(query=q) and sess_auth.get("role") != "staff" and not sess_auth.get("authenticated")):
                req_login = not bool(sess_auth.get("authenticated"))
                if req_login:
                    card["requiresLogin"] = True
                return {
                    "results": allowed,
                    "restrictedCount": len(blocked) if blocked else 1,
                    "requiresLogin": req_login,
                    "message": (
                        "This site is marked as protected/sensitive and requires client sign-in to access."
                        if req_login else
                        "This protected site is not linked to your signed-in client account."
                    ),
                }
            return {"results": allowed}

        if name == "run_diagnosis":
            # Pin the exact circuit: fill missing fields from a live search, matching
            # the supplied interface first (a CID can span multiple circuits).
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
            candidate = site or {
                "cid": args.get("cid"),
                "interface": args.get("interfaceName"),
                "ip": args.get("ipAddress"),
            }
            if not auth.site_allowed_for_session(candidate, sess_auth, query=term or ""):
                req_login = not bool(sess_auth.get("authenticated"))
                if req_login:
                    card["requiresLogin"] = True
                return {
                    "error": "login_required",
                    "requiresLogin": req_login,
                    "message": (
                        "This site is marked as protected/sensitive. Please sign in to your client account to run diagnostics."
                        if req_login else
                        "This protected site is not linked to your signed-in client account."
                    ),
                }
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
            except Exception:
                pass
            return {"ok": True, "reference": ticket["reference"], "status": ticket["status"],
                    "assignedGroup": ticket["assignedGroup"]}

        if name == "check_ticket_status":
            ref = (args.get("reference") or "").strip()
            if not ref:
                return {"found": False}
            c = itsm.find_by_reference(ref)
            if c and c.get("sessionId"):
                # Anonymous customers may only check cases from their own conversations.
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


# ================= CUSTOMER (no login by default; optional login for sensitive sites & history) =================
def _is_auth_session(a: dict) -> bool:
    if not a:
        return False
    if "authenticated" in a:
        return bool(a.get("authenticated"))
    return a.get("role") == "staff" or (a.get("role") == "customer" and bool(a.get("email")))


@app.post("/api/session/start")
async def session_start(req: Request):
    b = await req.json()
    client_id = (b.get("clientId") or "").strip()
    if not _CLIENT_RE.match(client_id):
        return JSONResponse({"error": "bad_client"}, 400)
    sid = b.get("sessionId")
    s = get_session(sid)
    if s and (s.get("auth") or {}).get("role") == "customer":
        a = s.get("auth") or {}
        return {
            "sessionId": sid,
            "authenticated": _is_auth_session(a),
            "identity": a.get("identity"),
            "sites": [{"customerName": x.get("customerName"), "cid": x.get("cid"), "area": x.get("area"), "type": x.get("type")}
                      for x in (a.get("sites") or [])],
        }
    new_sid = create_customer_session(client_id)
    return {"sessionId": new_sid, "authenticated": False, "identity": "Guest", "sites": []}


def _resolve_chat_session(b: dict):
    sid = b.get("sessionId")
    s = get_session(sid)
    if not s:
        client_id = (b.get("clientId") or "").strip()
        if not _CLIENT_RE.match(client_id):
            return None, None
        sid = create_customer_session(client_id)
        s = get_session(sid)
    return sid, s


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


def _finalize_chat_turn(sid: str, s: dict, a: dict, reply: str, history: list, card: dict):
    s["history"] = history[-50:]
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


@app.post("/api/chat")
async def chat(req: Request):
    b = await req.json()
    message = (b.get("message") or "").strip()
    if not message:
        return JSONResponse({"error": "empty message"}, 400)
    sid, s = _resolve_chat_session(b)
    if not s:
        return JSONResponse({"error": "bad_client"}, 400)
    if s.get("handover"):
        return _append_handover_message(sid, s, message)

    try:
        a = s["auth"]
        handler = build_tool_handler(a, sid)
        ctx = auth.staff_context_for_prompt(a.get("identity")) if a.get("role") == "staff" \
            else auth.customer_context_for_prompt(a)
        reply, history, card = await asyncio.to_thread(claude_agent.run_turn, s["history"], message, handler, ctx)
        return _finalize_chat_turn(sid, s, a, reply, history, card)
    except Exception as e:
        return JSONResponse({"error": str(e), "sessionId": sid}, 500)


@app.post("/api/chat/stream")
async def chat_stream(req: Request):
    b = await req.json()
    message = (b.get("message") or "").strip()
    if not message:
        return JSONResponse({"error": "empty message"}, 400)
    sid, s = _resolve_chat_session(b)
    if not s:
        return JSONResponse({"error": "bad_client"}, 400)
    if s.get("handover"):
        res = _append_handover_message(sid, s, message)
        async def _handover_gen():
            yield f"data: {json.dumps({'type': 'done', **res})}\n\n"
        return StreamingResponse(_handover_gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    a = s["auth"]
    handler = build_tool_handler(a, sid)
    ctx = auth.staff_context_for_prompt(a.get("identity")) if a.get("role") == "staff" \
        else auth.customer_context_for_prompt(a)
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()

    def emit(evt: dict):
        loop.call_soon_threadsafe(q.put_nowait, evt)

    def worker():
        try:
            reply, history, card = claude_agent.run_turn(s["history"], message, handler, ctx, on_event=emit)
            res = _finalize_chat_turn(sid, s, a, reply, history, card)
            emit({"type": "done", **res})
        except Exception as e:
            emit({"type": "error", "error": str(e), "sessionId": sid})
        finally:
            loop.call_soon_threadsafe(q.put_nowait, None)

    threading.Thread(target=worker, daemon=True).start()

    async def event_gen():
        while True:
            evt = await q.get()
            if evt is None:
                break
            yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/history")
async def history(sessionId: str = ""):
    s = get_session(sessionId)
    return {"messages": sessions.visible_history(s["history"]) if s else []}


@app.get("/api/updates")
async def updates(sessionId: str = "", after: int = 0):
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
async def conv_list(sessionId: str = ""):
    s = get_session(sessionId)
    if not s:
        return {"authenticated": False, "conversations": []}
    a = s.get("auth") or {}
    uk = a.get("userKey")
    if not _is_auth_session(a) or not uk:
        return {"authenticated": False, "conversations": []}
    if conversations.derive_title(s.get("history")):
        conversations.touch(uk, sessionId, conversations.derive_title(s["history"]))
    return {"current": sessionId, "authenticated": True, "conversations": conversations.listed(uk, sessions)}


@app.post("/api/conversations/new")
async def conv_new(req: Request):
    b = await req.json()
    s = get_session(b.get("sessionId"))
    if not s:
        client_id = (b.get("clientId") or "").strip()
        if _CLIENT_RE.match(client_id):
            return {"ok": True, "sessionId": create_customer_session(client_id)}
        return JSONResponse({"error": "no_session"}, 400)
    sid = sessions.create(dict(s["auth"]))
    return {"ok": True, "sessionId": sid}


@app.post("/api/conversations/rename")
async def conv_rename(req: Request):
    b = await req.json()
    s = get_session(b.get("sessionId"))
    a = (s or {}).get("auth") or {}
    uk = a.get("userKey")
    if not _is_auth_session(a) or not uk:
        return JSONResponse({"error": "no_session"}, 400)
    ok = conversations.rename(uk, b.get("sid"), (b.get("title") or "").strip())
    return {"ok": True} if ok else JSONResponse({"error": "not_found"}, 404)


@app.post("/api/conversations/delete")
async def conv_delete(req: Request):
    b = await req.json()
    s = get_session(b.get("sessionId"))
    a = (s or {}).get("auth") or {}
    uk = a.get("userKey")
    if not _is_auth_session(a) or not uk:
        return JSONResponse({"error": "no_session"}, 400)
    if not conversations.delete(uk, b.get("sid")):
        return JSONResponse({"error": "not_found"}, 404)
    tgt = sessions.load(b.get("sid"))
    if tgt:
        tgt["history"] = []
        tgt["agentFeed"] = []
        sessions.save(b.get("sid"), tgt)
    return {"ok": True}


@app.post("/api/feedback")
async def feedback(req: Request):
    b = await req.json()
    s = get_session(b.get("sessionId"))
    rating = b.get("rating")
    if not s or rating not in ("up", "down"):
        return JSONResponse({"error": "bad_request"}, 400)
    items = store.load("feedback.json", [])
    items.append({"at": int(time.time()), "sessionId": b.get("sessionId"), "rating": rating,
                  "botText": (b.get("botText") or "")[:1500] or None,
                  "userText": (b.get("userText") or "")[:1000] or None})
    store.save("feedback.json", items)
    return {"ok": True}


@app.post("/api/auth/login")
async def customer_login(req: Request):
    b = await req.json()
    result = auth.customer_login((b.get("identifier") or "").strip(), b.get("password") or "")
    if not result.get("ok"):
        return JSONResponse({"ok": False, "error": result.get("error", "Invalid credentials")}, 401)
    ident_key = (result.get("email") or result.get("phone") or result["identity"]).lower()
    a = {
        "role": "customer",
        "authenticated": True,
        "identity": result["identity"],
        "email": result.get("email"),
        "phone": result.get("phone"),
        "sites": result.get("sites") or [],
        "userKey": f"customer:{ident_key}",
        "loggedInAt": time.time(),
    }
    sid = sessions.create(a)
    return {
        "ok": True,
        "sessionId": sid,
        "identity": a["identity"],
        "sites": [{"customerName": x.get("customerName"), "cid": x.get("cid"), "area": x.get("area"), "type": x.get("type")}
                  for x in a["sites"]],
    }


@app.post("/api/auth/logout")
async def customer_logout(req: Request):
    b = await req.json()
    client_id = (b.get("clientId") or "").strip()
    if not _CLIENT_RE.match(client_id):
        return JSONResponse({"error": "bad_client"}, 400)
    return {"ok": True, "sessionId": create_customer_session(client_id)}


# ================= STAFF =================
@app.post("/api/auth/staff-login")
async def staff_login(req: Request):
    b = await req.json()
    result = auth.staff_login((b.get("identifier") or "").strip(), b.get("password") or "")
    if not result.get("ok"):
        return JSONResponse({"ok": False, "error": result.get("error", "Invalid credentials")}, 401)
    a = {"role": "staff", "authenticated": True, "staffRole": result.get("staffRole", "noc"), "identity": result["identity"],
         "email": result.get("email"), "token": result.get("token"), "loggedInAt": time.time()}
    a["manager"] = auth.is_manager_email(a.get("email") or "")
    a["userKey"] = f"staff:{(a.get('email') or a['identity']).lower()}"
    sid = sessions.create(a)
    return {"ok": True, "sessionId": sid, "identity": a["identity"],
            "staffRole": a["staffRole"], "manager": a["manager"]}


@app.get("/api/auth/me")
async def me(sessionId: str = ""):
    s = get_session(sessionId)
    a = (s or {}).get("auth") or {}
    if not _is_auth_session(a):
        return {"authenticated": False, "role": a.get("role") or "customer", "identity": a.get("identity") or "Guest", "sites": []}
    return {
        "authenticated": True,
        "role": a["role"],
        "staffRole": a.get("staffRole"),
        "identity": a.get("identity"),
        "manager": bool(a.get("manager")),
        "sites": [{"customerName": x.get("customerName"), "cid": x.get("cid"), "area": x.get("area"), "type": x.get("type")}
                  for x in (a.get("sites") or [])],
    }


@app.get("/api/noc/queue")
async def noc_queue(request: Request, x_session_id: str = Header(None), x_admin_token: str = Header(None)):
    _require_staff(request, x_session_id, x_admin_token)
    q = store.load("live-queue.json", {})
    items = []
    for e in q.values():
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
    s["handover"] = True
    s["needsHuman"] = True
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
    s["handover"] = True
    s["needsHuman"] = True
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
    s["handover"] = False
    s["needsHuman"] = False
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
        return {"ok": True, "lesson": {"symptom": "", "resolution": "", "linkType": None}}
    lesson = await asyncio.to_thread(claude_agent.draft_lesson, transcript)
    return {"ok": True, "lesson": lesson}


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
    return {"cases": cases, "me": {"email": ag.get("email"), "manager": ag.get("manager"),
                                   "agentName": ag["agentName"]},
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
        try:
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
    res = auth.add_client_account(
        b.get("email"), b.get("password"), b.get("name"), b.get("siteQuery"),
        phone=b.get("phone"), by=ag["agentName"],
    )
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


@app.get("/api/healthz")
async def healthz():
    return {
        "ok": True,
        "service": "msaada",
        "knowledge": knowledge.stats(),
        "llm": {
            "provider": config.LLM_PROVIDER,
            "anthropicConfigured": bool(config.ANTHROPIC_API_KEY),
            "openrouterConfigured": bool(config.OPENROUTER_API_KEY),
        },
    }


# ---------- follow-up watchdog ----------
def _watchdog():
    while True:
        try:
            now = int(time.time())
            for c in itsm.due_for_follow_up(config.FOLLOWUP_MINUTES * 60):
                if now - c.get("lastFollowUpAlertAt", 0) < config.FOLLOWUP_MINUTES * 60:
                    continue
                itsm.mark_follow_up_alerted(c["reference"])
                try:
                    mailer.send_ticket_email({**c, "summary": f"[FOLLOW-UP DUE] No update on {c['reference']} for over "
                                              f"{config.FOLLOWUP_MINUTES} min. Assignee: {c.get('assigneeName') or 'unassigned'}. "
                                              f"Original: {(c.get('summary') or '')[:300]}"})
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(300)


@app.on_event("startup")
def _start_watchdog():
    threading.Thread(target=_watchdog, daemon=True).start()