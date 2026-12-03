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
`LLM_PROVIDER` controls which model answers (see `router.py`); `GET /healthz` reports the active mode.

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
