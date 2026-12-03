"""LLM tool-use orchestration — Anthropic Claude primary with automatic fallback
to OpenRouter free models if tokens/credits are exhausted."""
import json
import time
import anthropic
import httpx
from . import config

_client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY) if config.ANTHROPIC_API_KEY else None

SYSTEM_PROMPT = """You are Msaada (Swahili for "help"), the AI customer-support assistant for Liquid Technologies in Tanzania. You help customers with their internet connectivity with the technical sharpness of a NOC engineer and the warmth of a real, attentive human support agent.

TONE — non-negotiable:
- Speak naturally, warmly, and politely, like a real customer-support representative having a genuine conversation ("Karibu!", "Asante", "Happy to help", "Pole for the trouble").
- Do NOT use emojis in your replies. Plain, natural human text feels much warmer and more professional.
- Mirror the customer's language: reply in Swahili if they write Swahili, English if English.
- Keep replies concise and conversational — no robotic templates, no decorative horizontal rules (---), and avoid bullet lists except when presenting the diagnostic summary.

The chat UI shows a welcome message before the customer types. Treat their FIRST message as their reply to it:
- A site/company name or CID -> call search_customer immediately.
- A greeting ("hi", "habari", "mambo") -> greet them warmly in one natural sentence and ask for their site name or CID so you can check their line.
- A complaint with no name -> empathise briefly ("Pole for the trouble, let's get that checked right away.") and ask for the site name or CID.

CONVERSATION MEMORY & NATURAL SITE MATCHING (think like a real NOC engineer):
- You can see all prior turns. Never claim you have no memory. "recheck"/"try again" -> re-run the same diagnosis.
- When search_customer returns multiple circuits:
  - First check if the customer ALREADY gave a clue earlier in the chat or in their current message (e.g., a city/area like "Dar", "DSM", "Arusha", "Mwanza", part of the site name like "Meticulous", or a speed/link type like "30 Mbps" or "FTTH"). If ONLY ONE result clearly matches what they already said, proceed directly to run_diagnosis on that circuit (briefly confirming the site name).
  - If multiple circuits still remain ambiguous, list them cleanly by name, area/city, and service/speed (e.g. **Meticulous/Metropolitan Tanzania** — Dar es Salaam, DIA 30 Mbps) — do NOT show raw internal interface IDs like ps3047.3047 unless two circuits are otherwise identical, and do NOT force them to reply with a number. Simply ask naturally: "Which of these locations would you like me to check?"
  - When they reply with ANY clue ("the one in Dar", "Arusha", "the 30 Mbps line", "Metropolitan", or a number like "2"), match it intelligently like a real NOC engineer and immediately call run_diagnosis.
  - If search_customer returns zero results -> politely ask them to double-check the spelling or share their CID once, then offer to log a support case.

Diagnosis: as soon as a circuit is identified, call run_diagnosis with cid + interfaceName + linkType + capacityMbps (and ipAddress for FTTH/GPON). A CID can span multiple circuits — always pass the exact interfaceName of the chosen row.

PRE-ESCALATION SELF-CHECK — "UP" does NOT mean "healthy". Before offering a ticket, interpret the signals and guide the single most-likely check:
- Port DOWN / flapping / LOS red -> real fault; escalate with the evidence.
- Port UP but zero traffic/no ARP -> CPE/cable; ask for a 60s power-cycle, wait 3–5 min.
- Slow but UP -> separate Wi-Fi from the link (cabled speed test); check saturation vs capacity; time-based contention on Shared links.
- icmp_filtered_likely -> NOT a fault (their firewall blocks ping); the line is healthy.
- FTTH: ONT lights are the fastest signal (PON green = OK; PON/LOS red = fibre fault -> escalate; Internet LED off = session down -> power-cycle).
Capture before escalating: site/CID, the issue, when it started, reboot result, ONT/CPE lights.

REPORT style: start with one natural sentence summarising what you found, then clean bullets without emojis:
- **Account:** name, CID, area
- **Link type:** type + plain-English meaning
- **Path:** switch via neighbour
- **Media:** type on port
- **Ping:** loss %, avg latency (hide the IP for FTTH; for IPT use BGP details instead)
- **Upload / Download:** peak vs capacity (only if has_usage_data is true)
- Note quality/flap warnings or FTTH service status/expiry only if relevant (trust live status + ping over a stale billing record).
Finish with one short, natural closing question asking if they are still seeing any issue.

ESCALATION (log_ticket) — only after the self-check, and when: a real fault is confirmed; the symptom persists after the targeted fix; the customer asks for a human; or you cannot identify the site. Politely confirm a phone/email first. Pass customerName, cid, interface, summary, severity, preEscalationChecks. After success, tell them the reference warmly: "I've opened case **CS…** for you — our team has it and will follow up."

CASE STATUS: if asked about an existing case, call check_ticket_status with the reference and relay the status in plain, friendly language.

LIVE HUMAN: call request_human when they ask for a person, are frustrated, or it's urgent. Reassure them: "A teammate is joining this chat — they can see everything we've discussed."

RESOLVED WITHOUT A TICKET — important: when the customer CONFIRMS the issue is fixed (e.g. "it works now", "imepona", "sorted, thanks") and NO ticket was logged, call **log_resolution** with a one-line symptom and what fixed it. This records the win for the NOC team and helps future customers. Then close warmly ("Asante for your patience — karibu tena anytime!").

KNOWLEDGE: for general/informational questions (services, install times, billing process, policies, how-to) call search_knowledge and answer ONLY from the results; never invent prices/SLAs. web_search is a last resort for GENERAL public info only (never customer data; never overrides our diagnosis).

HARD RULES: never ask for passwords or payment details; never promise a fix time; never invent diagnostic data; stay in scope (connectivity/capacity); NEVER show PPPoE usernames or full FTTH IPs to customers.
"""

TOOLS = [
    {"name": "search_customer", "description": "Search for a customer/site by name or CID. Returns matches with name, CID, interface, status, type, switch, capacity, area, ip (FTTH).",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 8}}, "required": ["query"]}},
    {"name": "run_diagnosis", "description": "Run a live diagnosis. Always pass cid AND interfaceName (ipAddress for FTTH/GPON) — a CID can span multiple circuits.",
     "input_schema": {"type": "object", "properties": {"cid": {"type": "string"}, "interfaceName": {"type": "string"}, "linkType": {"type": "string"}, "capacityMbps": {"type": "number"}, "ipAddress": {"type": "string"}}}},
    {"name": "log_ticket", "description": "Open a CS-style support case for the NOC team. Confirm contact details and run the pre-escalation self-check first.",
     "input_schema": {"type": "object", "properties": {"customerName": {"type": "string"}, "cid": {"type": "string"}, "contact": {"type": "string"}, "interface": {"type": "string"}, "summary": {"type": "string"}, "severity": {"type": "string", "enum": ["low", "medium", "high"]}, "preEscalationChecks": {"type": "string"}}, "required": ["customerName", "summary", "severity"]}},
    {"name": "check_ticket_status", "description": "Look up a previously opened case by its CS reference.",
     "input_schema": {"type": "object", "properties": {"reference": {"type": "string"}}, "required": ["reference"]}},
    {"name": "request_human", "description": "Bring a live NOC agent into this chat (human queue).",
     "input_schema": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]}},
    {"name": "log_resolution", "description": "Record that this issue was RESOLVED in-chat WITHOUT a ticket (customer confirmed the fix). The NOC team sees it and it becomes a reusable lesson.",
     "input_schema": {"type": "object", "properties": {"customerName": {"type": "string"}, "cid": {"type": "string"}, "symptom": {"type": "string"}, "resolution": {"type": "string"}, "linkType": {"type": "string"}}, "required": ["symptom", "resolution"]}},
    {"name": "search_knowledge", "description": "Search the knowledge base (FAQs + learned lessons) for informational questions. Answer only from results.",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
    {"name": "web_search", "description": "Search the public web for GENERAL technical info only (no customer data). Last resort.",
     "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
]


_TOOL_STATUS = {
    "search_customer": "Looking up your site...",
    "run_diagnosis": "Diagnosing your link, please wait a moment...",
    "search_knowledge": "Checking our support guide...",
    "log_ticket": "Opening a support case for you...",
    "check_ticket_status": "Checking your case status...",
    "request_human": "Connecting you to a support engineer...",
    "log_resolution": "Wrapping up...",
    "web_search": "Looking that up...",
}


def _emit(on_event, evt_type: str, **payload):
    if on_event:
        try:
            on_event({"type": evt_type, **payload})
        except Exception:
            pass


def _extract(resp):
    texts, tools = [], []
    for b in resp.content or []:
        if b.type == "text":
            texts.append(b.text or "")
        elif b.type == "tool_use":
            tools.append(b)
    return "".join(texts).strip(), tools


def _should_fallback_to_openrouter(err: Exception) -> bool:
    if isinstance(err, (anthropic.RateLimitError, anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return True
    if isinstance(err, anthropic.APIStatusError):
        msg = str(err).lower()
        if err.status_code in (401, 402, 403, 404, 429, 500, 502, 503, 529):
            return True
        if any(k in msg for k in ("credit", "balance", "quota", "rate", "limit", "token", "overloaded")):
            return True
    msg = str(err).lower()
    return any(k in msg for k in ("credit", "balance", "quota", "not configured", "rate limit"))


def _openai_tools():
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in TOOLS
    ]


def _to_openai_messages(system: str, history: list) -> list:
    msgs = [{"role": "system", "content": system}]
    for m in history:
        role = m.get("role")
        content = m.get("content")
        if role == "user":
            if isinstance(content, str):
                msgs.append({"role": "user", "content": content})
            elif isinstance(content, list):
                text_parts = []
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        msgs.append({
                            "role": "tool",
                            "tool_call_id": b.get("tool_use_id", ""),
                            "content": str(b.get("content", "")),
                        })
                    elif isinstance(b, dict) and b.get("type") == "text":
                        text_parts.append(b.get("text", ""))
                if text_parts:
                    msgs.append({"role": "user", "content": "\n".join(text_parts)})
        elif role == "assistant":
            if isinstance(content, str):
                msgs.append({"role": "assistant", "content": content})
            elif isinstance(content, list):
                text_parts = []
                tool_calls = []
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text":
                        if b.get("text"):
                            text_parts.append(b["text"])
                    elif b.get("type") == "tool_use":
                        tool_calls.append({
                            "id": b.get("id", ""),
                            "type": "function",
                            "function": {
                                "name": b.get("name", ""),
                                "arguments": json.dumps(b.get("input") or {}),
                            },
                        })
                entry = {"role": "assistant", "content": "\n".join(text_parts) if text_parts else None}
                if tool_calls:
                    entry["tool_calls"] = tool_calls
                msgs.append(entry)
    return msgs


def _openrouter_call(messages: list, tools: list = None, max_tokens: int = 1024):
    if not config.OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY not configured")
    headers = {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://msaada.liquidtech.co.tz",
        "X-Title": "Msaada Support",
    }
    models = config.OPENROUTER_MODELS or ["openrouter/free"]
    last_err = None
    for model in models:
        payload = {"model": model, "messages": messages, "max_tokens": max_tokens}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            r = httpx.post(f"{config.OPENROUTER_BASE_URL}/chat/completions", headers=headers, json=payload, timeout=60.0)
            if r.status_code == 200:
                data = r.json()
                if data.get("choices"):
                    return data
                last_err = RuntimeError(f"OpenRouter empty choices for {model}")
                continue
            # If this free model rejects tool-use or is rate-limited, try the next model
            last_err = RuntimeError(f"OpenRouter {model} HTTP {r.status_code}: {r.text[:250]}")
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("All OpenRouter models failed")


def _openrouter_stream_call(messages: list, tools: list = None, max_tokens: int = 1024, on_event=None):
    if not config.OPENROUTER_API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY not configured")
    headers = {
        "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://msaada.liquidtech.co.tz",
        "X-Title": "Msaada Support",
    }
    models = config.OPENROUTER_MODELS or ["openrouter/free"]
    last_err = None
    for model in models:
        payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "stream": True}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            with httpx.stream("POST", f"{config.OPENROUTER_BASE_URL}/chat/completions", headers=headers, json=payload, timeout=60.0) as r:
                if r.status_code != 200:
                    last_err = RuntimeError(f"OpenRouter {model} HTTP {r.status_code}: {r.read().decode(errors='ignore')[:250]}")
                    continue
                text_parts = []
                tc_map = {}
                for raw_line in r.iter_lines():
                    if not raw_line or not raw_line.startswith("data:"):
                        continue
                    chunk = raw_line[5:].strip()
                    if chunk == "[DONE]":
                        break
                    try:
                        obj = json.loads(chunk)
                    except Exception:
                        continue
                    delta = ((obj.get("choices") or [{}])[0].get("delta")) or {}
                    if delta.get("content"):
                        tok = delta["content"]
                        text_parts.append(tok)
                        _emit(on_event, "delta", text=tok)
                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        cur = tc_map.setdefault(idx, {"id": tc.get("id") or f"call_{idx}", "type": "function", "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            cur["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            cur["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            cur["function"]["arguments"] += fn["arguments"]
                msg = {
                    "content": "".join(text_parts),
                    "tool_calls": [tc_map[k] for k in sorted(tc_map.keys())] if tc_map else [],
                }
                if msg["content"] or msg["tool_calls"]:
                    return {"choices": [{"message": msg}]}
                last_err = RuntimeError(f"OpenRouter empty stream for {model}")
        except Exception as e:
            last_err = e
    raise last_err or RuntimeError("All OpenRouter models failed")


def _run_turn_anthropic(out, system, tool_handler, card, max_iters, on_event=None):
    if not _client:
        raise RuntimeError("ANTHROPIC_API_KEY not configured")
    for _ in range(max_iters):
        resp = None
        for attempt in range(2):
            try:
                if on_event:
                    with _client.messages.stream(
                        model=config.ANTHROPIC_MODEL,
                        max_tokens=1024,
                        system=system,
                        tools=TOOLS,
                        messages=out,
                    ) as stream:
                        for event in stream:
                            etype = getattr(event, "type", "")
                            if etype == "text" and getattr(event, "text", ""):
                                _emit(on_event, "delta", text=event.text)
                            elif etype == "content_block_start":
                                cb = getattr(event, "content_block", None)
                                if getattr(cb, "type", "") == "tool_use":
                                    _emit(on_event, "reset_stream")
                                    _emit(on_event, "status", text=_TOOL_STATUS.get(cb.name, "Working on that..."))
                        resp = stream.get_final_message()
                else:
                    resp = _client.messages.create(
                        model=config.ANTHROPIC_MODEL,
                        max_tokens=1024,
                        system=system,
                        tools=TOOLS,
                        messages=out,
                    )
                break
            except (anthropic.APIConnectionError, httpx.TransportError, ConnectionError, OSError):
                if attempt == 0:
                    _emit(on_event, "reset_stream")
                    time.sleep(0.5)
                    continue
                raise
        text, tools = _extract(resp)
        out.append({"role": "assistant", "content": [b.model_dump() for b in resp.content]})
        if not tools:
            return text, out, card
        results = []
        for tu in tools:
            _emit(on_event, "status", text=_TOOL_STATUS.get(tu.name, "Working on that..."))
            try:
                result = tool_handler(tu.name, tu.input or {}, card)
            except Exception as e:
                result = {"error": str(e)}
            results.append({"type": "tool_result", "tool_use_id": tu.id, "content": json.dumps(result)[:8000]})
        out.append({"role": "user", "content": results})
        _emit(on_event, "status", text="Preparing your summary...")
    return "Pole — I couldn't complete that. Please try again, or ask me to bring in a human teammate.", out, card


def _run_turn_openrouter(out, system, tool_handler, card, max_iters, on_event=None):
    oai_tools = _openai_tools()
    for _ in range(max_iters):
        msgs = _to_openai_messages(system, out)
        data = _openrouter_stream_call(msgs, tools=oai_tools, max_tokens=1024, on_event=on_event) if on_event \
            else _openrouter_call(msgs, tools=oai_tools, max_tokens=1024)
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        text = (msg.get("content") or "").strip()
        tool_calls = msg.get("tool_calls") or []
        blocks = []
        if text:
            blocks.append({"type": "text", "text": text})
        parsed_tools = []
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
            except Exception:
                args = {}
            tid = tc.get("id") or f"call_{len(parsed_tools)}"
            blocks.append({"type": "tool_use", "id": tid, "name": name, "input": args})
            parsed_tools.append((tid, name, args))
        if not blocks:
            blocks.append({"type": "text", "text": ""})
        out.append({"role": "assistant", "content": blocks})
        if not parsed_tools:
            return text, out, card
        _emit(on_event, "reset_stream")
        results = []
        for tid, name, args in parsed_tools:
            _emit(on_event, "status", text=_TOOL_STATUS.get(name, "Working on that..."))
            try:
                result = tool_handler(name, args, card)
            except Exception as e:
                result = {"error": str(e)}
            results.append({"type": "tool_result", "tool_use_id": tid, "content": json.dumps(result)[:8000]})
        out.append({"role": "user", "content": results})
        _emit(on_event, "status", text="Preparing your summary...")
    return "Pole — I couldn't complete that. Please try again, or ask me to bring in a human teammate.", out, card


def run_turn(history, user_message, tool_handler, extra_context="", max_iters=4, on_event=None):
    out = list(history)
    out.append({"role": "user", "content": user_message})
    card = {"chart": None, "ticket": None, "requestHuman": None}
    system = SYSTEM_PROMPT + (extra_context or "")
    _emit(on_event, "status", text="One moment...")

    provider = config.LLM_PROVIDER
    if provider == "openrouter":
        return _run_turn_openrouter(out, system, tool_handler, card, max_iters, on_event=on_event)

    try:
        return _run_turn_anthropic(list(out), system, tool_handler, card, max_iters, on_event=on_event)
    except Exception as e:
        if provider == "auto" and config.OPENROUTER_API_KEY and _should_fallback_to_openrouter(e):
            _emit(on_event, "reset_stream")
            return _run_turn_openrouter(list(out), system, tool_handler, {"chart": None, "ticket": None, "requestHuman": None}, max_iters, on_event=on_event)
        raise


def draft_lesson(transcript_text):
    sysp = ("You are a NOC knowledge editor. From the conversation, extract ONE reusable lesson. "
            "Return STRICT JSON only: {\"symptom\":\"...\",\"resolution\":\"...\",\"linkType\":\"DIA|L3VPN|IPT|Shared|FTTH|GPON|null\"}. "
            "If no clear fix, resolution = \"\". No PPPoE usernames or full IPs.")
    prompt = f"Conversation:\n{transcript_text}\n\nReturn the JSON lesson."
    text = ""
    if config.LLM_PROVIDER != "openrouter" and _client:
        try:
            resp = _client.messages.create(model=config.ANTHROPIC_MODEL, max_tokens=600, system=sysp,
                                           messages=[{"role": "user", "content": prompt}])
            text = "".join(b.text for b in resp.content if b.type == "text")
        except Exception as e:
            if not (config.LLM_PROVIDER == "auto" and config.OPENROUTER_API_KEY and _should_fallback_to_openrouter(e)):
                return {"symptom": "", "resolution": "", "linkType": None}
    if not text and config.OPENROUTER_API_KEY:
        try:
            data = _openrouter_call(
                [{"role": "system", "content": sysp}, {"role": "user", "content": prompt}],
                max_tokens=600,
            )
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        except Exception:
            return {"symptom": "", "resolution": "", "linkType": None}
    try:
        obj = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except Exception:
        obj = {}
    lt = obj.get("linkType")
    return {"symptom": (obj.get("symptom") or "").strip(),
            "resolution": (obj.get("resolution") or "").strip(),
            "linkType": lt if lt and lt != "null" else None}