"""Knowledge base on Chroma — FAQ seed + learned lessons, semantic search.
Chroma uses its default local embedding model (all-MiniLM-L6-v2)."""
import sqlite3
import time
import chromadb
from chromadb.config import Settings
from . import config


def _repair_chroma_seq_ids(chroma_dir):
    """ChromaDB 0.5.5 expects 8-byte big-endian BLOBs in max_seq_id.seq_id; older/migrated
    SQLite files may store an integer there, causing TypeError in _decode_seq_id."""
    db_path = chroma_dir / "chroma.sqlite3"
    if not db_path.exists():
        return
    try:
        con = sqlite3.connect(str(db_path))
        rows = con.execute("SELECT segment_id, seq_id FROM max_seq_id WHERE typeof(seq_id) = 'integer'").fetchall()
        for seg_id, seq_val in rows:
            blob = int(seq_val).to_bytes(8, "big")
            con.execute("UPDATE max_seq_id SET seq_id = ? WHERE segment_id = ?", (blob, seg_id))
        if rows:
            con.commit()
        con.close()
    except Exception:
        pass


_chroma_dir = config.DATA_DIR / "chroma"
_repair_chroma_seq_ids(_chroma_dir)

_col = None
try:
    _client = chromadb.PersistentClient(
        path=str(_chroma_dir),
        settings=Settings(anonymized_telemetry=False),
    )
    _col = _client.get_or_create_collection("knowledge")
except Exception as e:
    print(f"[knowledge] Chroma init warning: {e}")

SEED = [
    ("svc-list", "What services does Liquid offer?", "FTTH home internet, Business Internet (DIA), Enterprise Fibre, MPLS/L3VPN private networks, Metro Ethernet, IP Transit, Cloud & Data Centre connectivity, Voice, and Managed Network Services.", "services products"),
    ("conn-time", "How long does connection take?", "FTTH 2-4 working days after payment; business services 7-14 working days depending on feasibility.", "install time how long"),
    ("ftth-ont", "What do the ONT lights mean?", "PON solid green = fibre OK. PON blinking/red or LOS red = fibre signal problem (contact support). Internet LED green = session active; off/red = session down (power-cycle ONT and router).", "ont lights pon los ftth"),
    ("tr-slow", "My internet is slow — how do I test it?", "Connect one laptop by cable (bypass Wi-Fi), run a speed test off-peak, close other apps/devices, and compare with your contracted speed.", "slow speed test"),
    ("tr-up", "Is my line being UP the same as healthy?", "Not always — a line can be up but have packet loss, high latency/jitter, saturation, or a recent flap. Diagnostics read all of these.", "up healthy packet loss"),
    ("bill-pay", "How do I pay or top up?", "Mobile money or approved banks using the details given at registration. Invoices/receipts come by email.", "pay top up payment"),
    ("fault-ref", "Will I get a case reference?", "Yes — when a case is logged you get a CS reference and the team handling it (Raha Helpdesk). Ask for an update with that reference any time.", "ticket reference cs case"),
    ("contact", "How do I reach support and what are the hours?", "Phone 0683 111 222, email support@liquidtech.co.tz, or the AI assistant 24/7. Technical Support 24/7; Sales & Billing working hours.", "contact phone email hours"),
    ("sw-ont", "Taa za ONT zinamaanisha nini?", "PON kijani imara = signal sawa. PON inamulika/nyekundu au LOS nyekundu = tatizo la signal (wasiliana na support). Internet kijani = session ipo hai; imezimika/nyekundu = session imekatika.", "ont taa pon los"),
    ("sw-slow", "Intaneti ni ya polepole — nifanyeje?", "Unganisha laptop kwa waya (acha Wi-Fi), fanya speed test off-peak, funga programu nyingine, linganisha na kasi ya mkataba.", "polepole kasi speed"),
]


def _ensure_seed():
    if _col is None:
        return
    try:
        existing = set(_col.get(ids=[f"faq-{s[0]}" for s in SEED]).get("ids", []))
    except Exception:
        existing = set()
    add_ids, docs, metas = [], [], []
    for sid, q, a, tags in SEED:
        cid = f"faq-{sid}"
        if cid in existing:
            continue
        add_ids.append(cid); docs.append(f"{q}\n{a}\n{tags}")
        metas.append({"type": "faq", "q": q, "a": a, "tags": tags})
    if add_ids:
        try:
            _col.add(ids=add_ids, documents=docs, metadatas=metas)
        except Exception as e:
            print(f"[knowledge] Seed warning: {e}")


_ensure_seed()


def search(query: str, k: int = 5):
    if not query or not query.strip():
        return []
    if _col is not None:
        try:
            res = _col.query(query_texts=[query], n_results=k)
            out = []
            metas = (res.get("metadatas") or [[]])[0]
            dists = (res.get("distances") or [[]])[0]
            for i, m in enumerate(metas):
                out.append({"type": m.get("type"), "question": m.get("q"), "answer": m.get("a"),
                            "score": round(1 - (dists[i] if i < len(dists) else 0), 3)})
            return out
        except Exception:
            pass
    # Fallback keyword match over SEED if Chroma is unavailable
    words = {w for w in query.lower().split() if len(w) > 2}
    scored = []
    for _, q, a, tags in SEED:
        hay = f"{q} {a} {tags}".lower()
        hits = sum(1 for w in words if w in hay)
        if hits:
            scored.append((hits, {"type": "faq", "question": q, "answer": a, "score": float(hits)}))
    scored.sort(key=lambda x: -x[0])
    return [x[1] for x in scored[:k]]


def add_lesson(symptom, resolution, link_type=None, source=None, by=None):
    if not symptom or not resolution or _col is None:
        return None
    lid = f"lesson-{int(time.time()*1000)}"
    _col.add(ids=[lid], documents=[f"{symptom}\n{resolution}"],
             metadatas=[{"type": "lesson", "q": symptom[:400], "a": resolution[:1200],
                         "tags": ("lesson " + (link_type or "")).strip(), "source": source or "",
                         "by": by or "system", "at": int(time.time())}])
    return {"id": lid, "type": "lesson", "q": symptom, "a": resolution}


def add_faq(q, a, tags=None, by=None):
    if not q or not a or _col is None:
        return None
    fid = f"faq-custom-{int(time.time()*1000)}"
    _col.add(ids=[fid], documents=[f"{q}\n{a}\n{tags or ''}"],
             metadatas=[{"type": "faq", "q": q[:400], "a": a[:1500], "tags": tags or "", "by": by or "staff"}])
    return {"id": fid, "type": "faq", "q": q, "a": a}


def stats():
    if _col is None:
        return {"total": len(SEED), "faqs": len(SEED), "lessons": 0}
    try:
        all_meta = _col.get().get("metadatas") or []
    except Exception:
        all_meta = []
    return {"total": len(all_meta),
            "faqs": sum(1 for m in all_meta if m.get("type") == "faq"),
            "lessons": sum(1 for m in all_meta if m.get("type") == "lesson")}