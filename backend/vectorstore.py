"""Lightweight vector store - cosine similarity over embeddings kept in data/vectors.json.

Embeddings provider:
  * OpenRouter  - used when OPENROUTER_API_KEY and OPENROUTER_EMBED_MODEL are set
                  (e.g. nvidia/llama-nemotron-embed-vl-1b-v2:free).
  * Ollama      - legacy fallback (OLLAMA_EMBED_MODEL at ANTHROPIC_FOUNDRY_BASE_URL).

Every stored vector is tagged with the model that made it. Search only compares
vectors from the current model, so switching models never mixes dimensions; old
vectors are simply ignored until re-embedded.
"""
import os, json, time, threading
from collections import OrderedDict
from pathlib import Path
import numpy as np
import httpx
from dotenv import load_dotenv

load_dotenv()

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_EMBED_MODEL = os.environ.get("OPENROUTER_EMBED_MODEL", "").strip()
OPENROUTER_BASE_URL = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")

OLLAMA_BASE_URL = os.environ.get("ANTHROPIC_FOUNDRY_BASE_URL", "http://localhost:11434")
OLLAMA_EMBED_MODEL = os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text")

USE_OPENROUTER = bool(OPENROUTER_API_KEY and OPENROUTER_EMBED_MODEL)
# Tag stored with each vector. Untagged (pre-existing) vectors count as legacy Ollama ones.
MODEL_TAG = f"openrouter:{OPENROUTER_EMBED_MODEL}" if USE_OPENROUTER else f"ollama:{OLLAMA_EMBED_MODEL}"
_LEGACY_TAGS = {None, "ollama:" + OLLAMA_EMBED_MODEL} if not USE_OPENROUTER else set()

DATA_DIR = Path(os.environ.get("APP_DATA_DIR", "./data"))
PATH = DATA_DIR / "vectors.json"

_lock = threading.Lock()
_docs = None

# Free OpenRouter models are rate limited: cache repeated texts and back off after a 429.
_cache = OrderedDict()
_CACHE_MAX = 256
_cooldown_until = 0.0


def _load():
    global _docs
    if _docs is not None: return _docs
    if PATH.exists():
        try:
            with PATH.open("r", encoding="utf-8") as f: _docs = json.load(f)
        except Exception: _docs = []
    else: _docs = []
    return _docs


def _save():
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f: json.dump(_docs, f)
    tmp.replace(PATH)


def _embed_openrouter(text: str):
    global _cooldown_until
    if time.time() < _cooldown_until:
        return None
    r = httpx.post(
        f"{OPENROUTER_BASE_URL}/embeddings",
        headers={"Authorization": f"Bearer {OPENROUTER_API_KEY}", "Content-Type": "application/json"},
        json={"model": OPENROUTER_EMBED_MODEL, "input": text[:8000]},
        timeout=30,
    )
    if r.status_code == 429:
        _cooldown_until = time.time() + 60
        print("embed: OpenRouter rate limit (429) - pausing embeddings for 60s")
        return None
    r.raise_for_status()
    data = r.json().get("data") or []
    emb = data[0].get("embedding") if data else None
    return emb if isinstance(emb, list) and emb else None


def _embed_ollama(text: str):
    r = httpx.post(f"{OLLAMA_BASE_URL}/api/embeddings",
        json={"model": OLLAMA_EMBED_MODEL, "prompt": text[:8000]}, timeout=30)
    r.raise_for_status()
    emb = r.json().get("embedding")
    return emb if isinstance(emb, list) and emb else None


def embed(text: str):
    if not text or not text.strip(): return None
    key = text[:8000]
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        emb = _embed_openrouter(text) if USE_OPENROUTER else _embed_ollama(text)
    except Exception as e:
        print("embed error:", e); return None
    if emb:
        with _lock:
            _cache[key] = emb
            while len(_cache) > _CACHE_MAX: _cache.popitem(last=False)
    return emb


def add(doc_id: str, text: str, metadata: dict | None = None):
    if not doc_id or not text: return False
    vec = embed(text)
    if vec is None: return False
    with _lock:
        _load()
        _docs[:] = [d for d in _docs if d.get("id") != doc_id]
        _docs.append({"id": doc_id, "text": text, "embedding": vec, "model": MODEL_TAG,
                      "metadata": metadata or {}, "ts": int(time.time())})
        _save()
    return True


def _cosine_topk(query_vec, all_vecs, k):
    if all_vecs.size == 0: return []
    q = np.array(query_vec, dtype=np.float32)
    q_norm = q / (np.linalg.norm(q) + 1e-12)
    A = all_vecs / (np.linalg.norm(all_vecs, axis=1, keepdims=True) + 1e-12)
    sims = A @ q_norm
    top = np.argsort(-sims)[:k]
    return [(int(i), float(sims[int(i)])) for i in top]


def search(query: str, k: int = 5, min_score: float = 0.55):
    if not query or not query.strip(): return []
    qv = embed(query)
    if qv is None: return []
    with _lock:
        docs = [d for d in _load()
                if (d.get("model") == MODEL_TAG or d.get("model") in _LEGACY_TAGS)
                and isinstance(d.get("embedding"), list) and len(d["embedding"]) == len(qv)]
        if not docs: return []
        mat = np.array([d["embedding"] for d in docs], dtype=np.float32)
    pairs = _cosine_topk(qv, mat, k)
    out = []
    for idx, score in pairs:
        if score < min_score: continue
        d = docs[idx]
        out.append({"id": d["id"], "score": round(score, 3), "text": d["text"],
                    "metadata": d.get("metadata") or {}, "ts": d.get("ts")})
    return out
