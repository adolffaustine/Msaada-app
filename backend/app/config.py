import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

DATA_DIR = Path(os.getenv("DATA_DIR", "./data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

ADMIN_TOKEN = os.getenv("APP_ADMIN_TOKEN", "")
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip()]

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "auto").strip().lower()  # auto | anthropic | openrouter
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
OPENROUTER_MODELS = [
    m.strip()
    for m in os.getenv(
        "OPENROUTER_MODELS",
        "openrouter/free,meta-llama/llama-3.3-70b-instruct:free,qwen/qwen-2.5-72b-instruct:free,google/gemma-3-27b-it:free",
    ).split(",")
    if m.strip()
]

LIQUIDMATICS_BASE = os.getenv("LIQUIDMATICS_BASE", "https://automation.liquidmatics.co.tz")
LIQUIDMATICS_EMAIL = os.getenv("LIQUIDMATICS_EMAIL", "")
LIQUIDMATICS_PASSWORD = os.getenv("LIQUIDMATICS_PASSWORD", "")

LIQUID_STAFF_DOMAINS = {d.strip().lower() for d in os.getenv("LIQUID_STAFF_DOMAINS", "liquidtech.co.tz").split(",") if d.strip()}
LIQUID_MANAGERS = {e.strip().lower() for e in os.getenv("LIQUID_MANAGERS", "afka.charles@liquidtech.co.tz,adolf.faustine@liquidtech.co.tz").split(",") if e.strip()}
LIQUID_CTOS = {e.strip().lower() for e in os.getenv("LIQUID_CTOS", "").split(",") if e.strip()}

ITSM_OPCO = os.getenv("ITSM_OPCO", "Tanzania")
ITSM_ASSIGNED_GROUP = os.getenv("ITSM_ASSIGNED_GROUP", "Raha Helpdesk")
ITSM_CASE_PREFIX = os.getenv("ITSM_CASE_PREFIX", "CS")
ITSM_BASE_URL = os.getenv("ITSM_BASE_URL", "")
ITSM_TOKEN = os.getenv("ITSM_TOKEN", "")

FOLLOWUP_MINUTES = int(os.getenv("FOLLOWUP_MINUTES", "60"))

WEB_SEARCH_PROVIDER = os.getenv("WEB_SEARCH_PROVIDER", "serper").lower()
WEB_SEARCH_API_KEY = os.getenv("WEB_SEARCH_API_KEY", "")

SESSION_TTL_SECONDS = 60 * 24 * 60 * 60  # 60 days