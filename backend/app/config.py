"""
Environment-driven configuration.

Expected env vars:
  OPENAI_API_KEY        — for embeddings (text-embedding-3-small)
  ANTHROPIC_API_KEY     — for Claude classification
  REDIS_URL             — redis-stack connection string (default: redis://localhost:6379)
  POLL_INTERVAL_SECONDS — how often the ingestion loop runs (default: 3600)
  VECTOR_THRESHOLD      — cosine similarity floor for passing pre-filter (default: 0.35)
  SOURCES_ENABLED       — comma-separated list: pubmed,arxiv,biorxiv,medrxiv,openalex,chemrxiv
  ARXIV_CATEGORIES      — comma-separated arXiv categories to poll (default: q-bio,cs.LG)
  MAX_PAPERS_PER_TICK   — cap on new papers screened per ingestion tick (0 = unlimited)
  PDF_MAX_BYTES         — maximum temporary PDF download/upload (default: 20 MiB)
  CLASSIFY_MODEL        — Claude model for Stage-2 paper classification only
                          (default: claude-haiku-4-5). Runs on the Batch API with
                          the shared context corpus prompt-cached, so it's the
                          highest-volume, cost-sensitive call.
  CLASSIFICATION_MODEL  — Claude model for the quality-sensitive auxiliary calls
                          (PDF context extraction, abstract summarization)
                          (default: claude-sonnet-4-6). NOT used by classify().
  AUTH_DISABLED         — set true to disable API auth (dev only). Default false:
                          auth is FAIL-CLOSED — /api/* requires a bearer token.
  API_AUTH_TOKEN        — optional static bearer token mapping to the default
                          tenant (single-tenant/Phase-1a bridge). Empty = rely on
                          per-tenant tokens only.
  ENV                   — "production" disables auto-docs and the /→/dev
                          redirect. Default "development".
  SERVER_NAME           — display name clients show for this server
  PUBLIC_SERVER_URL     — public origin clients connect to; used in invite links
  CORS_ALLOWED_ORIGINS  — comma-separated browser origins allowed to call the API
                          (no wildcard; default http://localhost:5173).
  CORS_ALLOWED_ORIGIN_REGEX — optional regex for extra browser origins (full match)
  RATE_LIMIT_ENABLED    — set false to disable slowapi rate limiting (default true).
  RATE_LIMIT_DEFAULT / RATE_LIMIT_INGEST / RATE_LIMIT_EXPENSIVE
                          — slowapi limit strings ("<count>/<period>") for the
                          global default, the ingest tick, and the per-request
                          LLM/embedding endpoints.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .models import Source

# Version of the server-client contract (discovery, invites, connect links).
# Raise it only for changes that older clients cannot handle.
PROTOCOL_VERSION = 1

ALL_SOURCES = [s.value for s in Source]

# ChemRxiv's public API is currently behind a Cloudflare bot challenge that a
# plain HTTP client can't pass, so it's excluded from the default set (it stays a
# valid choice if explicitly enabled). See ChemrxivSource in pipeline/sources.py.
DEFAULT_SOURCES = [s for s in ALL_SOURCES if s not in ("chemrxiv", "hal", "scielo", "jstage")]

# The only hosts that may reach, or script against, a server without auth.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def parse_origin(value: str) -> tuple[str, str, int | None]:
    """Split an HTTP(S) origin into lowercase (scheme, host, port).

    Raises ValueError for anything that is not just an origin. One trailing
    slash is allowed. The raw text is checked first because urlsplit silently
    drops some control characters.
    """
    if any(c.isspace() or c in "\\?#" or unicodedata.category(c) in ("Cc", "Cf") for c in value):
        raise ValueError("must not contain whitespace, control characters, backslashes, a query or a fragment")
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.hostname:
        raise ValueError("must be an absolute HTTP(S) URL with a hostname")
    # "is not None" also catches empty userinfo, as in http://@host.
    if url.username is not None or url.password is not None:
        raise ValueError("must not contain credentials")
    if url.path not in ("", "/"):
        raise ValueError("must not contain a path")
    try:
        port = url.port
    except ValueError:
        raise ValueError("has an invalid port") from None
    host = url.hostname.lower()
    # Catches what urlsplit tolerates, such as an empty port ("host:").
    if port == 0 or url.netloc.lower() != _netloc(host, port):
        raise ValueError("has an invalid host or port")
    return url.scheme, host, port


def _netloc(host: str, port: int | None) -> str:
    return (f"[{host}]" if ":" in host else host) + ("" if port is None else f":{port}")


def normalize_origin(value: str) -> str:
    """Return a valid origin in lowercase without a trailing slash or default port."""
    scheme, host, port = parse_origin(value)
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    return f"{scheme}://{_netloc(host, port)}"


class Config(BaseSettings):
    """Process-level configuration, sourced from environment variables.

    These are deployment-level defaults. Runtime-mutable knobs (poll interval,
    threshold, enabled sources) seed the user-editable Settings model on first
    boot but can then be changed via the API without restarting.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Validation errors reach the boot log; never echo keys or passwords there.
        hide_input_in_errors=True,
    )

    quota_context_items: int = Field(default=50, ge=0)
    quota_context_chars: int = Field(default=50000, ge=0)
    quota_backfill_runs: int = Field(default=5, ge=0)
    quota_pdf_pages: int = Field(default=100, ge=0)
    quota_classifications: int = Field(default=100, ge=0)
    quota_monthly_classifications: int = Field(default=1500, ge=0)
    quota_searches: int = Field(default=100, ge=0)
    quota_question_refreshes: int = Field(default=10, ge=0)

    openai_api_key: str = ""
    anthropic_api_key: str = ""

    # --- API authentication (central-tenancy Step 2 / deploy playbook 1a) ------
    # FAIL-CLOSED: every /api/* route except /api/health requires a valid bearer
    # token that resolves to a tenant. A deploy that forgets to configure tokens
    # returns 401, it never runs open. Flip auth_disabled only for local dev.
    auth_disabled: bool = False
    # Optional static bearer token that resolves to the DEFAULT tenant — the
    # Phase-1a "single static token per deployment" bridge for single-tenant
    # deploys. Empty = authenticate solely via per-tenant tokens (tenants.token_ref).
    api_auth_token: str = ""

    # --- Deployment environment (deploy playbook 1d) --------------------------
    # "production" trims FastAPI's own public surface: auto-docs (/docs, /redoc,
    # /openapi.json) are disabled and GET / returns a service banner instead of
    # redirecting to /dev. The operations dashboard is deployed separately by
    # Vercel; its /api/dev/* JSON endpoints stay mounted in every environment but
    # are bearer-token gated (dev/router.py). Anything
    # other than the exact string "production" (default "development") keeps the
    # dev conveniences — fail-safe toward dev, never accidentally the reverse.
    env: str = "development"

    context_search_mode: Literal["shared", "per_tenant"] = "shared"

    scielo_oai_endpoint: str = ""  # Collection-specific endpoint; configure before enabling.

    capture_failed_pairs: bool = False

    # --- CORS (deploy playbook 1b) --------------------------------------------
    # Browser origins allowed to call the API. No wildcard: defaults to the Vite
    # dev server so local dev works out of the box; set CORS_ALLOWED_ORIGINS to
    # the deployed frontend origin(s) (comma-separated) in production.
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173"]
    )
    # Optional regex for origins that can't be listed ahead of time, such as
    # preview deployments. Must match the whole origin; empty disables it.
    cors_allowed_origin_regex: str = ""

    @field_validator("cors_allowed_origin_regex")
    @classmethod
    def valid_origin_regex(cls, value: str) -> str:
        if value:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"CORS_ALLOWED_ORIGIN_REGEX is not a valid regex: {exc}") from exc
        return value

    @field_validator("cors_allowed_origins")
    @classmethod
    def no_wildcard_origins(cls, value: list[str]) -> list[str]:
        if any("*" in origin for origin in value):
            raise ValueError("CORS_ALLOWED_ORIGINS must list exact origins, not wildcards")
        normalized: list[str] = []
        for origin in value:
            try:
                normalized.append(normalize_origin(origin))
            except ValueError as exc:
                raise ValueError(f"CORS_ALLOWED_ORIGINS entries {exc}") from exc
        return normalized

    @model_validator(mode="after")
    def open_mode_allows_only_loopback_origins(self) -> Config:
        """Without auth, any allowed origin has full access to the workspace."""
        if not self.auth_disabled:
            return self
        if self.cors_allowed_origin_regex:
            raise ValueError("CORS_ALLOWED_ORIGIN_REGEX must be empty when AUTH_DISABLED=true")
        for origin in self.cors_allowed_origins:
            try:
                loopback = parse_origin(origin)[1] in LOOPBACK_HOSTS
            except ValueError:
                loopback = False
            if not loopback:
                raise ValueError("CORS_ALLOWED_ORIGINS must list only loopback origins when AUTH_DISABLED=true")
        return self

    # --- Rate limiting (deploy playbook 1c) -----------------------------------
    # slowapi limits, keyed per bearer token (falls back to client IP for
    # unauthenticated hits). In-process/in-memory counters — fine because only
    # one backend instance runs (the APScheduler single-instance constraint).
    # Each limit is a slowapi string ("<count>/<period>"); tune per deploy via
    # env without a code change. Set RATE_LIMIT_ENABLED=false to bypass entirely.
    rate_limit_enabled: bool = True
    # Lenient catch-all applied to every route.
    rate_limit_failed_auth: str = "30/5 minutes"
    rate_limit_default: str = "120/minute"
    # The money endpoints. Ingest runs a full pipeline tick (most expensive), so
    # it gets the tightest cap; the per-request LLM/embedding endpoints get a
    # per-minute cap.
    rate_limit_ingest: str = "6/hour"
    rate_limit_expensive: str = "20/minute"

    # --- Third-party API citizenship (deploy playbook Phase 2 / ToS) ----------
    # A contact address identifying us to the scholarly APIs we poll: it becomes
    # the User-Agent mailto (all sources), PubMed's `email` param (NCBI ToS), and
    # OpenAlex's `mailto` (which also grants their faster "polite pool"). Empty =
    # send a bare User-Agent with no contact — set it in production. NCBI/OpenAlex
    # ask for this so they can reach us before rate-limiting or blocking.
    contact_email: str = ""
    # How this server identifies itself to clients. public_server_url is the
    # origin clients connect to; without it, invites carry no connect link.
    server_name: str = "baskr Server"
    public_server_url: str = ""
    erase_training_data_on_delete: bool = True
    privacy_url: str = ""
    terms_url: str = ""
    operator_name: str = ""
    operator_contact: str = ""
    source_url: str = "https://github.com/will-hamlin/baskr-code"
    build_commit: str = ""
    # Version stamped into the outbound User-Agent and displayed to users.
    app_version: str = "0.2.0"

    @field_validator("privacy_url", "terms_url", "source_url")
    @classmethod
    def public_link(cls, value):
        if value:
            url = urlsplit(value)
            if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
                raise ValueError("Public links must be absolute HTTP(S) URLs without embedded credentials")
        return value

    @field_validator("public_server_url")
    @classmethod
    def public_server_origin(cls, value: str) -> str:
        if not value:
            return value
        try:
            return normalize_origin(value)
        except ValueError as exc:
            raise ValueError(f"PUBLIC_SERVER_URL {exc}") from None

    redis_url: str = "redis://localhost:6379"

    # Postgres (Supabase) — the durable system of record for user data (archive,
    # context, settings, flagged feed, dedup guard). Redis is demoted to a
    # rebuildable working layer (vectors, embedding cache, metrics). Empty means
    # the durable store is not configured; durable reads/writes will error until
    # DATABASE_URL is set.
    database_url: str = ""

    # TLS mode for the durable Postgres connection:
    #   "require"     — encrypt but do NOT verify the server certificate (default).
    #                   Supabase's connection pooler presents a self-signed cert,
    #                   so strict verification fails against it out of the box.
    #   "verify-full" — encrypt AND verify against the system CA bundle (or
    #                   database_ca_cert when set). Use for a directly-signed
    #                   endpoint, or after pinning Supabase's downloadable CA cert.
    #   "verify-ca"   — verify the CA chain but not the hostname.
    #   "disable"     — no TLS (local Postgres only).
    database_ssl: str = "require"
    # Optional path to a CA cert (PEM) used when database_ssl is a verify-* mode
    # (e.g. Supabase's downloadable prod-ca-*.crt). Empty = system trust store.
    database_ca_cert: str = ""

    poll_interval_seconds: int = 3600
    vector_threshold: float = 0.35
    # Seeds Settings.title_gate_threshold — the looser floor for the abstract
    # resolver's title gate. See models.Settings for the rationale.
    title_gate_threshold: float = 0.25
    # NoDecode: stop pydantic-settings from JSON-parsing the env value so the
    # validator below can accept a plain comma-separated string.
    sources_enabled: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_SOURCES)
    )
    pubmed_query: str = "review[pt]"
    # arXiv categories the ArxivSource polls (OR-joined into search_query).
    # Keep in sync with ArxivSource.DEFAULT_CATEGORIES, which is the fallback
    # when this resolves to an empty list.
    arxiv_categories: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["q-bio", "cs.LG"]
    )

    # Models (kept here so they are swappable without code edits).
    embedding_model: str = "text-embedding-3-small"
    embedding_dims: int = Field(default=1536, ge=1, le=8192)
    embedding_provider: Literal["openai", "ollama"] = "openai"
    embedding_revision: str = "v1"
    ollama_url: str = "http://127.0.0.1:11434"

    @field_validator("ollama_url")
    @classmethod
    def local_embedding_endpoint(cls, value: str) -> str:
        try:
            host = parse_origin(value)[1]
        except ValueError as exc:
            raise ValueError(f"OLLAMA_URL {exc}") from None
        # "ollama" is the service name on the Docker Compose internal network.
        if host not in LOOPBACK_HOSTS and host != "ollama":
            raise ValueError("OLLAMA_URL must be a loopback or Compose 'ollama' HTTP(S) origin")
        return normalize_origin(value)

    # Stage-2 paper classification (classify / classify_batch). Haiku on the
    # Batch API with the context corpus prompt-cached — ~10x cheaper than Sonnet
    # for this high-volume, non-latency-sensitive call.
    classification_provider: Literal["anthropic"] = "anthropic"
    classify_model: str = "claude-haiku-4-5"
    # Quality-sensitive auxiliary calls only: PDF context extraction and abstract
    # summarization. Deliberately kept on Sonnet — do NOT reuse for classify().
    classification_model: str = "claude-sonnet-4-6"

    # Embedding cache TTL (seconds): 7 days.
    embedding_cache_ttl: int = 7 * 24 * 3600

    # Ingestion concurrency: how many papers screen in parallel per tick.
    screen_concurrency: int = 10

    # Batch API (Stage-2 classification) polling. The batch is submitted once per
    # tick and polled to completion. batch_poll_timeout_seconds bounds how long a
    # tick waits: on timeout the still-unfinished papers are treated as transient
    # failures (unmarked from the dedup guard) and re-screened next tick — never
    # dropped. Anthropic batches usually finish well within an hour; the default
    # leaves room for that while keeping a single tick from hanging indefinitely.
    batch_poll_interval_seconds: float = 10.0
    batch_poll_timeout_seconds: float = 1800.0
    # Bound on the synchronous classify() fallback for papers whose batch result
    # failed to parse (the per-item JSON retry loop can't run inside a batch).
    # Beyond this many, unparseable papers are left for the next tick.
    batch_parse_fallback_limit: int = 25

    # Safeguard: cap new papers screened per tick so an unattended overnight run
    # can't blow up API spend or Redis memory in one tick. 0 disables the cap.
    # Papers above the cap are simply not marked seen, so they are re-fetched and
    # screened on a later tick — nothing is dropped.
    max_papers_per_tick: int = 200

    # --- Housekeeping (scalability-hardening step 2) ------------------------
    # Runs best-effort at the end of every ingestion tick; each knob's 0 disables
    # that pruning. Bounds the three unbounded-growth surfaces of continuous
    # operation: the dedup guard, the per-tenant flagged feeds, and the papers
    # HNSW index (~6 KB per entry in Redis — the real long-run memory cost).
    #
    # Dedup guard age-out: rows older than this many days are deleted. A paper
    # re-served by a source after the window would re-screen (and re-flag) — set
    # comfortably above any source's realistic re-serve horizon.
    seen_retention_days: int = 90
    # Per-tenant flagged-feed ring buffer: each tenant keeps its newest N rows;
    # older rows are deleted (reviewed or not — the feed is a working queue, not
    # an archive; anything worth keeping belongs in the archive, which is never
    # pruned). Vector entries for pruned rows are dropped from the papers index
    # unless the (paper, tenant) pair is archived — archived papers must stay
    # searchable via POST /api/search.
    max_flagged_per_tenant: int = 1000

    # Temporary processing only. Legacy PDF_STORAGE_PATH/PDF_DOWNLOAD_ENABLED
    # env vars are ignored; neither enables retention nor disables PDF intake.
    pdf_timeout_seconds: int = Field(default=30, ge=1)
    request_max_bytes: int = Field(default=1024 * 1024, ge=1)
    pdf_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1)
    pdf_max_pages: int = Field(default=200, ge=1)
    pdf_context_text_limit: int = Field(default=16000, ge=1, le=16000)

    # Optional NCBI key — raises PubMed rate limit 3→10 req/s.
    ncbi_api_key: str = ""

    # Abstract resolver: rescue abstract-less papers that pass the title gate by
    # fetching a real abstract (Europe PMC) or summarizing the PDF via the LLM.
    abstract_resolver_enabled: bool = True
    europepmc_timeout_seconds: int = 15
    # Chars of extracted PDF text sent to the LLM when summarizing an abstract.
    abstract_summary_text_limit: int = 16000

    # Retrospective backfill ("go back in time"): when a context item is added,
    # search scholarly APIs for prior work matching it and run the candidates
    # through the normal screener so relevant/contradicting older papers are
    # flagged immediately. Cost is bounded by the caps below — the screener's
    # cheap vector pre-filter prunes most candidates before any LLM call, and a
    # per-item candidate cap bounds the fan-out. 0 caps disable the limit.
    backfill_enabled: bool = True
    # Whether adding a context item automatically kicks off a backfill (in the
    # background). Off => backfill only runs when explicitly triggered via the API.
    backfill_on_add: bool = True

    # Auto-question surface (discovery-ranking step 2): when a tenant's context
    # changes, synthesize a few open-question items from their real context and
    # store them (auto_generated=True) so screening matches papers against the
    # problems they imply, not just their topics. Runs best-effort in the
    # background; off => the surface is never generated.
    auto_questions_enabled: bool = True
    # How many open questions to synthesize per refresh.
    auto_questions_count: int = 4
    # Candidates recalled per generated query (OpenAlex per-page, max 200).
    backfill_recall_per_query: int = 25
    # Hard cap on distinct candidates screened per context item (bounds LLM spend).
    backfill_max_candidates: int = 30
    # Max search queries derived from one context item.
    backfill_max_queries: int = 3
    # How many candidates screen in parallel (bounds concurrent OpenAI/Anthropic).
    backfill_concurrency: int = 5
    backfill_timeout_seconds: int = 30
    # Legacy per-source override for the OpenAlex "polite pool" address. Prefer
    # the unified `contact_email`; this is only the fallback. Default empty so we
    # never send a placeholder address (a fake mailto is itself poor citizenship).
    openalex_mailto: str = ""

    @property
    def is_production(self) -> bool:
        """True only when ENV is exactly 'production' (case-insensitive).

        Fail-safe toward dev: any other value keeps the full dev surface, so a
        typo never leaves a deploy exposed *because* it wasn't recognized — you
        just don't get the trim, which is visible. (A typo can leave dev tooling
        ON in prod, so treat the /dev 401 check in check_prod_lockdown.py as the
        real gate.)
        """
        return self.env.strip().lower() == "production"

    @property
    def polite_email(self) -> str:
        """Contact address for scholarly-API identification (may be empty)."""
        return (self.contact_email or self.openalex_mailto).strip()

    @property
    def user_agent(self) -> str:
        """Outbound User-Agent for every scholarly-API request (arXiv ToS et al.).

        ``baskr/<version> (mailto:<contact>)`` when a contact is configured, else
        a bare ``baskr/<version>`` — always self-identifying, never anonymous.
        """
        email = self.polite_email
        base = f"baskr/{self.app_version}"
        return f"{base} (mailto:{email})" if email else base

    @field_validator("sources_enabled", "arxiv_categories", "cors_allowed_origins", mode="before")
    @classmethod
    def _split_csv(cls, v: object) -> object:
        """Accept a comma-separated string (env form) or a list."""
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

    @field_validator("sources_enabled")
    @classmethod
    def _validate_sources(cls, v: list[str]) -> list[str]:
        invalid = [s for s in v if s not in ALL_SOURCES]
        if invalid:
            raise ValueError(
                f"Unknown source(s): {invalid}. Valid: {ALL_SOURCES}"
            )
        return v


@lru_cache
def get_config() -> Config:
    """Cached singleton accessor for process configuration."""
    return Config()
