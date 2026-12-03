"""Routes each chat turn to IFM (simple stage) or Claude (big stage).

LLM_ROUTING (or LLM_PROVIDER):
  split   IFM for simple turns, Claude for the rest (default when IFM_API_KEY is set)
  claude  Claude for everything (default when IFM_API_KEY is not set)
  ifm     IFM for everything, all tools

Before any model is called in the simple stage, fastpath.py handles pure greetings, bare CIDs
and (optionally, via Laya) short customer lookups without an LLM.

Stage rules (split mode):
  SIMPLE (IFM, search_customer only): greetings, small talk, name/CID lookup,
         presenting the "which site is yours?" list, zero-match follow-ups.
  BIG    (Claude, all tools): everything once a customer has been matched -
         diagnosis, the health report, troubleshooting advice, past-case recall,
         tickets - and any message asking for a human / ticket / escalation.
  The conversation stays on Claude once it gets there. If IFM finds exactly one
  matching site mid-turn, or tries a tool it wasn't given, the same turn is handed
  to Claude. If IFM errors, the turn falls back to Claude.
"""
import os
import re
import json

from history_format import to_openai, visible_history  # noqa: F401 (re-exported for main.py)
import fastpath

_requested = (os.environ.get("LLM_ROUTING") or os.environ.get("LLM_PROVIDER") or "").strip().lower()
if _requested not in ("split", "claude", "ifm"):
    if _requested:  # e.g. the old upstream values auto / anthropic / openrouter
        print(f"router: ignoring unsupported LLM_PROVIDER/LLM_ROUTING value {_requested!r}, using the default")
    _requested = "split" if os.environ.get("IFM_API_KEY") else "claude"
MODE = _requested

_claude = _ifm = None
if MODE in ("split", "claude"):
    import claude_chat as _claude
if MODE in ("split", "ifm"):
    import ifm_chat as _ifm

# Messages that should go straight to Claude (human handoff / ticket / complaint escalation).
ESCALATION_RE = re.compile(
    r"\b(human|real person|live agent|agent|ticket|escalat\w*|supervisor|manager|"
    r"speak to (someone|a person)|talk to (someone|a person)|call me)\b",
    re.IGNORECASE,
)

SIMPLE_STAGE_NOTE = (
    "STAGE NOTE: in this stage you only have the search_customer tool. Greet, interpret the "
    "customer's first message, and search. If several sites match, present the numbered list in "
    "the exact format above and stop. Do not diagnose, give troubleshooting advice or log "
    "tickets yet - that happens on the next step."
)


def _search_hit_count(content):
    """Number of results in a stored search_customer tool message (None if unknown)."""
    try:
        res = json.loads(content).get("results")
        return len(res) if isinstance(res, list) else None
    except Exception:
        # Stored content may have been truncated at 8000 chars -> not valid JSON.
        return None if '"results": []' not in (content or "") else 0


def customer_matched(history):
    """True once a search_customer call in this conversation returned >=1 site."""
    names = {}
    for m in to_openai(history):
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                names[tc.get("id")] = (tc.get("function") or {}).get("name")
        elif m.get("role") == "tool" and names.get(m.get("tool_call_id")) == "search_customer":
            n = _search_hit_count(m.get("content") or "")
            if n is None or n > 0:
                return True
    return False


def choose_stage(history, user_message):
    if ESCALATION_RE.search(user_message or ""):
        return "big"
    return "big" if customer_matched(history) else "simple"


def _single_match(name, result):
    """Hand-off trigger: search_customer found exactly one site -> next step is diagnosis."""
    if name != "search_customer" or not isinstance(result, dict):
        return False
    res = result.get("results")
    return isinstance(res, list) and len(res) == 1


async def run_turn(history, user_message, tool_handler, max_iters=8):
    """Same signature/return as claude_chat.run_turn: (reply, new_history, card)."""
    if MODE == "claude":
        return await _claude.run_turn(history, user_message, tool_handler, max_iters)
    if MODE == "ifm":
        return await _ifm.run_turn(history, user_message, tool_handler, max_iters)

    stage = choose_stage(history, user_message)
    card = {"chart": None, "ticket": None}

    if stage == "simple":
        # 0. No-model fast path: greetings, bare CIDs, Laya-confirmed lookups.
        try:
            fp = await fastpath.run(history, user_message, tool_handler, card)
        except Exception as e:
            print("router: fast path failed, continuing normally:", repr(e))
            fp = None
        if fp and fp["kind"] == "reply":
            print("router: turn answered by fast path (no model)")
            return fp["reply"], fp["history"], card
        if fp and fp["kind"] == "handoff":
            print("router: fast path found 1 site, Claude continues")
            return await _claude.run_turn(fp["history"], None, tool_handler, max_iters, card=card)

        try:
            reply, new_hist, card = await _ifm.run_turn(
                history, user_message, tool_handler, max_iters, card=card,
                tool_names=["search_customer"], extra_system=SIMPLE_STAGE_NOTE,
                handoff_after=_single_match,
            )
        except Exception as e:
            print("router: IFM failed, falling back to Claude:", repr(e))
        else:
            if reply is not None:
                print("router: turn answered by IFM")
                return reply, new_hist, card
            print("router: handed over from IFM to Claude mid-turn")
            # new_hist already contains this turn's user message (and any search results).
            return await _claude.run_turn(new_hist, None, tool_handler, max_iters, card=card)

    print(f"router: turn answered by Claude ({stage})")
    return await _claude.run_turn(history, user_message, tool_handler, max_iters, card=card)
