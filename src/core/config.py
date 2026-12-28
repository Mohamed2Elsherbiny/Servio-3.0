"""Pydantic Settings for Servio 3.0 (all environment variables use the ``SERVIO_`` prefix)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from servio.core.models import FusionWeights

DEFAULT_EXTERNAL_BINDING_FIELDS: frozenset[str] = frozenset(
    {
        # Files / transport hints
        "content_base64",
        "file_url",
        "mime_type",
        "language",
        "callback_url",
        "webhook_url",
        # Messaging / contacts
        "recipient",
        "channel",
        "subject",
        "email",
        "phone",
        "phone_number",
        "sender",
        # Document / finance domain inputs
        "document_id",
        "invoice_number",
        "tax_id",
        "tax_valid",
        "total_amount",
        "currency",
        "country_code",
        "text",
        "summary",
        "max_words",
        "retention_years",
    }
)


def _default_specs_dir() -> Path:
    """Locate the repository ``specs/`` directory from the CWD or the installed package location."""

    candidates = [
        Path.cwd() / "specs",
        Path(__file__).resolve().parents[2] / "specs",
        Path("/app/specs"),
    ]
    for candidate in candidates:
        if (candidate / "aspect_schema.xsd").is_file():
            return candidate
    return Path("specs")


def _default_nltk_data_dir() -> Path:
    """Return the default private NLTK data cache directory."""

    return Path.home() / ".local" / "share" / "servio" / "nltk_data"


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and an optional ``.env`` file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="SERVIO_",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ---------------------------------------------------------
    app_name: str = Field(default="Servio", description="Application / MCP server name.")
    app_version: str = Field(default="3.0.1", description="Servio version.")
    environment: str = Field(default="development", description="Deployment environment label.")
    log_level: str = Field(default="INFO", description="Python logging level.")
    specs_dir: Path = Field(
        default_factory=_default_specs_dir,
        description="Directory containing aspect_schema.xsd and sample_services/.",
    )
    nltk_data_dir: Path = Field(
        default_factory=_default_nltk_data_dir,
        description="Private directory holding the NLTK WordNet corpus.",
    )

    # --- Registries ----------------------------------------------------------
    registry_ids: list[str] = Field(
        default_factory=lambda: ["finance", "engagement"],
        description="Disjoint registry identifiers to load.",
    )
    registry_urls: dict[str, str] = Field(
        default_factory=dict,
        description="Optional registry_id -> HTTP base URL map; empty means load from disk.",
    )
    registry_timeout_seconds: float = Field(
        default=5.0, gt=0, description="Timeout for registry HTTP catalog requests."
    )

    # --- Vector store (Qdrant) -----------------------------------------------
    vector_store_mode: Literal["memory", "path", "server"] = Field(
        default="memory", description="Qdrant deployment mode."
    )
    qdrant_url: str | None = Field(
        default=None, description="Qdrant server URL (required when vector_store_mode='server')."
    )
    qdrant_path: Path = Field(
        default=Path(".qdrant_data"),
        description="On-disk Qdrant path (used when vector_store_mode='path').",
    )
    qdrant_collection_prefix: str = Field(
        default="servio_services", description="Prefix for per-registry collection names."
    )

    # --- Hybrid retrieval ------------------------------------------------------
    vector_weight: float = Field(
        default=0.55, ge=0.0, description="alpha: dense vector similarity weight."
    )
    wordnet_weight: float = Field(
        default=0.25, ge=0.0, description="beta: WordNet lexical similarity weight."
    )
    aspect_weight: float = Field(
        default=0.20, ge=0.0, description="gamma: aspect constraint score weight."
    )
    wordnet_similarity: Literal["wup", "path"] = Field(
        default="wup", description="WordNet similarity metric (Wu-Palmer or shortest-path)."
    )
    wordnet_similarity_floor: float = Field(
        default=0.45,
        ge=0.0,
        le=1.0,
        description="Minimum WordNet similarity for a non-zero lexical match (WUP below this is mostly noise).",
    )
    candidate_pool_size: int = Field(
        default=32, ge=1, le=256, description="Vector candidates pulled per registry before fusion."
    )
    default_top_k: int = Field(
        default=3, ge=1, le=20, description="Default number of candidates returned per sub-task."
    )

    # --- Providers -------------------------------------------------------------
    llm_provider: Literal["ollama", "openai_compatible", "deterministic"] = Field(
        default="ollama",
        description="Intent planner provider: local Ollama (default), deterministic, or opt-in OpenAI-compatible.",
    )
    embedding_provider: Literal[
        "ollama", "hashing", "sentence_transformers", "openai_compatible", "auto"
    ] = Field(default="ollama", description="Dense embedding provider.")
    allow_deterministic_fallback: bool = Field(
        default=True,
        description="Allow local Ollama failures to fall back to deterministic hashing embeddings / rule-based planning (reported, never silent).",
    )
    hashing_dimension: int = Field(
        default=384,
        ge=32,
        le=4096,
        description="Output dimension of the deterministic hashing embedder.",
    )
    sentence_transformer_model: str = Field(
        default="all-MiniLM-L6-v2",
        description="Local sentence-transformers model name (requires servio[local-models]).",
    )
    ollama_base_url: str = Field(
        default="http://localhost:11434", description="Ollama server base URL."
    )
    ollama_llm_model: str = Field(
        default="qwen2.5:3b", description="Ollama model used by the LLM planner."
    )
    ollama_embedding_model: str = Field(
        default="nomic-embed-text", description="Ollama model used for embeddings."
    )
    ollama_timeout_seconds: float = Field(
        default=30.0, gt=0, description="Timeout for Ollama generation/embedding requests."
    )
    openai_compatible_base_url: str | None = Field(
        default=None, description="Explicit OpenAI-compatible endpoint base URL (opt-in)."
    )
    openai_compatible_api_key: SecretStr | None = Field(
        default=None, description="Explicit OpenAI-compatible API key from env (never hardcoded)."
    )
    openai_compatible_llm_model: str | None = Field(
        default=None, description="Explicit model name for the OpenAI-compatible LLM provider."
    )
    openai_compatible_embedding_model: str | None = Field(
        default=None,
        description="Explicit model name for the OpenAI-compatible embedding provider.",
    )
    openai_compatible_embedding_dimension: int = Field(
        default=1536,
        ge=1,
        description="Expected vector dimension of the OpenAI-compatible embedding model.",
    )

    # --- Composition -----------------------------------------------------------
    max_composition_combinations: int = Field(
        default=512,
        ge=1,
        description="Maximum candidate combinations evaluated per compose request.",
    )
    external_binding_fields: set[str] = Field(
        default_factory=lambda: set(DEFAULT_EXTERNAL_BINDING_FIELDS),
        description="Input field names that may be satisfied by caller input when no upstream service produces them.",
    )

    # --- Execution -------------------------------------------------------------
    execution_timeout_seconds: float = Field(
        default=20.0, gt=0, description="HTTP timeout for real service calls."
    )
    http_max_attempts: int = Field(
        default=2, ge=1, le=5, description="Maximum attempts for retryable real HTTP failures."
    )
    retry_backoff_seconds: float = Field(
        default=0.25, ge=0.0, description="Base backoff between retries."
    )
    circuit_breaker_failure_threshold: int = Field(
        default=3,
        ge=1,
        description="Consecutive transient service failures before opening its circuit.",
    )
    circuit_breaker_reset_seconds: float = Field(
        default=30.0, gt=0, description="Cooldown before a circuit breaker permits a probe call."
    )
    execution_checkpoint_capacity: int = Field(
        default=64, ge=1, description="Maximum process-local execution checkpoints retained."
    )
    runtime_feedback_enabled: bool = Field(
        default=True,
        description="Collect process-local invocation feedback for routing and evaluation.",
    )
    adaptive_routing_enabled: bool = Field(
        default=False, description="Use observed runtime feedback to reorder safe fallback routes."
    )
    adaptive_routing_min_observations: int = Field(
        default=1, ge=1, description="Minimum observations per service before adaptive ranking."
    )
    adaptive_routing_failure_penalty_ms: float = Field(
        default=2000.0, ge=0.0, description="Latency-equivalent penalty for observed failures."
    )
    auth_api_key: SecretStr | None = Field(
        default=None, description="API key injected by woven auth bridges for real HTTP calls."
    )
    auth_oauth2_token: SecretStr | None = Field(
        default=None, description="OAuth2 bearer token injected by woven auth bridges."
    )
    auth_jwt_token: SecretStr | None = Field(
        default=None, description="JWT bearer token injected by woven auth bridges."
    )
    api_key_header: str = Field(
        default="X-API-Key", description="Header name used for API-key authentication."
    )

    # --- FastAPI server ---------------------------------------------------------
    api_host: str = Field(default="0.0.0.0", description="Bind host for the FastAPI HTTP server.")
    api_port: int = Field(
        default=8000, ge=1, le=65535, description="Bind port for the FastAPI HTTP server."
    )

    # --- API versioning --------------------------------------------------------
    api_version: str = Field(default="v1", description="API version prefix (e.g. v1).")
    api_allow_unversioned: bool = Field(
        default=True, description="Allow unversioned paths with a deprecation redirect."
    )

    # --- Rate limiting ---------------------------------------------------------
    rate_limit_enabled: bool = Field(
        default=True, description="Enable rate limiting on REST API endpoints."
    )
    rate_limit_requests: int = Field(
        default=100, ge=1, description="Maximum requests per window per client."
    )
    rate_limit_window_seconds: int = Field(
        default=60, ge=1, description="Sliding window duration in seconds."
    )

    # --- MCP server ------------------------------------------------------------
    mcp_transport: Literal["stdio", "streamable-http"] = Field(
        default="stdio", description="MCP transport for the orchestrator server."
    )
    mcp_host: str = Field(
        default="127.0.0.1", description="Bind host for streamable-http MCP transport."
    )
    mcp_port: int = Field(
        default=8300, ge=1, le=65535, description="Bind port for streamable-http MCP transport."
    )
    mcp_path: str = Field(
        default="/mcp", description="HTTP path for streamable-http MCP transport."
    )

    @field_validator(
        "openai_compatible_base_url",
        "openai_compatible_llm_model",
        "openai_compatible_embedding_model",
        mode="before",
    )
    @classmethod
    def _empty_string_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("qdrant_url", mode="before")
    @classmethod
    def _empty_qdrant_url_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "openai_compatible_api_key",
        "auth_api_key",
        "auth_oauth2_token",
        "auth_jwt_token",
        mode="before",
    )
    @classmethod
    def _empty_secret_to_none(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, SecretStr):
            return value if value.get_secret_value().strip() else None
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("external_binding_fields", mode="before")
    @classmethod
    def _parse_binding_fields(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return set()
            if text.startswith("["):
                import json

                parsed = json.loads(text)
                if not isinstance(parsed, list):
                    raise ValueError("external_binding_fields must be a JSON list of strings")
                return {str(item).strip() for item in parsed if str(item).strip()}
            return {item.strip() for item in text.split(",") if item.strip()}
        return value

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> Settings:
        total = self.vector_weight + self.wordnet_weight + self.aspect_weight
        if abs(total - 1.0) > 1e-6:
            raise ValueError(
                "vector_weight + wordnet_weight + aspect_weight must sum to 1.0 "
                f"(got {self.vector_weight} + {self.wordnet_weight} + {self.aspect_weight} = {total:.6f})"
            )
        if self.vector_store_mode == "server" and not self.qdrant_url:
            raise ValueError("qdrant_url is required when vector_store_mode='server'")
        if self.llm_provider == "openai_compatible":
            self._require_openai_configuration(include_llm=True)
        if self.embedding_provider == "openai_compatible":
            self._require_openai_configuration(include_llm=False)
        return self

    def _require_openai_configuration(self, *, include_llm: bool) -> None:
        """Fail loudly when the opt-in OpenAI-compatible provider is incompletely configured."""

        missing: list[str] = []
        if not self.openai_compatible_base_url:
            missing.append("SERVIO_OPENAI_COMPATIBLE_BASE_URL")
        if self.openai_compatible_api_key is None:
            missing.append("SERVIO_OPENAI_COMPATIBLE_API_KEY")
        if include_llm and not self.openai_compatible_llm_model:
            missing.append("SERVIO_OPENAI_COMPATIBLE_LLM_MODEL")
        if not include_llm and not self.openai_compatible_embedding_model:
            missing.append("SERVIO_OPENAI_COMPATIBLE_EMBEDDING_MODEL")
        if missing:
            raise ValueError(
                "openai_compatible provider selected but required configuration is missing: "
                + ", ".join(missing)
                + ". Servio never falls back to a paid API implicitly."
            )

    @property
    def aspect_schema_path(self) -> Path:
        """Absolute/relative path to the aspect XSD schema."""

        return self.specs_dir / "aspect_schema.xsd"

    @property
    def sample_services_dir(self) -> Path:
        """Directory holding the on-disk mock registry catalogs."""

        return self.specs_dir / "sample_services"

    @property
    def fusion_weights(self) -> FusionWeights:
        """Fusion weights as a validated model."""

        return FusionWeights(
            alpha=self.vector_weight, beta=self.wordnet_weight, gamma=self.aspect_weight
        )

    def public_summary(self) -> dict[str, Any]:
        """Return a secret-free summary for logs and health checks."""

        return {
            "environment": self.environment,
            "llm_provider": self.llm_provider,
            "embedding_provider": self.embedding_provider,
            "vector_store_mode": self.vector_store_mode,
            "registry_ids": list(self.registry_ids),
            "allow_deterministic_fallback": self.allow_deterministic_fallback,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide cached Settings instance."""

    return Settings()


def clear_settings_cache() -> None:
    """Clear the cached Settings instance (used by tests after changing env vars)."""

    get_settings.cache_clear()
