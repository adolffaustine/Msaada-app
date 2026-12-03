# Msaada — React + Vite + Python (FastAPI) + Anthropic claude sonet 14

AI customer-support chat for Liquid Technologies. Voice + text. Diagnoses connectivity by calling
liquidmatics, walks customers through targeted advice, escalates to email/ticket when needed.

## Stack
- **Frontend:** React 18 + Vite. Web Speech API for voice. ECharts for the usage chart.
- **Backend:** Python 3.10+ with FastAPI. httpx for outbound HTTP. smtplib for SendGrid SMTP.
- **LLM:** anthropic with `claude-sonet 14.6` + `nomic-embed-text` for embeddings.
- **Storage:** flat JSON on disk (sessions, tickets, vector store). 30-day session retention.

## One-time setup

### 1. Ollama
```bash
ollama pull nomic-embed-text
```

### 2. Backend
```bash
cd backend
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in real values
```

### 3. Frontend
```bash
cd frontend
npm install
```

## Run (3 terminals)
```bash
ollama serve
cd backend && source venv/bin/activate && python main.py     # :4040
cd frontend && npm run dev                                    # :5173
```

Open http://localhost:5173 in Chrome/Edge (voice needs Web Speech API).

## Vector store / RAG
Every logged ticket is embedded with `nomic-embed-text` into `data/vectors.json`. When a customer
describes a symptom, the agent calls `recall_similar_cases` — if past tickets match with score > 0.7
it surfaces what worked last time. Cold-start: only useful after tickets accumulate.

## Environment variables
| Var | Purpose |
|---|---|
| `LIQUIDMATICS_EMAIL` / `_PASSWORD` | service account |
| `OPENROUTER_API_KEY` | OpenRouter key, used for embeddings (keep it in `.env` only) |
| `OPENROUTER_EMBED_MODEL` | e.g. `nvidia/llama-nemotron-embed-vl-1b-v2:free`. With the key set, embeddings use OpenRouter |
| `OPENROUTER_BASE_URL` | optional, default `https://openrouter.ai/api/v1` |
| `ANTHROPIC_FOUNDRY_BASE_URL` / `OLLAMA_EMBED_MODEL` | legacy Ollama embeddings, used only when the OpenRouter vars are not set |
| `LLM_PROVIDER` | `split` (IFM for simple turns, Claude for big ones; default when `IFM_API_KEY` is set), `claude` (default otherwise) or `ifm` |
| `IFM_API_KEY` | IFM API key (required for `split` / `ifm`) |
| `IFM_MODEL` | default `IFM/K2-Horizon-375B-A23B` |
| `IFM_BASE_URL` | default `https://api.ifm.ai/v1` |
| `IFM_TEMPERATURE` / `IFM_TOP_P` | defaults `1.0` / `0.95` (K2 Horizon recommended) |
| `IFM_REASONING_EFFORT` | optional: `low` / `high`. Unset = server default (high). `low` is faster for tool loops |
| `IFM_TIMEOUT` / `IFM_DEADLINE` | seconds per IFM attempt (default `20`) / total budget per turn including retries (default `30`). On expiry the turn falls back to Claude |
| `FASTPATH` | `on` (default) / `off`: no-model replies for greetings, bare CIDs and Laya-confirmed lookups |
| `LAYA_URL` | optional, e.g. `http://<laya-host>:8000/v1/systemone`. Without it only the rule-based fast path runs |
| `LAYA_API_KEY` / `LAYA_MODEL` | optional key / model slot (default `english`) |
| `LAYA_TIMEOUT` / `LAYA_MIN_CONFIDENCE` | default `1.5` seconds / `0.85` |
| `IFM_MAX_TOKENS` | optional. Unset by default: reasoning tokens count toward the cap, so keep it high if set |
| `SENDGRID_API_KEY` | SMTP password for sendgrid.net relay |
| `SUPPORT_TO` / `SUPPORT_CC` / `SUPPORT_FROM` | ticket email routing |
| `APP_ADMIN_TOKEN` | secret for `/api/admin/tickets` |


API BTN FRONTEND AND BACKEND

1. Send Chat Message
Endpoint: POST /api/chat
Triggered by: The send() function in App.jsx when you type a message and press Enter or click send.
Payload (JSON):
json
{
  "sessionId": "a-uuid-string",
  "message": "LTZ1900201" 
}
Backend Logic:
It retrieves the session from disk.
It calls the AI (claude_chat.py) which might trigger tools like search_customer or run_diagnosis.
It returns the AI's text response and any "Cards" (like the Chart or Ticket reference) to be displayed.
2. Fetch Session History
Endpoint: GET /api/history?sessionId=...
Triggered by: The useEffect hook on initial page load in App.jsx.
Backend Logic:
It looks for a saved JSON file matching the sessionId.
It returns a list of previous messages so the chat persists if the user refreshes the page.
3. Reset Chat
Endpoint: POST /api/reset
Triggered by: The newChat() function in App.jsx when you click the "New chat" button in the top bar.
Payload (JSON):
json
{
  "sessionId": "a-uuid-string"
}
Backend Logic:
It clears the history list in the session file, starting the conversation over from scratch for that ID.

## LLM routing (IFM for simple turns, Claude for big ones)
`LLM_ROUTING` (or `LLM_PROVIDER`) controls which model answers (see `router.py`); `GET /healthz` reports the active mode.

| Mode | Behaviour |
|---|---|
| `split` | IFM handles the simple stage, Claude handles the rest |
| `claude` | Claude for everything (original behaviour) |
| `ifm` | IFM for everything, with all tools |

**Stage rules in `split` mode**
- **Simple, IFM** (only the `search_customer` tool): greetings, name/CID lookup, and the "which site is yours?" list when several sites match.
- **Big, Claude** (all tools): everything after a customer has been matched. That covers diagnosis, the health report, troubleshooting advice, past-case recall and tickets. Any message asking for a human / ticket / escalation also goes to Claude. Once a conversation reaches Claude it stays there.
- If IFM finds exactly one matching site, or tries a tool it wasn't given, the same turn is handed to Claude.
- If the IFM call fails, the turn falls back to Claude. The log shows which model answered each turn.
- To change what counts as simple or big, edit `choose_stage()` / `ESCALATION_RE` in `router.py`.

**Files**
- `prompts.py` - system prompt and tool schemas shared by both models.
- `history_format.py` - one history format for sessions (OpenAI-style), so a conversation can switch models mid-session. Old Anthropic-format sessions are migrated automatically.
- `claude_chat.py` / `ifm_chat.py` - the two model back-ends. `ifm_chat.py` uses IFM's OpenAI-compatible Chat Completions API (`openai` package).
- Embeddings / RAG use OpenRouter when `OPENROUTER_API_KEY` + `OPENROUTER_EMBED_MODEL` are set, otherwise Ollama.

## Embeddings (RAG)
- Each stored vector is tagged with the model that made it. After changing the embedding model, older vectors are ignored (never mixed). Past tickets need re-embedding to be found again; new tickets are embedded automatically.
- Free OpenRouter models are rate limited. Repeated texts are cached in memory, and after a 429 the app pauses embeddings for 60 seconds; chat keeps working without recall meanwhile.

## IFM multi-turn note
IFM requires every assistant message in the history to carry `reasoning_content` (empty string allowed). `ifm_chat.py` stores it from IFM replies, replays it verbatim, and sends `""` for turns written by Claude.

## Streaming
`/api/chat/stream` sends `: keep-alive` comment lines every 10s while a model is working, so proxies do not drop an idle connection. Behind nginx also set `proxy_buffering off;`, `proxy_http_version 1.1;` and `proxy_read_timeout 300s;` for `/api/`.

## Fast responses
1. **Fast path (`fastpath.py`)**, simple stage only (no customer matched yet), before any model call:
   - A pure greeting ("hi", "hello", "hi I'm Adolf") gets the canned reply instantly.
   - A message that is just a CID (`LTZ1900201`, `cid: LTZ1900201`) runs `search_customer` directly. Several matches: the numbered list is built in code. One match: Claude continues from the result. No match: the normal IFM path handles it.
   - With `LAYA_URL` set, a short message (8 words or fewer) that the Laya classifier labels `customer_lookup` at confidence 0.85 or more is searched directly in the same way. Laya never blocks a request: 1.5s timeout, and after 3 failures in a row it is skipped for 60s.
2. **IFM retries (`ifm_chat.py`)**: `400 Upstream request failed` is retried up to 3 times; 429/500/502/503/504 and connection errors up to 4 times with 1s/2s/4s waits. Timeouts and other errors are not retried: the router falls back to Claude. All retries share the `IFM_DEADLINE` budget.
3. **Request clean-up before sending to IFM**: assistant turns with no text and no tool calls are dropped, and back-to-back user messages are merged (the gateway rejects them).
4. Streaming and `reasoning_effort` are not used with IFM: the RAG project measured gateway 400s with both.

## NOC console, cases and conversations (merged from the former `backend/app`)
Everything runs from this folder (`uvicorn main:app`). The React frontend's calls are served by `main.py`:

| Area | Routes | Modules |
|---|---|---|
| Customer chat | `/api/session/start`, `/api/chat`, `/api/chat/stream`, `/api/history`, `/api/updates`, `/api/feedback` | `sessions.py`, `router.py` |
| Conversation list | `/api/conversations` (+ `/new`, `/rename`, `/delete`) | `conversations.py` |
| Login | `/api/auth/login`, `/logout`, `/staff-login`, `/me` | `auth.py` |
| Live hand-over | `/api/noc/queue`, `session/{sid}`, `takeover`, `reply`, `release`, `presence` | `main.py` |
| Cases + learning | `/api/noc/cases`, `case/{ref}`, `assign`, `case/{ref}/status`, `resolutions`, `knowledge`, `suggest-lesson` | `itsm.py`, `knowledge.py`, `lesson.py` |
| Roster, protected sites, clients | `/api/noc/roster`, `schedule`, `sensitive-sites`, `clients` | `roster.py`, `auth.py` |

Model tools: `search_customer`, `run_diagnosis`, `log_ticket` (creates a CS case + email), `check_ticket_status`,
`request_human`, `log_resolution`, `search_knowledge`, `web_search`, `recall_similar_cases`.

Extra environment variables: `ADMIN_TOKEN`/`APP_ADMIN_TOKEN` (NOC access without login), `LIQUIDMATICS_BASE/EMAIL/PASSWORD`,
`LIQUID_STAFF_DOMAINS`, `LIQUID_MANAGERS`, `ITSM_OPCO/ASSIGNED_GROUP/CASE_PREFIX`, `FOLLOWUP_MINUTES`,
`WEB_SEARCH_PROVIDER` + `WEB_SEARCH_API_KEY`, `SUPPORT_TO/CC/FROM`, `SENDGRID_API_KEY`, `CORS_ORIGINS`.
`LLM_PROVIDER=auto|anthropic|openrouter` from the old setup is ignored (routing falls back to its default).

Multi-worker notes: sessions reload when another worker changes them, case numbers and the hand-over queue use file locks,
and only one worker runs the follow-up watchdog.
