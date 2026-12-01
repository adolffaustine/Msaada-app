"""Shared conversation-history format.

Sessions are stored in ONE canonical format (OpenAI-style) so a conversation can
move between providers mid-session:

    {"role": "user", "content": "text"}
    {"role": "assistant", "content": "text", "tool_calls": [{"id", "type": "function",
                                                              "function": {"name", "arguments": "<json str>"}}]}
    {"role": "tool", "tool_call_id": "...", "content": "<json str>"}

claude_chat.py converts to Anthropic blocks on the way in and back on the way out.
to_openai() also accepts old Anthropic-format sessions and migrates them.
"""
import json


def to_openai(history):
    """Normalise any mix of Anthropic-format and canonical messages to canonical."""
    out = []
    for m in history or []:
        role = m.get("role")
        content = m.get("content")

        if role == "user" and isinstance(content, list):
            # Anthropic: user message carrying tool_result blocks (and/or text)
            texts = []
            for b in content:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_result":
                    c = b.get("content")
                    if not isinstance(c, str):
                        c = json.dumps(c)
                    out.append({"role": "tool", "tool_call_id": b.get("tool_use_id"), "content": c})
                elif b.get("type") == "text":
                    texts.append(b.get("text", ""))
            if texts:
                out.append({"role": "user", "content": "".join(texts)})

        elif role == "assistant" and isinstance(content, list):
            # Anthropic: assistant content blocks
            text = "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
            calls = [
                {
                    "id": b.get("id"),
                    "type": "function",
                    "function": {"name": b.get("name"), "arguments": json.dumps(b.get("input") or {})},
                }
                for b in content
                if isinstance(b, dict) and b.get("type") == "tool_use"
            ]
            entry = {"role": "assistant", "content": text}
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)

        elif role in ("user", "assistant", "tool"):
            out.append(m)
        # anything else (system, junk) is dropped
    return out


def to_anthropic(history):
    """Convert canonical history to Anthropic `messages` format."""
    out = []
    pending_results = []

    def flush():
        nonlocal pending_results
        if pending_results:
            out.append({"role": "user", "content": pending_results})
            pending_results = []

    for m in to_openai(history):
        role = m.get("role")
        if role == "tool":
            pending_results.append(
                {"type": "tool_result", "tool_use_id": m.get("tool_call_id"), "content": m.get("content") or ""}
            )
            continue
        flush()
        if role == "user":
            out.append({"role": "user", "content": m.get("content") or ""})
        elif role == "assistant":
            blocks = []
            text = m.get("content")
            if isinstance(text, str) and text.strip():
                blocks.append({"type": "text", "text": text})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                blocks.append({"type": "tool_use", "id": tc.get("id"), "name": fn.get("name"), "input": args})
            if not blocks:
                blocks.append({"type": "text", "text": "(no reply)"})
            out.append({"role": "assistant", "content": blocks})
    flush()
    return out


def visible_history(history):
    """Reduce stored history to user-visible text pairs for UI replay."""
    out = []
    for m in to_openai(history):
        text = m.get("content")
        if not isinstance(text, str) or not text.strip():
            continue
        if m["role"] == "user":
            out.append({"role": "user", "text": text})
        elif m["role"] == "assistant":
            out.append({"role": "bot", "text": text.strip()})
    return out
