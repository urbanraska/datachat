"""Central configuration. Everything is overridable via environment variables."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Load backend/.env if it exists (copy .env.example to .env and fill in GEMINI_API_KEY).
# Real environment variables always win over the file, so `$env:GEMINI_API_KEY = "..."` still works.
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:   # python-dotenv is in requirements.txt; if missing, only real environment variables are used
    pass
DATA_DIR = Path(os.getenv("DATACHAT_DATA_DIR", BASE_DIR / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
DEMO_DB = DATA_DIR / "demo.db"
APP_DB = DATA_DIR / "app.db"

# --- LLM ---------------------------------------------------------------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
# "gemini" | "mock" | "auto" (gemini when a key is present, otherwise mock)
PROVIDER = os.getenv("DATACHAT_PROVIDER", "auto")
LLM_TIMEOUT_S = float(os.getenv("DATACHAT_LLM_TIMEOUT_S", "60"))   # give up on one model call after this long (no silent hangs)

# --- Agentic retrieval ---------------------------------------------------
AGENTIC_DEFAULT = os.getenv("DATACHAT_AGENTIC", "1") not in ("0", "false", "False", "")
MAX_AGENT_STEPS = int(os.getenv("DATACHAT_MAX_AGENT_STEPS", "6"))   # hard cap on research-loop turns per question

# --- Safety limits -----------------------------------------------------
MAX_ROWS = int(os.getenv("DATACHAT_MAX_ROWS", "500"))
MAX_RESULT_BYTES = int(os.getenv("DATACHAT_MAX_RESULT_BYTES", str(2_000_000)))
QUERY_TIMEOUT_S = float(os.getenv("DATACHAT_QUERY_TIMEOUT_S", "5"))
# VM-step budget: progress handler fires every PROGRESS_N ops; abort after MAX_TICKS callbacks.
PROGRESS_N = 1000
MAX_TICKS = int(os.getenv("DATACHAT_MAX_TICKS", "30000"))  # ~30M VM ops
MAX_UPLOAD_MB = int(os.getenv("DATACHAT_MAX_UPLOAD_MB", "25"))
SESSION_TTL_HOURS = float(os.getenv("DATACHAT_SESSION_TTL_HOURS", "6"))
RATE_LIMIT_PER_MIN = int(os.getenv("DATACHAT_RATE_LIMIT_PER_MIN", "30"))

# --- Grounding ---------------------------------------------------------
SMALL_SCHEMA_TABLES = 8     # send the whole schema when it has this many tables or fewer
TOP_K_TABLES = 6
SAMPLE_VALUE_MAX_LEN = 40
ENUM_MAX_DISTINCT = 12      # show full value list for low-cardinality text columns

CORS_ORIGINS = os.getenv("DATACHAT_CORS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
CONFORMAL_FILE = DATA_DIR / "conformal.json"
