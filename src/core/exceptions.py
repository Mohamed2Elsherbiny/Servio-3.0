"""Typed exception hierarchy for Servio.

Every layer raises a specific ``ServioError`` subclass with a stable machine-readable
``code`` and an HTTP status hint so the API layer can fail loudly and consistently.
"""

from __future__ import annotations

from typing import Any


class ServioError(Exception):
    """Base class for all typed Servio failures."""

    code: str = "servio_error"
    http_status: int = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        """Serialize the error for API responses and MCP tool errors."""

        return {"error": self.code, "message": self.message, "details": self.details}


# ---------------------------------------------------------------------------
# Specification / parsing errors
# ---------------------------------------------------------------------------
class SpecError(ServioError):
    """Raised when an external specification (XML, OpenAPI, JSON Schema) is invalid."""

    code = "spec_error"
    http_status = 422


class AspectParseError(SpecError):
    """Raised when an aspect XML document is malformed and cannot be parsed."""

    code = "aspect_parse_error"


class AspectValidationError(SpecError):
    """Raised when an aspect XML document fails XSD validation."""

    code = "aspect_validation_error"


class AspectSpecMismatchError(SpecError):
    """Raised when an aspect spec's serviceId does not match the service it is paired with."""

    code = "aspect_spec_mismatch"


class OpenAPIParseError(SpecError):
    """Raised when an OpenAPI document is structurally invalid or uses unsupported constructs."""

    code = "openapi_parse_error"


class RegistryLoadError(SpecError):
    """Raised when a registry catalog cannot be loaded from disk or over HTTP."""

    code = "registry_load_error"


class SchemaValidationError(SpecError):
    """Raised when a JSON Schema fragment is not a valid JSON Schema."""

    code = "schema_validation_error"


class SchemaUnsupportedError(SpecError):
    """Raised when a JSON Schema uses a construct Servio cannot flatten deterministically."""

    code = "schema_unsupported"


# ---------------------------------------------------------------------------
# Provider errors
# ---------------------------------------------------------------------------
class ProviderError(ServioError):
    """Base class for LLM / embedding provider failures."""

    code = "provider_error"
    http_status = 503


class ProviderConfigurationError(ProviderError):
    """Raised when a provider is selected without its required configuration."""

    code = "provider_configuration_error"
    http_status = 500


class ProviderUnavailableError(ProviderError):
    """Raised when a configured provider cannot be reached or lacks its model."""

    code = "provider_unavailable"


class EmbeddingError(ProviderError):
    """Raised when an embedding request fails or returns malformed vectors."""

    code = "embedding_error"


class LLMProviderError(ProviderError):
    """Raised when an LLM request fails at the transport or protocol level."""

    code = "llm_provider_error"


class LLMResponseError(LLMProviderError):
    """Raised when an LLM response cannot be parsed into the expected JSON object."""

    code = "llm_response_error"


class WordNetUnavailableError(ProviderError):
    """Raised when the NLTK WordNet corpus is missing and cannot be provisioned."""

    code = "wordnet_unavailable"


class IndexingError(ServioError):
    """Raised when the vector index cannot be created or updated."""

    code = "indexing_error"


# ---------------------------------------------------------------------------
# Composition errors
# ---------------------------------------------------------------------------
class CompositionError(ServioError):
    """Base class for composition failures."""

    code = "composition_error"
    http_status = 422


class UnresolvedSchemaError(CompositionError):
    """Raised when a target service's required input cannot be bound to any source."""

    code = "unresolved_schema"


class AspectConflictError(CompositionError):
    """Raised when two chained services have an unresolvable cross-cutting conflict."""

    code = "aspect_conflict"


class CycleDetectedError(CompositionError):
    """Raised when adding an edge would make the composition graph cyclic."""

    code = "cycle_detected"


class NoFeasiblePlanError(CompositionError):
    """Raised when no candidate combination yields a valid composition plan."""

    code = "no_feasible_plan"


class CompositionSearchError(CompositionError):
    """Raised when the candidate search space exceeds the configured deterministic bound."""

    code = "composition_search_exhausted"


# ---------------------------------------------------------------------------
# Execution errors
# ---------------------------------------------------------------------------
class ExecutionError(ServioError):
    """Base class for execution failures."""

    code = "execution_error"
    http_status = 422


class PlanValidationError(ExecutionError):
    """Raised when a CompositionPlan is structurally inconsistent (e.g. cyclic or incomplete)."""

    code = "plan_validation_error"


class ExecutionInputError(ExecutionError):
    """Raised when a required external input is missing in non-dry-run execution."""

    code = "execution_input_error"


class CircuitBreakerOpenError(ExecutionError):
    """Raised when a service circuit is open after repeated transient failures."""

    code = "circuit_breaker_open"


class ExecutionCheckpointNotFoundError(ExecutionError):
    """Raised when resume is requested without a matching process-local checkpoint."""

    code = "execution_checkpoint_not_found"


class MissingCredentialError(ExecutionError):
    """Raised when a real HTTP call needs a credential that is not configured."""

    code = "missing_credential"


class UnsupportedTransformError(ExecutionError):
    """Raised when an edge mapping or woven adapter requests an unsupported transformation."""

    code = "unsupported_transform"


class HumanApprovalRequiredError(ExecutionError):
    """Raised when execution reaches an approval-required policy gate."""

    code = "human_approval_required"


class PolicyProhibitedError(ExecutionError):
    """Raised when an action is prohibited by a hard execution policy."""

    code = "policy_prohibited"


class NotFoundError(ServioError):
    """Raised when a requested resource does not exist."""

    code = "not_found"
    http_status = 404


class InvalidRequestError(ServioError):
    """Raised when a request/tool payload fails typed validation."""

    code = "invalid_request"
    http_status = 422
