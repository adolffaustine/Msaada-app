"""Msaada — FastAPI backend serving the React chat UI."""
import os, json, time, uuid
from pathlib import Path
from typing import Optional
import asyncio
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from dotenv import load_dotenv

load_dotenv()

# LLM routing (see router.py): LLM_PROVIDER = split | claude | ifm.
# split = IFM for simple turns (greetings, customer lookup), Claude for diagnosis/advice/tickets.
from router import run_turn, visible_history, MODE as LLM_MODE

from liquidmatics import search, diagnose, summarize_search_results, summarize_diagnosis
from sessions import get_session, save_session
from tickets import load_tickets, save_tickets, append_ticket
from mailer import send_ticket_email
import vectorstore

PORT = int(os.environ.get("PORT", "4040"))
DATA_DIR = Path(os.environ.get("APP_DATA_DIR", "./data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
ADMIN_TOKEN = os.environ.get("APP_ADMIN_TOKEN", "")

app = FastAPI(title="Msaada")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://chatbot.liquidmatics.co.tz",
        "https://chatbot.liquidmatics.co.tz",
        "http://localhost",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _tool_handler(name: str, args: dict, card: dict) -> dict:
    """Dispatch tool calls invoked by the LLM."""
    if name == "search_customer":
        results = search(args.get("query", ""), limit=args.get("limit", 8))
        return {"results": summarize_search_results(results)}

    if name == "run_diagnosis":
        raw = diagnose(
            interface_name=args.get("interfaceName"),
            link_type=args.get("linkType"),
            ip_address=args.get("ipAddress"),
        )
        summary, chart = summarize_diagnosis(raw, capacity_mbps=args.get("capacityMbps"))
        link_type = (args.get("linkType") or "").upper()
        if link_type not in ("FTTH", "GPON"):
            card["chart"] = {
                "interface": args.get("interfaceName") or args.get("ipAddress"),
                "capacity_mbps": args.get("capacityMbps"),
                "sent_mbps": chart["sent_mbps"],
                "recv_mbps": chart["recv_mbps"],
            }
        return summary

    if name == "log_ticket":
        ticket = {
            "id": str(uuid.uuid4())[:8],
            "createdAt": int(time.time()),
            "customerName": args.get("customerName"),
            "cid": args.get("cid"),
            "contact": args.get("contact"),
            "interface": args.get("interface"),
            "summary": args.get("summary", ""),
            "severity": args.get("severity", "medium"),
        }
        append_ticket(ticket)
        card["ticket"] = {"id": ticket["id"], "severity": ticket["severity"]}
        try:
            send_ticket_email(ticket)
        except Exception as e:
            print("mailer error:", e)
        try:
            embedded_text = f"{ticket.get('customerName','')} {ticket.get('cid','')} {ticket.get('summary','')}"
            vectorstore.add(
                doc_id=ticket["id"],
                text=embedded_text,
                metadata={
                    "customerName": ticket.get("customerName"),
                    "cid": ticket.get("cid"),
                    "severity": ticket.get("severity"),
                    "interface": ticket.get("interface"),
                },
            )
        except Exception as e:
            print("vectorstore add error:", e)
        return {"ok": True, "ticketId": ticket["id"]}

    if name == "recall_similar_cases":
        query = args.get("query", "")
        k = args.get("limit", 3)
        hits = vectorstore.search(query, k=k)
        return {"hits": hits, "count": len(hits)}

    return {"error": f"unknown tool {name}"}


# ---- Customer Portal access ------------------------------------------------------------
# The portal backend (never the browser) calls this service with the shared key in the
# x-portal-key header and a `scope` listing the CIDs the signed-in customer owns. In that
# mode the bot can only see and diagnose those links. Portal sessions use ids starting
# with "p-"; nobody without the key can read, write or reset them.
PORTAL_CHAT_KEY = os.environ.get("PORTAL_CHAT_KEY", "")
PORTAL_PREFIX = "p-"


def _is_portal(req: Request) -> bool:
    import hmac
    given = req.headers.get("x-portal-key", "")
    return len(PORTAL_CHAT_KEY) >= 24 and hmac.compare_digest(given.encode(), PORTAL_CHAT_KEY.encode())


def _guard_sid(sid: str, portal: bool):
    """Portal sessions belong to the portal only, and the portal may only use portal sessions."""
    if str(sid or "").startswith(PORTAL_PREFIX) != portal:
        raise HTTPException(403, "forbidden")


def _make_scoped_handler(cids: set, sess: dict):
    """Tool handler that limits the bot to the customer's own links."""
    refs = sess.setdefault("scopeRefs", [])  # interfaces / IPs of links found in this session

    def handler(name: str, args: dict, card: dict) -> dict:
        if name == "search_customer":
            results = search(args.get("query", ""), limit=max(int(args.get("limit", 8) or 8), 25))
            mine = [r for r in results if str(r.get("cid") or "").strip().lower() in cids]
            for r in mine:
                for ref in (r.get("interface"), (r.get("data") or {}).get("ip")):
                    if ref and ref not in refs:
                        refs.append(ref)
            return {"results": summarize_search_results(mine[:8])}

        if name == "run_diagnosis":
            ref_if, ref_ip = args.get("interfaceName"), args.get("ipAddress")
            if not ((ref_if and ref_if in refs) or (ref_ip and ref_ip in refs)):
                return {"error": "That link is not on this account. Search for one of your own links first."}
            return _tool_handler(name, args, card)

        if name == "log_ticket":
            cid = str(args.get("cid") or "").strip().lower()
            if cid and cid not in cids:
                return {"error": "That circuit is not on this account."}
            return _tool_handler(name, args, card)

        if name == "recall_similar_cases":
            return {"hits": [], "count": 0}  # past cases belong to other customers

        return {"error": f"unknown tool {name}"}

    return handler


def _trim_history(history, max_messages: int = 50) -> list:
    """Slice history to max_messages without leaving orphaned tool results.

    Every tool result must follow the tool call that produced it (history is
    stored in the canonical format, see history_format.py). A naive [-50:] slice can cut off the call and keep the result,
    causing a 400 error. Real user turns always have plain-string content, so
    drop leading messages until the history starts on one.
    """
    h = history[-max_messages:]
    while h and not (h[0].get("role") == "user" and isinstance(h[0].get("content"), str)):
        h = h[1:]
    return h


@app.post("/api/chat")
async def api_chat(req: Request):
    body = await req.json()
    sid = body.get("sessionId") or str(uuid.uuid4())
    message = (body.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "empty message")

    _guard_sid(sid, False)  # portal sessions only use /api/chat/stream
    if _is_portal(req):
        raise HTTPException(403, "forbidden")

    sess = get_session(sid)

    # Store the user prompt in the vectorstore for learning
    try:
        vectorstore.add(
            doc_id=f"prompt-{sid}-{int(time.time())}",
            text=message,
            metadata={
                "sessionId": sid,
                "ts": int(time.time()),
                "source": "user_prompt"
            }
        )
    except Exception as e:
        print("vectorstore prompt add error:", e)

    try:
        reply, history, card = await run_turn(sess["history"], message, _tool_handler)

        # Store the assistant's response in the vectorstore for learning
        try:
            vectorstore.add(
                doc_id=f"response-{sid}-{int(time.time())}",
                text=reply,
                metadata={
                    "sessionId": sid,
                    "ts": int(time.time()),
                    "source": "assistant_response"
                }
            )
        except Exception as e:
            print("vectorstore response add error:", e)

        sess["history"] = _trim_history(history)
        sess["lastSeen"] = int(time.time())
        save_session(sid, sess)
        return {"sessionId": sid, "reply": reply, "card": card}
    except Exception as e:
        print("chat error:", e)
        raise HTTPException(500, str(e))


_BG_TASKS: set = set()

_TOOL_STATUS = {
    "search_customer": "Searching for your account...",
    "run_diagnosis": "Running live diagnosis on your link — please wait...",
    "log_ticket": "Logging your support ticket...",
    "recall_similar_cases": "Checking similar past cases...",
}


@app.post("/api/chat/stream")
async def api_chat_stream(req: Request):
    body = await req.json()
    sid = body.get("sessionId") or str(uuid.uuid4())
    message = (body.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "empty message")

    portal = _is_portal(req)
    _guard_sid(sid, portal)
    sess = get_session(sid)

    base_handler = _tool_handler
    if portal:
        scope = body.get("scope") or {}
        cids = {str(c).strip().lower() for c in (scope.get("cids") or []) if c}
        if not cids:
            raise HTTPException(400, "scope.cids is required")
        base_handler = _make_scoped_handler(cids, sess)

    queue: asyncio.Queue = asyncio.Queue()
    _DONE = object()

    async def _streaming_tool_handler(name: str, args: dict, card: dict) -> dict:
        if name in _TOOL_STATUS:
            await queue.put({"type": "status", "text": _TOOL_STATUS[name]})
        return await asyncio.to_thread(base_handler, name, args, card)

    result: dict = {}

    async def _run():
        try:
            reply, history, card = await run_turn(sess["history"], message, _streaming_tool_handler)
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
        # Comment lines are ignored by the client's parser, but keep proxies (nginx etc.)
        # from closing a stream that has been silent while a model is thinking.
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
                yield f"data: {json.dumps({'type': 'error', 'message': result['error']})}\n\n"
            else:
                sess["history"] = _trim_history(result["history"])
                sess["lastSeen"] = int(time.time())
                save_session(sid, sess)
                payload = {'type': 'done', 'sessionId': sid, 'reply': result['reply'], 'card': result['card']}
                yield f"data: {json.dumps(payload, default=str)}\n\n"
        except Exception as e:
            # Never abort a stream that has already started - the browser reports that as
            # ERR_INCOMPLETE_CHUNKED_ENCODING. Send a clean error event instead.
            print("chat stream finalize error:", repr(e))
            yield f"data: {json.dumps({'type': 'error', 'message': 'internal error'})}\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/history")
async def api_history(sessionId: str, request: Request):
    _guard_sid(sessionId, _is_portal(request))
    sess = get_session(sessionId, create_if_missing=False)
    if not sess:
        return {"messages": []}
    return {"messages": visible_history(sess.get("history", []))}


@app.post("/api/reset")
async def api_reset(req: Request):
    body = await req.json()
    sid = body.get("sessionId")
    if sid:
        _guard_sid(sid, _is_portal(req))
        save_session(sid, {"history": [], "lastSeen": int(time.time())})
    return {"ok": True}


def _check_admin(token: Optional[str]):
    if not ADMIN_TOKEN or token != ADMIN_TOKEN:
        raise HTTPException(401, "unauthorized")


@app.get("/api/admin/tickets")
async def api_admin_tickets(token: str = ""):
    _check_admin(token)
    return {"tickets": load_tickets()}


@app.get("/healthz")
async def healthz():
    return {"ok": True, "service": "msaada", "llm": LLM_MODE}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
