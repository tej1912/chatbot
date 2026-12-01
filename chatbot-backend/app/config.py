import logging

from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("config")

DEV_SESSION_SECRET = "dev-only-insecure-session-secret-change-me"
DEFAULT_DATABASE_URL = "postgresql+psycopg2://user:password@localhost:5432/dbname"  # placeholder: set DATABASE_URL in .env


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # DB
    database_url: str = DEFAULT_DATABASE_URL

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # LLM order: OpenAI (main) -> Groq -> OpenRouter. A provider with no key is skipped.
    # OPENAI_API_KEY is also used for embeddings when EMBEDDING_PROVIDER=openai.
    openai_api_key: str = ""
    openai_fast_model: str = "gpt-6-luna"
    openai_complex_model: str = "gpt-6-luna"
    # GPT-6 models think before answering by default (effort "medium"), which would eat the whole
    # 350-token answer limit. "none" = answer straight away (Luna supports it). Empty = do not send.
    openai_reasoning_effort: str = "none"
    openai_timeout_seconds: float = 20.0
    groq_api_key: str = ""
    groq_fast_model: str = "openai/gpt-oss-20b"
    groq_complex_model: str = "openai/gpt-oss-120b"

    llm_timeout_seconds: float = 25.0

    # Optional last fallback: OpenRouter (free models). Empty key = disabled.
    # The model list lives in .env only (free models change often), comma separated, tried in order.
    openrouter_api_key: str = ""
    openrouter_models: str = ""
    openrouter_timeout_seconds: float = 20.0

    # Embeddings
    embedding_provider: str = "openai"  # "local" needs the fastembed package (not in requirements)
    voyage_api_key: str = ""
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 384
    embedding_cache_dir: str = "/models"

    # Reranker
    rerank_enabled: bool = False
    cohere_api_key: str = ""

    # Guardrails
    retrieval_confidence_threshold: float = 0.40
    # "basic" = regex only (free, instant). "nemo" = regex first, then NVIDIA
    # NeMo Guardrails self-check-input rail (free software, but 1 extra LLM
    # call per uncached message).
    guardrails_mode: str = "basic"
    # Which provider runs the NeMo safety check: "groq" (default) or "openai".
    # The three guard_llm_* values below override the provider defaults when set.
    guard_provider: str = "groq"
    guard_llm_base_url: str = ""  # empty -> provider default
    guard_llm_model: str = ""  # empty -> groq: openai/gpt-oss-20b, openai: OPENAI_FAST_MODEL
    guard_llm_api_key: str = ""  # empty -> GROQ_API_KEY / OPENAI_API_KEY (by provider)
    guard_reasoning_effort: str = ""  # empty -> groq: low, openai: OPENAI_REASONING_EFFORT
    guard_timeout_seconds: float = 6.0
    # If the NeMo check errors or times out: "open" = let the message through
    # (regex already passed), "closed" = block it.
    guard_fail_mode: str = "open"

    # Optional JSON to add/override model prices (USD per 1M tokens), used only
    # for the admin cost estimate: {"model-name": [input_price, output_price]}
    model_prices_json: str = ""

    # App / security
    app_env: str = "development"
    cors_origins: str = "*"
    session_ttl_seconds: int = 1800  # Redis chat-history TTL
    # false = admin console and admin API open, no password (put the admin behind your own
    # network/VPN/proxy auth). true = every admin call needs the X-Admin-Key header.
    admin_auth: bool = False
    admin_api_key: str = ""
    session_secret: str = ""
    session_token_ttl_seconds: int = 43200  # signed session token lifetime (12h)
    turnstile_secret: str = ""  # empty = captcha check skipped

    # Rate limits + spend caps
    rate_limit_per_minute: int = 20  # per session
    rate_limit_ip_per_minute: int = 30
    rate_limit_ip_per_day: int = 300
    rate_limit_new_session_per_minute: int = 10  # per IP
    daily_llm_message_cap: int = 3000  # global, LLM-answered messages/day
    daily_token_cap: int = 2_000_000  # global, ESTIMATED tokens/day

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def effective_session_secret(self) -> str:
        return self.session_secret or DEV_SESSION_SECRET

    @property
    def effective_guard_api_key(self) -> str:
        if self.guard_llm_api_key:
            return self.guard_llm_api_key
        return self.openai_api_key if self._guard_is_openai else self.groq_api_key

    @property
    def _guard_is_openai(self) -> bool:
        return self.guard_provider.strip().lower() == "openai"

    @property
    def effective_guard_base_url(self) -> str:
        if self.guard_llm_base_url:
            return self.guard_llm_base_url
        return "https://api.openai.com/v1" if self._guard_is_openai else "https://api.groq.com/openai/v1"

    @property
    def effective_guard_model(self) -> str:
        if self.guard_llm_model:
            return self.guard_llm_model
        return self.openai_fast_model if self._guard_is_openai else "openai/gpt-oss-20b"

    @property
    def effective_guard_reasoning_effort(self) -> str:
        if self.guard_reasoning_effort:
            return self.guard_reasoning_effort
        return self.openai_reasoning_effort if self._guard_is_openai else "low"

    def production_problems(self) -> list[str]:
        """Config mistakes that must block startup when APP_ENV=production."""
        problems = []
        if self.database_url == DEFAULT_DATABASE_URL:
            problems.append("DATABASE_URL must be set (postgresql+psycopg2://...)")
        if self.admin_auth and (not self.admin_api_key or len(self.admin_api_key) < 24):
            problems.append("ADMIN_API_KEY must be set (24+ chars)")
        if self.embedding_provider == "openai" and not self.openai_api_key:
            problems.append("OPENAI_API_KEY must be set when EMBEDDING_PROVIDER=openai")
        if not self.session_secret or len(self.session_secret) < 32:
            problems.append("SESSION_SECRET must be set (32+ chars)")
        if "*" in self.cors_origin_list or not self.cors_origin_list:
            problems.append("CORS_ORIGINS must list your real site origin(s), not '*'")
        return problems


settings = Settings()