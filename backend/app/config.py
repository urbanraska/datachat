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

# --- Postgres (the "coffee shop" target database, phase 1) -------------------------------------
# Connection strings are read from the environment, never stored in the app database or in sessions.
# The defaults match docker-compose.yml and are DEV-ONLY passwords.
PG_COFFEE_DSN = os.getenv("DATACHAT_PG_COFFEE_DSN", "postgresql://datachat_ro:datachat_ro_dev@localhost:5433/coffee")
PG_COFFEE_OWNER_DSN = os.getenv("DATACHAT_PG_COFFEE_OWNER_DSN", "postgresql://datachat_owner:datachat_owner_dev@localhost:5433/coffee")  # seeding only
PG_APP_DSN = os.getenv("DATACHAT_PG_APP_DSN", "postgresql://datachat_app:datachat_app_dev@localhost:5433/datachat_app")
PG_STATEMENT_TIMEOUT_MS = int(os.getenv("DATACHAT_PG_STATEMENT_TIMEOUT_MS", "5000"))
PG_CONNECT_TIMEOUT_S = int(os.getenv("DATACHAT_PG_CONNECT_TIMEOUT_S", "5"))

# --- Schema search: keyword (default) | vector | hybrid ----------------------------------------------
SEARCH_MODE = os.getenv("DATACHAT_SEARCH_MODE", "keyword")
EMBEDDER = os.getenv("DATACHAT_EMBEDDER", "hash")              # hash (offline, lexical) | gemini
EMBED_MODEL = os.getenv("DATACHAT_EMBED_MODEL", "gemini-embedding-001")
EMBED_DIM = int(os.getenv("DATACHAT_EMBED_DIM", "256"))        # 256 for hash; use 768 for gemini

# --- Masking of sample values before they can reach a prompt ----------------------------------------
MASKER = os.getenv("DATACHAT_MASKER", "regex")                 # regex | sdp (Google Sensitive Data Protection)
GCP_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", os.getenv("DATACHAT_GCP_PROJECT", ""))

# --- Logging -----------------------------------------------------------------------------------------
LOG_FORMAT = os.getenv("DATACHAT_LOG_FORMAT", "json")          # json | off

CORS_ORIGINS = os.getenv("DATACHAT_CORS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
CONFORMAL_FILE = DATA_DIR / "conformal.json"

# Phase 2: reviewer agent (Google ADK). Off by default; the app works without google-adk installed.
REVIEWER = os.getenv("DATACHAT_REVIEWER", "off")                       # off | on
REVIEWER_MODEL = os.getenv("DATACHAT_REVIEWER_MODEL", "")              # empty = same model as GEMINI_MODEL
REVIEWER_TIMEOUT_S = float(os.getenv("DATACHAT_REVIEWER_TIMEOUT_S", "20"))

# Phase 3b: document question answering. LangChain loaders and splitter, chunks stored in Postgres with pgvector.
DOCS = os.getenv("DATACHAT_DOCS", "on")                                # on | off
DOCSTORE = os.getenv("DATACHAT_DOCSTORE", "pg")                        # pg (pgvector, the real one) | memory (tests, no database)
DOC_MAX_MB = float(os.getenv("DATACHAT_DOC_MAX_MB", "5"))              # per file
DOC_MAX_FILES = int(os.getenv("DATACHAT_DOC_MAX_FILES", "5"))          # per workspace
DOC_MAX_PAGES = int(os.getenv("DATACHAT_DOC_MAX_PAGES", "150"))        # per PDF
DOC_MAX_CHUNKS = int(os.getenv("DATACHAT_DOC_MAX_CHUNKS", "400"))      # per workspace; also caps embedding cost
DOC_CHUNK_SIZE = int(os.getenv("DATACHAT_DOC_CHUNK_SIZE", "900"))      # characters
DOC_CHUNK_OVERLAP = int(os.getenv("DATACHAT_DOC_CHUNK_OVERLAP", "150"))
DOC_TOP_K = int(os.getenv("DATACHAT_DOC_TOP_K", "5"))                  # excerpts sent to the model
DOC_TTL_HOURS = float(os.getenv("DATACHAT_DOC_TTL_HOURS", "24"))       # uploads are deleted after this long
