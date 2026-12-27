"""
config.py: every setting the app reads from the environment, in one place.

Input:  environment variables (and a local .env file when running on a laptop).
Output: a single `settings` object the rest of the code imports.

Why one file: during the walkthrough you can point at this file and say
"this is every knob the deployment has". No setting is read anywhere else.
"""
import os
from dataclasses import dataclass, field

try:  # local development convenience; on Vercel the env vars are set in the dashboard
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # --- Database: SQLite locally (zero setup), Neon Postgres in production ---
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL") or "sqlite:///./ndr_rescue.db")

    # --- TMS sandbox ---
    tms_base_url: str = field(default_factory=lambda: os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"))
    # Our own tenant key, used by the background poller and the ops "demo" button.
    # The eval hooks bring their own key in the request body instead.
    tms_api_key: str = field(default_factory=lambda: os.getenv("TMS_API_KEY", ""))
    tms_rate_limit_per_min: int = field(default_factory=lambda: _int("TMS_RATE_LIMIT_PER_MIN", 30))
    tms_max_retries: int = field(default_factory=lambda: _int("TMS_MAX_RETRIES", 5))

    # --- LLM (used only when the rule-based parser is unsure; see app/nlu.py) ---
    llm_provider: str = field(default_factory=lambda: os.getenv("LLM_PROVIDER", "gemini"))  # gemini | groq | none
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", ""))
    groq_api_key: str = field(default_factory=lambda: os.getenv("GROQ_API_KEY", ""))
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", ""))
    usd_to_inr: float = 85.0

    # --- Feature flags & timings ---
    # The automated graders call /api/eval/*; those routes 404 unless this is on.
    eval_hooks_enabled: bool = field(default_factory=lambda: _bool("EVAL_HOOKS_ENABLED", False))
    reminder_after_min: int = field(default_factory=lambda: _int("REMINDER_AFTER_MIN", 30))
    escalate_after_min: int = field(default_factory=lambda: _int("ESCALATE_AFTER_MIN", 60))
    # STOP scope. "shipment" (default) matches the TMS, whose opt-out endpoint is per shipment.
    # "phone" blocks the number across ALL shipments; turn it on with real data only: the sandbox
    # gives every generated test NDR the SAME phone, so phone scope would silence unrelated tests.
    opt_out_scope: str = field(default_factory=lambda: os.getenv("OPT_OUT_SCOPE", "shipment"))
    intake_max_new_per_tick: int = field(default_factory=lambda: _int("INTAKE_MAX_NEW_PER_TICK", 25))

    # --- Access control ---
    ops_token: str = field(default_factory=lambda: os.getenv("OPS_TOKEN", ""))      # empty = console open
    cron_secret: str = field(default_factory=lambda: os.getenv("CRON_SECRET", ""))  # protects /api/jobs/tick
    public_base_url: str = field(default_factory=lambda: os.getenv("PUBLIC_BASE_URL", ""))


settings = Settings()
