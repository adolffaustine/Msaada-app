"""Central settings for the Msaada backend (all from environment / .env)."""
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# APP_DATA_DIR / APP_ADMIN_TOKEN are the names the old backend used; DATA_DIR / ADMIN_TOKEN also work.
DATA_DIR = Path(os.getenv("APP_DATA_DIR") or os.getenv("DATA_DIR") or "./data").resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)

ADMIN_TOKEN = os.getenv("APP_ADMIN_TOKEN") or os.getenv("ADMIN_TOKEN") or ""
CORS_ORIGINS = [o.strip() for o in os.getenv(
    "CORS_ORIGINS",
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost,"
    "http://chatbot.liquidmatics.co.tz,https://chatbot.liquidmatics.co.tz",
).split(",") if o.strip()]

LIQUIDMATICS_BASE = os.getenv("LIQUIDMATICS_BASE", "https://automation.liquidmatics.co.tz")
LIQUIDMATICS_EMAIL = os.getenv("LIQUIDMATICS_EMAIL", "")
LIQUIDMATICS_PASSWORD = os.getenv("LIQUIDMATICS_PASSWORD", "")

LIQUID_STAFF_DOMAINS = {d.strip().lower() for d in os.getenv("LIQUID_STAFF_DOMAINS", "liquidtech.co.tz").split(",") if d.strip()}
LIQUID_MANAGERS = {e.strip().lower() for e in os.getenv(
    "LIQUID_MANAGERS", "afka.charles@liquidtech.co.tz,adolf.faustine@liquidtech.co.tz").split(",") if e.strip()}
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
