"""IFM (K2 Horizon) chat orchestration with tool use.

Alternative to claude_chat.py with the same run_turn() signature. Talks to IFM's
OpenAI-compatible Chat Completions endpoint. History uses the shared canonical
format (history_format.py), which is OpenAI-style, so it passes straight through.

run_turn() can be restricted to a subset of tools and can hand the turn over to
another model (returns reply=None) - see router.py.
"""
import os
import re
import json
import time
import asyncio
import inspect
import uuid
import openai
from openai import AsyncOpenAI
from dotenv import load_dotenv

from prompts import SYSTEM_PROMPT, TOOLS
from history_format import to_openai, visible_history  # noqa: F401 (visible_history re-exported)

load_dotenv()

# Per-attempt timeout and a total time budget per turn. On a timeout the router falls back
# to Claude, so these cap how long a customer can wait on IFM.
IFM_TIMEOUT = float(os.environ.get("IFM_TIMEOUT", "20"))
IFM_DEADLINE = float(os.environ.get("IFM_DEADLINE", "30"))

client = AsyncOpenAI(
    base_url=os.environ.get("IFM_BASE_URL", "https://api.ifm.ai/v1"),
    api_key=os.environ["IFM_API_KEY"],
    timeout=IFM_TIMEOUT,
    max_retries=0,  # retries are handled in _create_with_retry (IFM-specific rules)
)
MODEL = os.environ.get("IFM_MODEL", "IFM/K2-Horizon-375B-A23B")

# K2 Horizon recommended sampling: temperature 1.0, top_p 0.95.
TEMPERATURE = float(os.environ.get("IFM_TEMPERATURE", "1.0"))
TOP_P = float(os.environ.get("IFM_TOP_P", "0.95"))
# Optional. Unset = server default ("high"). Try "low" to cut latency in tool loops.
REASONING_EFFORT = os.environ.get("IFM_REASONING_EFFORT", "").strip()
# Optional cap. Left unset by default: reasoning tokens count toward it, so a low cap truncates answers.
_max = os.environ.get("IFM_MAX_TOKENS", "").strip()
MAX_TOKENS = int(_max) if _max else None

# Anthropic-style schema -> OpenAI function-tool schema.
OA_TOOLS = [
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

FALLBACK_REPLY = "Sorry, I was not able to complete that. Please try again or ask for a human agent."


def _clean_history(history):
    """Canonical history, minus anything that would confuse the API.

    Migrates old Anthropic-format sessions, guarantees every assistant turn has a
    `reasoning_content` string, and drops a leading slice that starts mid tool-call
    (orphaned `tool` / `assistant` messages).
    """
    msgs = [dict(m) for m in to_openai(history) if isinstance(m.get("content"), (str, type(None)))]
    for m in msgs:
        if m["role"] == "assistant" and not isinstance(m.get("reasoning_content"), str):
            # IFM rejects multi-turn history (422) unless every assistant turn carries
            # reasoning_content. "" is valid - used for turns Claude wrote.
            m["reasoning_content"] = ""
    while msgs and not (msgs[0]["role"] == "user" and isinstance(msgs[0].get("content"), str)):
        msgs = msgs[1:]
    return msgs


def _retry_kind(e):
    """Which IFM failure this is, if it is worth retrying (see docs/RAG notes)."""
    status = getattr(e, "status_code", None)
    text = str(getattr(e, "message", "") or e).lower()
    if status == 400 and "upstream request failed" in text:
        return "up400"      # gateway fails some requests at random; the same request often works next try
    if status in (429, 500, 502, 503, 504):
        return "gateway"    # provider-side blip
    if isinstance(e, openai.APIConnectionError) and not isinstance(e, openai.APITimeoutError):
        return "gateway"
    return None             # incl. timeouts: don't wait again, let the router fall back to Claude


async def _create_with_retry(messages, kwargs, t0):
    last = None
    for attempt in range(1, 5):
        try:
            return await client.chat.completions.create(messages=messages, **kwargs)
        except Exception as e:
            last = e
            kind = _retry_kind(e)
            limit = 3 if kind == "up400" else 4
            if kind is None or attempt >= limit:
                raise
            wait = 0.5 * attempt if kind == "up400" else 2 ** (attempt - 1)
            if time.monotonic() - t0 + wait > IFM_DEADLINE:
                raise
            print(f"ifm: {kind} error ({getattr(e, 'status_code', type(e).__name__)}) on attempt {attempt}/{limit}; retrying in {wait}s")
            await asyncio.sleep(wait)
    raise last


def _normalize_for_send(messages):
    """Tidy the request the way IFM's gateway needs it (the model never sees these changes):
    drop assistant turns with no text and no tool calls, and merge back-to-back user messages
    (the gateway answers those with a 400)."""
    out = []
    for m in messages:
        if m["role"] == "assistant":
            if not str(m.get("content") or "").strip() and not m.get("tool_calls"):
                continue
            out.append({**m, "content": m.get("content") or "",
                        "reasoning_content": m.get("reasoning_content") if isinstance(m.get("reasoning_content"), str) else ""})
            continue
        prev = out[-1] if out else None
        if (m["role"] == "user" and prev and prev["role"] == "user"
                and isinstance(m.get("content"), str) and isinstance(prev.get("content"), str)):
            out[-1] = {**prev, "content": prev["content"] + "\n\n" + m["content"]}
            continue
        out.append(m)
    return out


def _retrieval_context(user_message):
    """Similar past cases from the vector store, as text to append for the model only."""
    from prompts import NO_RETRIEVAL
    if NO_RETRIEVAL.get():
        return ""
    try:
        import vectorstore

        hits = vectorstore.search(user_message, k=3, min_score=0.65)
    except Exception as e:
        print("retrieval error:", e)
        return ""
    if not hits:
        return ""
    lines = ["", "", "---", "Relevant past cases (for reference only):"]
    for hit in hits:
        src = (hit.get("metadata") or {}).get("source", "")
        lines.append(f"[{src}] {hit['text']}")
    return "\n".join(lines)


# IFM sometimes returns its reasoning inside `content`, ended by a closing tag such as
# "</ifm|think>", with the real answer after it. Keep only the answer.
_THINK_CLOSE_RE = re.compile(r"</[^<>\s]{0,30}think[^<>\s]{0,10}>", re.IGNORECASE)
_THINK_OPEN_RE = re.compile(r"<[^</>\s]{0,30}think[^<>\s]{0,10}>", re.IGNORECASE)


# Sometimes the model writes its tool call as text instead of using the tool-call field:
#   <ifm|tool_calls><ifm|tool_call>request_human {"reason": "..."}</ifm|tool_call></ifm|tool_calls>
# Parse those into real calls (and never show the markup to the customer).
_TC_BLOCK_RE = re.compile(r"<[^<>/]*tool_call\s*>(.*?)</[^<>]*tool_call\s*>", re.IGNORECASE | re.DOTALL)
_TC_TAG_RE = re.compile(r"</?[^<>\s]*(?:tool_calls?|ifm\|)[^<>]*>", re.IGNORECASE)


def _text_tool_calls(text, allowed):
    """-> (calls, cleaned_text). calls = [(name, arguments_json)] for known tools only."""
    calls = []
    for m in _TC_BLOCK_RE.finditer(text or ""):
        inner = m.group(1).strip()
        name, args = None, {}
        if inner.startswith("{"):
            try:
                d = json.loads(inner)
                name = d.get("name") or (d.get("function") or {}).get("name")
                a = d.get("arguments") if "arguments" in d else d.get("parameters", {})
                args = json.loads(a) if isinstance(a, str) else (a or {})
            except (ValueError, AttributeError):
                name = None
        else:
            head, _, rest = inner.partition("\n")
            parts = head.strip().split(None, 1)
            name = parts[0] if parts else None
            blob = ((parts[1] if len(parts) > 1 else "") + "\n" + rest).strip()
            if blob:
                try:
                    args = json.loads(blob)
                except ValueError:
                    args = {}
        if name in allowed and isinstance(args, dict):
            calls.append((name, json.dumps(args)))
    cleaned = _TC_TAG_RE.sub("", _TC_BLOCK_RE.sub("", text or "")).strip()
    return calls, cleaned


class EmptyReply(Exception):
    """IFM returned no usable answer (e.g. only reasoning). The router falls back to Claude."""


def _strip_think(text):
    text = text or ""
    parts = _THINK_CLOSE_RE.split(text)
    if len(parts) > 1:
        text = parts[-1]
    elif _THINK_OPEN_RE.search(text):
        return ""  # opened a think block and never closed it: all of it is reasoning
    return _THINK_OPEN_RE.sub("", text).strip()


def _reasoning_of(msg):
    """reasoning_content (or its alias `reasoning`) from a response message; "" if absent."""
    for key in ("reasoning_content", "reasoning"):
        v = getattr(msg, key, None)
        if v is None:
            v = (getattr(msg, "model_extra", None) or {}).get(key)
        if isinstance(v, str):
            return v
    return ""


async def _call_tool(tool_handler, name, args, card):
    try:
        if inspect.iscoroutinefunction(tool_handler):
            return await tool_handler(name, args, card)
        return await asyncio.to_thread(tool_handler, name, args, card)
    except Exception as e:
        return {"error": str(e)}


async def run_turn(history, user_message, tool_handler, max_iters=8,
                   card=None, tool_names=None, extra_system="", handoff_after=None):
    """Run one async chat turn. Returns (reply_text, new_history, card).

    tool_names:     restrict the model to these tools (default: all).
    extra_system:   text appended to the system prompt for this call.
    handoff_after:  optional fn(tool_name, result) -> bool, called after each tool
                    runs. If it returns True, or the model calls a tool outside
                    tool_names, the turn is handed over: returns reply_text=None
                    and a history that another model can continue from.
    new_history excludes the system message and holds the clean user message
    (without retrieval context), so it is safe to persist and replay. Assistant
    turns keep their `reasoning_content`, which IFM expects replayed verbatim.
    """
    allowed = set(tool_names) if tool_names else {t["name"] for t in TOOLS}
    tools = [t for t in OA_TOOLS if t["function"]["name"] in allowed]
    system = SYSTEM_PROMPT + (("\n\n" + extra_system) if extra_system else "")

    messages = [{"role": "system", "content": system}]
    messages.extend(_clean_history(history))

    user_idx = len(messages)
    messages.append({"role": "user", "content": user_message + await asyncio.to_thread(_retrieval_context, user_message)})
    clean_user_msg = {"role": "user", "content": user_message}

    if card is None:
        card = {"chart": None, "ticket": None}
    t0 = time.monotonic()

    extra = {}
    if REASONING_EFFORT:
        extra["reasoning_effort"] = REASONING_EFFORT
    kwargs = dict(model=MODEL, tools=tools, temperature=TEMPERATURE, top_p=TOP_P)
    if MAX_TOKENS:
        kwargs["max_tokens"] = MAX_TOKENS
    if extra:
        kwargs["extra_body"] = extra

    def _persistable():
        out = messages[1:]
        out[user_idx - 1] = clean_user_msg
        return out

    for _ in range(max_iters):
        resp = await _create_with_retry(_normalize_for_send(messages), kwargs, t0)
        choice = resp.choices[0]
        msg = choice.message

        if choice.finish_reason == "length" and not msg.tool_calls:
            # Truncated (likely mid-reasoning): don't persist the partial answer.
            print("ifm: response truncated (finish_reason=length)")
            return FALLBACK_REPLY, _persistable(), card

        if msg.tool_calls and any(tc.function.name not in allowed for tc in msg.tool_calls):
            # Model wants a tool it was not given: hand over before recording the call.
            return None, _persistable(), card

        content = _strip_think(msg.content)
        if msg.tool_calls:
            calls = [{"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}} for tc in msg.tool_calls]
        else:
            # tool call written as text: run it, and keep the markup out of the reply
            parsed, content = _text_tool_calls(content, allowed)
            calls = [{"id": f"call_{uuid.uuid4().hex[:16]}", "type": "function", "function": {"name": n, "arguments": a}} for n, a in parsed]
        if not calls and not content:
            print("ifm: empty answer after removing reasoning text")
            raise EmptyReply()
        entry = {"role": "assistant", "content": content, "reasoning_content": _reasoning_of(msg)}
        if calls:
            entry["tool_calls"] = calls
        messages.append(entry)

        if not calls:
            return content, _persistable(), card

        hand_over = False
        for tc in calls:
            name = tc["function"]["name"]
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                result = {"error": "invalid tool arguments (not valid JSON)"}
            else:
                result = await _call_tool(tool_handler, name, args, card)
            content_str = json.dumps(result)
            if len(content_str) > 8000:
                content_str = content_str[:8000]
            messages.append({"role": "tool", "tool_call_id": tc["id"], "content": content_str})
            if handoff_after and handoff_after(name, result):
                hand_over = True
        if hand_over:
            return None, _persistable(), card

    return FALLBACK_REPLY, _persistable(), card
