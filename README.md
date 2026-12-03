# Msaada — AI customer support (React + FastAPI + Claude + Chroma)

## Stack
- **Backend:** Python 3.10+, FastAPI, httpx, the official `anthropic` SDK, ChromaDB.
- **Frontend:** React 18 + Vite, ECharts.
- **LLM:** Anthropic Claude Sonnet (your own API key).
- **Vector store:** Chroma (local persistent, default MiniLM embeddings).
- **Storage:** JSON files under `DATA_DIR` (sessions, cases, roster, conversations, feedback).