from pathlib import Path
from pydantic_settings import BaseSettings
from typing import Optional

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    # Database (Supabase)
    SUPABASE_URL: Optional[str] = None
    SUPABASE_ANON_KEY: Optional[str] = None
    SUPABASE_SERVICE_ROLE_KEY: Optional[str] = None

    # Optional direct Postgres (for local dev or tooling)
    DATABASE_URL: Optional[str] = None

    # Redis
    REDIS_URL: str = "redis://localhost:6379"

    # LLM
    OPENAI_API_KEY: Optional[str] = None
    ANTHROPIC_API_KEY: Optional[str] = None
    ANTHROPIC_MODEL: str = "claude-sonnet-5-5"
    # Lifetime spend ceiling in USD, shared by all workers via the llm_budget table.
    # 0 (default) means Claude calls are refused: the guard fails closed.
    ANTHROPIC_TOTAL_BUDGET_USD: float = 0.0
    # Spend already incurred outside this ledger (e.g. earlier authorized tests); deducted from the cap.
    ANTHROPIC_PRIOR_SPEND_USD: float = 0.0
    # Optional USD-per-million-token override (both must be set). Unset: price comes from the
    # known-model table in llm_budget.py, and an unknown model is refused.
    ANTHROPIC_INPUT_USD_PER_MTOK: Optional[float] = None
    ANTHROPIC_OUTPUT_USD_PER_MTOK: Optional[float] = None
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-3.5-flash"
    GEMINI_EMBEDDING_MODEL: str = "text-embedding-004"
    VERTEX_PROJECT_ID: Optional[str] = None
    VERTEX_LOCATION: str = "us-central1"
    VERTEX_MODEL: str = "google/gemini-2.0-flash-lite-001"
    LLM_PROVIDER: str = "openai"  # openai | anthropic | gemini | vertex

    # Performance / timeouts
    # Upper bound for a single LLM response generation (seconds).
    LLM_TIMEOUT_SECONDS: float = 20.0
    # Upper bound for context/memory retrieval before falling back to empty context (seconds).
    CONTEXT_RETRIEVAL_TIMEOUT_SECONDS: float = 1.5
    # Upper bound for optional contradiction detection (seconds).
    CONFLICT_DETECTION_TIMEOUT_SECONDS: float = 2.0
    # Run conflict detection inline (slower) vs best-effort background.
    ENABLE_INLINE_CONFLICT_DETECTION: bool = False
    # If Celery isn't available, run reflection inline (very slow). Keep disabled for snappy chat.
    ENABLE_REFLECTION_SYNC_FALLBACK: bool = False

    # Importance scoring
    IMPORTANCE_CORE_THRESHOLD: float = 0.75
    IMPORTANCE_USE_LLM: bool = True
    # Explicit-correction supersession stays OFF until staging validation
    # confirms the LLM correction marker is reliable; while off, no
    # existing memory is ever auto-hidden.
    MEMORY_SUPERSESSION_ENABLED: bool = False
    # Read-path correction ordering: a validated explicit correction sorts
    # ahead of the fact it corrects. Separate from the supersession gate -
    # no status flip, no importance mutation, no supersession row, and
    # flipping it restores pure importance ordering with no data change.
    # Read-path correction ordering: a validated explicit correction sorts
    # ahead of the fact it corrects. Separate from the supersession gate -
    # no status flip, no importance mutation, no supersession row, and
    # flipping it restores pure importance ordering with no data change.
    # Measured 13 Dec 2026: with the sectioned prompt this changes nothing
    # (the newer fact already sorts first by recency), so it stays OFF until
    # there is a case it actually moves. The correction marker is still
    # stored, which is what supersession and the UI read.
    MEMORY_CORRECTION_ORDERING_ENABLED: bool = False
    # Safety bound on facts extracted from one message, not a working budget.
    # It used to be 3, which discarded most of a long profile message.
    IMPORTANCE_MAX_FACTS_PER_MESSAGE: int = 40
    # One embedding request per stored fact, so facts can be ranked
    # semantically against the question. Costs embedding quota per fact.
    MEMORY_FACT_EMBEDDINGS: bool = False
    # Storage floor for a fact. 0.6 used to drop every ordinary preference
    # (0.55); instructions and projects score far above this.
    IMPORTANCE_STORE_MIN: float = 0.4
    SANCTUARY_MIN_USER_MESSAGES: int = 10

    # App
    FRONTEND_URL: str = "http://localhost:3000"
    BACKEND_URL: str = "http://localhost:8000"

    # Security
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 1 week
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30
    RATE_LIMIT_PER_MINUTE: int = 60
    LOGIN_ATTEMPT_LIMIT: int = 5
    LOGIN_ATTEMPT_WINDOW_SECONDS: int = 900
    AUDIT_RETENTION_DAYS: int = 90
    AUDIT_STORE_PII: bool = False
    TRUST_PROXY_HEADERS: bool = False
    MAX_MESSAGES_PER_DAY: int = 50
    MAX_MESSAGES_PER_HOUR: int = 20

    # Encryption
    ENCRYPTION_KEY: Optional[str] = None

    # Google OAuth
    GOOGLE_CLIENT_ID: Optional[str] = None

    # Tool sandbox
    TOOL_SANDBOX_URL: Optional[str] = None

    # Resend (email)
    RESEND_API_KEY: Optional[str] = None

    # Server-only owner analytics access. Empty denies everyone.
    ANALYTICS_OWNER_USER_IDS: str = ""

    # Observability
    SENTRY_DSN: Optional[str] = None
    SENTRY_ENVIRONMENT: str = "development"
    SENTRY_TRACES_SAMPLE_RATE: float = 0.0

    class Config:
        env_file = str(_ENV_FILE)


settings = Settings()
