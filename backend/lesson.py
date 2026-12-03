"""Draft one reusable knowledge-base lesson from a chat transcript (NOC "suggest lesson" button)."""
import json
import router

_SYS = ("You are a NOC knowledge editor. From the conversation, extract ONE reusable lesson. "
        'Return STRICT JSON only: {"symptom":"...","resolution":"...","linkType":"DIA|L3VPN|IPT|Shared|FTTH|GPON|null"}. '
        'If no clear fix, resolution = "". No PPPoE usernames or full IPs.')
EMPTY = {"symptom": "", "resolution": "", "linkType": None}


async def _with_claude(prompt):
    c = router._claude
    resp = await c.client.messages.create(model=c.MODEL, max_tokens=600, system=_SYS,
                                          messages=[{"role": "user", "content": prompt}])
    return "".join(b.text for b in resp.content if b.type == "text")


async def _with_ifm(prompt):
    i = router._ifm
    resp = await i.client.chat.completions.create(
        model=i.MODEL, messages=[{"role": "system", "content": _SYS}, {"role": "user", "content": prompt}])
    return i._strip_think(resp.choices[0].message.content or "")


async def draft(transcript: str) -> dict:
    prompt = f"Conversation:\n{transcript}\n\nReturn the JSON lesson."
    text = ""
    for fn, mod in ((_with_claude, router._claude), (_with_ifm, router._ifm)):
        if mod is None or text:
            continue
        try:
            text = await fn(prompt)
        except Exception as e:
            print("lesson draft failed:", repr(e))
    try:
        obj = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except Exception:
        return dict(EMPTY)
    lt = obj.get("linkType")
    return {"symptom": (obj.get("symptom") or "").strip(), "resolution": (obj.get("resolution") or "").strip(),
            "linkType": lt if lt and lt != "null" else None}
