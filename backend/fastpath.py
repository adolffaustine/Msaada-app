"""No-LLM fast path for the very first turns of a chat.

Runs before any model call, only while no customer has been matched yet:

  1. Pure greeting ("hi", "hello", "hi I'm Adolf")     -> canned reply, instantly.
  2. Message that is just a CID (e.g. LTZ1900201)        -> search_customer directly.
  3. Short message Laya classifies as `customer_lookup`   -> search_customer directly.
     (Laya = the self-hosted classifier used by the RAG project; optional, LAYA_URL.)

Outcomes of a direct search:
  * 2+ sites -> the numbered "which one is yours?" list is built here, no model needed.
  * 1 site   -> hand the turn to Claude, which continues from the search result.
  * 0 sites  -> do nothing; the normal IFM path handles it (spelling help, ticket offer).

Everything here is advisory: any problem returns None and the normal path runs.

Env: FASTPATH=on|off (default on), LAYA_URL, LAYA_API_KEY, LAYA_MODEL (default "english"),
     LAYA_TIMEOUT (seconds, default 1.5), LAYA_MIN_CONFIDENCE (default 0.85).
"""
import os
import re
import json
import time
import uuid
import asyncio
import inspect

import httpx

from history_format import to_openai

FASTPATH_ON = os.environ.get("FASTPATH", "on").strip().lower() not in ("off", "0", "false", "no")
LAYA_URL = os.environ.get("LAYA_URL", "").strip()
LAYA_API_KEY = os.environ.get("LAYA_API_KEY", "").strip()
LAYA_MODEL = os.environ.get("LAYA_MODEL", "english").strip()
LAYA_TIMEOUT = float(os.environ.get("LAYA_TIMEOUT", "1.5"))
LAYA_MIN_CONFIDENCE = float(os.environ.get("LAYA_MIN_CONFIDENCE", "0.85"))
LAYA_MAX_WORDS = 8  # long messages (complaints) go to the model, not the classifier

# --- rules --------------------------------------------------------------------------------

_GREETING = re.compile(
    r"^\s*(?:hi+|hello+|hey+|hallo|habari|mambo|hujambo|salaam|salama|niaje|greetings|"
    r"good\s+(?:morning|afternoon|evening))\b[\s,!.?]*(?P<rest>.*)$",
    re.IGNORECASE,
)
_NAME_INTRO = re.compile(
    r"^(?:i\s*am|i'm|im|my\s+name\s+is|this\s+is|naitwa|mimi\s+ni)\s+(?P<name>[A-Za-z][A-Za-z'\-]{1,30})[\s,!.?]*$",
    re.IGNORECASE,
)
_FILLER = re.compile(
    r"^(?:there|team|msaada|everyone|all|sir|madam|how\s+are\s+you|how\s+r\s+u|how'?s\s+it\s+going|"
    r"good\s+(?:morning|afternoon|evening))?[\s,!.?]*$",
    re.IGNORECASE,
)
_CID = re.compile(
    r"^\s*(?:(?:my\s+)?(?:cid|account(?:\s+number)?)\s*(?:is|:|#|-)?\s*)?(?P<cid>[A-Za-z]{2,6}[-_]?\d{4,})\s*[.!]?$",
    re.IGNORECASE,
)

GREETING_REPLY = "Hello! Could you please share your site name or CID so I can take a look?"


def greeting_reply(text):
    """Canned reply if `text` is only a greeting (optionally with the customer's name)."""
    m = _GREETING.match(text or "")
    if not m:
        return None
    rest = m.group("rest").strip()
    if _FILLER.match(rest):
        return GREETING_REPLY
    n = _NAME_INTRO.match(rest)
    if n:
        return f"Nice to meet you, {n.group('name').capitalize()}! Could you please share your site name or CID?"
    return None  # a greeting plus a real message ("hi my internet is down") -> let the model answer


def cid_query(text):
    m = _CID.match(text or "")
    return m.group("cid") if m else None


# --- Laya (optional classifier) -------------------------------------------------------------

# Same categories/wording the RAG project's fine-tuned router was built on.
_LAYA_CRITERIA = {
    "config": "device configuration lookup - show, confirm, verify, or search a device's actual configuration text",
    "live": "live diagnostics or show commands - checking real-time device, interface, hardware, chassis, or circuit status, alarms, or environment, or running ping/traceroute",
    "knowledge": "a general knowledge or how-to question about Junos, a procedure, or a runbook",
    "correction": "the user is correcting a previous answer or providing verified information to save",
    "customer_lookup": "finding a customer or circuit by name, CID, account, email, or phone number",
    "warehouse_query": "checking a circuit or customer's status history, current status, or a metric trend over time",
    "other": "anything not covered by the categories above",
}
_laya_failures = 0
_laya_pause_until = 0.0


async def classify_laya(text):
    """-> (choice, confidence) or None. Never raises. Pauses itself for 60s after 3 failures in a row."""
    global _laya_failures, _laya_pause_until
    if not LAYA_URL or time.monotonic() < _laya_pause_until:
        return None
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=LAYA_TIMEOUT) as c:
            r = await c.post(
                LAYA_URL,
                headers={"content-type": "application/json",
                         **({"Authorization": f"Bearer {LAYA_API_KEY}"} if LAYA_API_KEY else {})},
                json={"model": LAYA_MODEL, "state": {"body": text},
                      "questions": {"category": {"type": "choice",
                                                 "instructions": "Which category does this network engineering request fall into?",
                                                 "criteria": _LAYA_CRITERIA}}},
            )
        r.raise_for_status()
        ans = (r.json().get("answers") or {}).get("category") or {}
        choice, conf = ans.get("choice"), ans.get("confidence")
        if not isinstance(choice, str) or not isinstance(conf, (int, float)):
            raise ValueError("unexpected Laya response")
        _laya_failures = 0
        print(f"[fastpath] Laya: {choice} {conf:.2f} in {round((time.monotonic() - started) * 1000)}ms")
        return choice, float(conf)
    except Exception as e:
        _laya_failures += 1
        if _laya_failures >= 3:
            _laya_pause_until = time.monotonic() + 60
            _laya_failures = 0
            print("[fastpath] Laya unreachable 3x - skipping it for 60s:", repr(e))
        return None


# --- direct search ----------------------------------------------------------------------------

async def _call_tool(tool_handler, name, args, card):
    try:
        if inspect.iscoroutinefunction(tool_handler):
            return await tool_handler(name, args, card)
        return await asyncio.to_thread(tool_handler, name, args, card)
    except Exception as e:
        return {"error": str(e)}


def _fmt_mbps(v):
    return str(int(v)) if float(v).is_integer() else f"{v:g}"


def format_matches(query, results):
    """The numbered list the system prompt asks for (no usernames, no IPs)."""
    lines = [f'Found {len(results)} sites under "{query}" — which one is yours? You can just reply with the number.']
    for i, r in enumerate(results, 1):
        parts = []
        if r.get("cid"):
            parts.append(f"CID {r['cid']}")
        speeds = [v for v in (r.get("upMbps"), r.get("downMbps")) if isinstance(v, (int, float))]
        link = " ".join(x for x in (r.get("type"), f"{_fmt_mbps(max(speeds))}Mbps" if speeds else None) if x)
        if link:
            parts.append(link)
        if r.get("area"):
            parts.append(str(r["area"]))
        lines.append(f"{i}. **{r.get('customerName') or 'Unknown'}**" + (" — " + " | ".join(parts) if parts else ""))
    return "\n".join(lines)


def _search_messages(call_id, query, result):
    """The assistant tool call + tool result, as if a model had made the call."""
    return [
        {"role": "assistant", "content": "", "reasoning_content": "",
         "tool_calls": [{"id": call_id, "type": "function",
                         "function": {"name": "search_customer", "arguments": json.dumps({"query": query})}}]},
        {"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)[:8000]},
    ]


async def _direct_search(base, user_message, query, tool_handler, card):
    result = await _call_tool(tool_handler, "search_customer", {"query": query}, card)
    res = result.get("results") if isinstance(result, dict) else None
    if not isinstance(res, list) or not res:
        return None  # error or no match: normal path takes over
    call_id = "fp_" + uuid.uuid4().hex[:8]
    hist = base + [{"role": "user", "content": user_message}] + _search_messages(call_id, query, result)
    if len(res) == 1:
        print("[fastpath] 1 match -> Claude continues")
        return {"kind": "handoff", "history": hist}
    reply = format_matches(query, res)
    hist.append({"role": "assistant", "content": reply, "reasoning_content": ""})
    print(f"[fastpath] {len(res)} matches -> list sent without a model call")
    return {"kind": "reply", "reply": reply, "history": hist}


async def run(history, user_message, tool_handler, card):
    """-> {"kind": "reply", reply, history} | {"kind": "handoff", history} | None."""
    if not FASTPATH_ON:
        return None
    text = (user_message or "").strip()
    if not text:
        return None
    base = to_openai(history)

    greet = greeting_reply(text)
    if greet:
        print("[fastpath] greeting -> canned reply")
        return {"kind": "reply", "reply": greet,
                "history": base + [{"role": "user", "content": text},
                                   {"role": "assistant", "content": greet, "reasoning_content": ""}]}

    g = _GREETING.match(text)  # "Hi, LTZ1900201" -> look at what follows the greeting
    cid = cid_query(g.group("rest") if g else text)
    if cid:
        print(f"[fastpath] CID {cid} -> direct search")
        return await _direct_search(base, text, cid, tool_handler, card)

    if LAYA_URL and len(text.split()) <= LAYA_MAX_WORDS:
        cls = await classify_laya(text)
        if cls and cls[0] == "customer_lookup" and cls[1] >= LAYA_MIN_CONFIDENCE:
            return await _direct_search(base, text, text, tool_handler, card)
    return None
