from pathlib import Path

from pydantic import ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# OpenSSF Best Practices Badge's crypto_keylength criterion: a user-settable
# secret must support at least 112 bits; 128 bits (16 ASCII bytes) is the
# conventional round minimum and comfortably clears that floor. Applies only
# to a secret that's actually set -- empty is this project's own established
# "feature disabled" convention (see webhook_hmac_secret/write_access_token's
# own docstrings below), not a weak secret to reject.
_MIN_SECRET_LENGTH = 16


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://magewiki:changeme@db:5432/magewiki"
    cors_origins: str = "http://localhost:3000"
    redis_url: str = "redis://redis:6379/0"
    llm_model: str = "anthropic/claude-haiku-5-5"
    # Module-level synthesis asks for a much larger, stricter structured JSON object
    # than per-file summaries — empirically LLM_MODEL's cheap default (haiku) omits
    # required ModuleDoc fields even after corrective retries, at real fleet scale
    # (~340/760 modules in one real store). Empty means "same as LLM_MODEL" (no
    # behavior change); set to a stronger model to use it for synthesis only, while
    # analyze_file's per-file summaries stay on the cheap default. Must use the same
    # provider as LLM_MODEL — it reuses LLM_MODEL's api_key/api_base unchanged.
    synthesis_model: str = ""
    llm_monthly_budget_usd: float = 20.0
    # Assumed for a model that neither LiteLLM nor app/analyzer/pricing.py has a
    # price for, so that the budget still stops it. 0 for a self-hosted one.
    llm_unpriced_model_usd_per_mtok: float = 3.0
    anthropic_api_key: str = ""
    embedding_model: str = "openai/text-embedding-3-small"
    # The chunks.embedding pgvector column gets this dimension on every
    # `alembic upgrade head` (app/embedding_column.py) — must match
    # whatever EMBEDDING_MODEL actually outputs. 1536 = OpenAI text-embedding-3-small/
    # -ada-002; 1024 = bge-m3 (Ollama).
    embedding_dimensions: int = 1536
    openai_api_key: str = ""
    webhook_hmac_secret: str = ""
    # Phase 24: a single shared secret gating the endpoints that cost money or
    # mutate shared global state (POST /chat, PATCH /settings/llm, POST /scan[/stream])
    # once this deployment is exposed publicly — lets an operator safely enable a real
    # LLM key on the public demo without anonymous visitors spending the budget or
    # rewriting the one shared RuntimeLlmConfig row. Empty disables the gate entirely,
    # same convention as webhook_hmac_secret above (today's open behavior unchanged for
    # local/self-hosted docker-compose use).
    write_access_token: str = ""
    # Raises app/scanner/magento_github.py's calls from GitHub's unauthenticated
    # 60 req/hour to 5000/hour -- a real ceiling for a store with ~300 core Magento
    # modules checking upgrade compatibility on a cold cache. A plain operator
    # setting, not BYOK-via-UI like the LLM key: unlike a public-demo visitor
    # configuring their own model/key at runtime, this is a single self-hosted
    # operator's one-time "raise my own rate limit" choice, same shape as
    # webhook_hmac_secret/write_access_token above. Empty disables it (stays
    # unauthenticated), same convention as those two.
    github_token: str = ""
    ollama_base_url: str = ""
    php_analyzer_url: str = "http://php-analyzer:8080"
    # General-purpose scan roots (see CLAUDE.md "Scan, cron, and cost control" decision
    # note) — distinct from MAGEWIKI_ORDO_FIXTURE_PATH/MAGEWIKI_MAGENTO_FIXTURE_PATH,
    # which name one specific repo each for tests/eval. Numbered, not a comma list,
    # because docker-compose.yml can't loop over a variable-length volumes section.
    magewiki_scan_root_1: str = ""
    magewiki_scan_root_2: str = ""
    magewiki_scan_root_3: str = ""
    # What counts as a "risky" (strong-copyleft) license for
    # app/scanner/license_check.py's license_risk finding is a legal/business
    # judgment call that varies by operator -- GPL/AGPL/SSPL is just the
    # project's own default (see that module's own comment for why). Empty
    # disables the check entirely rather than falling back to the default --
    # an operator who's already reviewed their fleet's licenses and decided
    # none of this matters to them should be able to turn it off outright.
    license_risk_prefixes: str = "GPL-,AGPL-,SSPL-"
    # Reranking is a real per-query LLM cost (see docs/architecture.md's "What
    # this doesn't do (yet)" note on why it was originally deferred) -- off by
    # default so enabling it is a deliberate operator choice against
    # LLM_MONTHLY_BUDGET_USD, not a silent cost increase on every chat search.
    rerank_enabled: bool = False
    # Phase 17: closes the other half of that same "What this doesn't do
    # (yet)" note -- query rewriting is a second, independent per-query LLM
    # cost decision from reranking, so it gets its own flag rather than
    # riding on rerank_enabled. Same reasoning, same default: off until an
    # operator deliberately opts in.
    query_rewrite_enabled: bool = False
    # A real per-finding LLM cost, same reasoning as rerank_enabled/
    # query_rewrite_enabled above: off by default so an operator opts in
    # deliberately against LLM_MONTHLY_BUDGET_USD, rather than every click
    # of a module page's "Explain this" button silently costing money. Its
    # own flag, not riding on either of the two above -- a third,
    # independent per-click cost decision.
    remediation_enabled: bool = False
    # Phase 18: a plain webhook POST (not a Slack SDK, not SMTP) fired once
    # per scan_repository run when an alert-worthy check_type's count goes
    # up for any module -- the operator points this at whatever they
    # already use (a Slack Incoming Webhook URL works directly, since the
    # payload carries a top-level "text" field). Empty disables the whole
    # feature, same convention as webhook_hmac_secret above.
    alert_webhook_url: str = ""
    # Secrets and real CVEs are the "compromising" signal this is for --
    # not routine PHPStan/PHPMD churn, which would make this noisy enough
    # to ignore. An operator can widen or narrow this list freely.
    alert_check_types: str = "hardcoded_secret,security_advisory"
    # Phase 31: a weekly (not threshold-crossing) fleet-wide status POST,
    # reusing the same plain-webhook convention as alert_webhook_url. Unlike
    # the alert, this fires every week on schedule regardless of whether
    # anything changed -- it's a heartbeat, not an alarm. Empty disables it.
    digest_webhook_url: str = ""

    @field_validator("webhook_hmac_secret", "write_access_token", "github_token")
    @classmethod
    def _secret_meets_minimum_length(cls, value: str, info: ValidationInfo) -> str:
        if value and len(value) < _MIN_SECRET_LENGTH:
            raise ValueError(
                f"{info.field_name} must be empty (disabled) or at least "
                f"{_MIN_SECRET_LENGTH} characters, got {len(value)}"
            )
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def license_risk_prefix_tuple(self) -> tuple[str, ...]:
        return tuple(p.strip().upper() for p in self.license_risk_prefixes.split(",") if p.strip())

    @property
    def alert_check_type_tuple(self) -> tuple[str, ...]:
        return tuple(c.strip() for c in self.alert_check_types.split(",") if c.strip())

    @property
    def scan_roots(self) -> list[str]:
        return [
            root
            for root in (self.magewiki_scan_root_1, self.magewiki_scan_root_2, self.magewiki_scan_root_3)
            if root.strip()
        ]

    def is_within_scan_roots(self, path: str) -> bool:
        """The actual access-control check for POST /scan[/stream] and
        POST /webhooks/scan — scan_roots elsewhere is just UI/error-message text.
        Fails closed: if no scan roots are configured, nothing is scannable, rather
        than falling back to "anything the container can see is fair game."
        """
        try:
            # CodeQL's py/path-injection (alert #689) flags this resolve() as a
            # path-injection sink. It isn't one: this *is* the containment check
            # itself, not a file read/write -- resolve() only normalizes `path`
            # so it can be compared against scan_roots below. Every real caller
            # (modules.py's _validate_scan_path, orchestrator.py's root filter)
            # only touches the filesystem after this function returns True.
            # False positive, dismissed on GitHub code scanning.
            resolved = Path(path).resolve()  # lgtm[py/path-injection]
        except (OSError, TypeError):
            # TypeError: POST /webhooks/scan's `path` comes from untrusted JSON,
            # not a Pydantic-validated field like POST /scan's own request.path --
            # a non-string JSON value (e.g. a bare number or a list) reaches here
            # as-is, and Path() raises TypeError for it, not OSError. Found by a
            # whole-project code review. Fails closed the same as a malformed
            # path string, instead of propagating as an unhandled 500.
            return False
        for root in self.scan_roots:
            resolved_root = Path(root).resolve()
            if resolved == resolved_root or resolved.is_relative_to(resolved_root):
                return True
        return False


settings = Settings()
