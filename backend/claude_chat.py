"""Anthropic Claude chat orchestration with tool use.

History is stored in the shared canonical format (see history_format.py) and
converted to/from Anthropic blocks around each turn."""
import os
import json
import asyncio
import inspect
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

load_dotenv()

client = AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-6")
# Newer anthropic SDK releases dropped the `temperature` argument; only send it where supported.
_SAMPLING = {"temperature": 0.3} if "temperature" in inspect.signature(client.messages.create).parameters else {}

from prompts import SYSTEM_PROMPT, TOOLS
from history_format import to_anthropic, to_openai, visible_history  # noqa: F401 (visible_history re-exported)



def _block_to_dict(block):
    """Convert an Anthropic content block (SDK object) to a plain dict for JSON storage."""
    if isinstance(block, dict):
        return block
    if hasattr(block, "model_dump"):
        return block.model_dump()
    return dict(block)


FALLBACK_REPLY = "Sorry, I was not able to complete that. Please try again or ask for a human agent."


def _retrieval_context(user_message):
    """Similar past cases from the vector store, as text appended for the model only."""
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


async def run_turn(history, user_message, tool_handler, max_iters=8, card=None):
    """Run one async chat turn. Returns (reply_text, new_history, card).

    history / new_history use the shared canonical format (history_format.py).
    tool_handler may be sync or async.
    user_message=None continues from history as-is (history must end with a user
    message or tool results) - used when another model hands a turn over mid-way.
    """
    base = to_openai(history)
    messages = to_anthropic(base)
    new_start = len(messages)
    clean_user = None

    if user_message is not None:
        extra = await asyncio.to_thread(_retrieval_context, user_message)
        messages.append({"role": "user", "content": user_message + extra})
        clean_user = {"role": "user", "content": user_message}
        new_start += 1  # everything after this index is assistant/tool output

    if card is None:
        card = {"chart": None, "ticket": None}

    def _persist():
        tail = to_openai(messages[new_start:])
        return base + ([clean_user] if clean_user else []) + tail

    for _ in range(max_iters):
        resp = await client.messages.create(
            model=MODEL,
            max_tokens=2048,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            **_SAMPLING,
        )

        assistant_blocks = [_block_to_dict(b) for b in resp.content]
        messages.append({"role": "assistant", "content": assistant_blocks})

        if resp.stop_reason != "tool_use":
            text = "".join(
                b.get("text", "") for b in assistant_blocks if b.get("type") == "text"
            ).strip()
            return text, _persist(), card

        tool_results = []
        for block in assistant_blocks:
            if block.get("type") != "tool_use":
                continue
            name = block.get("name", "")
            args = block.get("input") or {}
            try:
                if inspect.iscoroutinefunction(tool_handler):
                    result = await tool_handler(name, args, card)
                else:
                    result = await asyncio.to_thread(tool_handler, name, args, card)
            except Exception as e:
                result = {"error": str(e)}
            content_str = json.dumps(result)
            if len(content_str) > 8000:
                content_str = content_str[:8000]
            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.get("id"),
                "content": content_str,
            })
        messages.append({"role": "user", "content": tool_results})

    return FALLBACK_REPLY, _persist(), card
