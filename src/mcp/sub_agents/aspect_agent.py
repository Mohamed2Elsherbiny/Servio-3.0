"""Aspect sub-agent: extracts and evaluates cross-cutting constraints.

Natural-language queries frequently carry implicit non-functional requirements such as
"GDPR compliant", "must be idempotent" or "low latency". This sub-agent deterministically
parses those phrases into an :class:`AspectConstraints` model (the LLM planner may add
more), merges explicit API/tool constraints over parsed ones, and wraps the aspect
compatibility matrix so the orchestrator can ask one agent about cross-cutting concerns.
"""

from __future__ import annotations

import re

from servio.core.models import (
    AspectConstraints,
    AspectMismatch,
    AspectSpec,
    AuthenticationType,
    ConstraintEvaluation,
    DataFormat,
    LatencyTier,
)
from servio.retrieval.aspect_parser import (
    aspects_summary,
    evaluate_constraints,
    evaluate_transition,
)

_COMPLIANCE_PATTERNS: dict[str, re.Pattern[str]] = {
    "gdpr": re.compile(r"\bgdpr\b", re.IGNORECASE),
    "hipaa": re.compile(r"\bhipaa\b", re.IGNORECASE),
    "pci_dss": re.compile(r"\bpci[\s_-]?dss\b", re.IGNORECASE),
    "soc2": re.compile(r"\bsoc[\s_-]?2\b", re.IGNORECASE),
    "iso27001": re.compile(r"\biso[\s_-]?27001\b", re.IGNORECASE),
}

_IDEMPOTENCY_RE = re.compile(
    r"\b(idempotent|idempotency|retry[\s-]?safe|safe\s+to\s+retry|safe\s+retries)\b",
    re.IGNORECASE,
)

_PREFERRED_FORMAT_RE = re.compile(
    r"\b(?:prefer(?:red|ably)?|must\s+(?:use|speak|be)|only|using|use|in)\s+"
    r"(json|xml|protobuf)\b|\b(json|xml|protobuf)[\s-]?only\b",
    re.IGNORECASE,
)

_AUTH_NONE_RE = re.compile(r"\b(?:without|no)\s+(?:authentication|auth)\b", re.IGNORECASE)
_AUTH_API_KEY_RE = re.compile(
    r"\b(?:api[\s-]?key|apikey)\s+only\b|\bonly\s+(?:api[\s-]?key|apikey)\b", re.IGNORECASE
)
_AUTH_OAUTH_RE = re.compile(r"\boauth\s?2?\s+only\b|\bonly\s+oauth\s?2?\b", re.IGNORECASE)
_AUTH_JWT_RE = re.compile(r"\bjwt\s+only\b|\bonly\s+jwt\b", re.IGNORECASE)

_MIN_RATE_RE = re.compile(
    r"\b(?:at\s+least|min(?:imum)?|>=?)\s*(\d+)\s*(?:requests?|req(?:uests?)?)\s*"
    r"(?:per|/|a)\s*min(?:ute)?\b|"
    r"\b(\d+)\s*(?:requests?|req(?:uests?)?)\s*(?:per|/|a)\s*min(?:ute)?\s*"
    r"(?:minimum|min|or\s+more)\b",
    re.IGNORECASE,
)

_NO_HIGH_LATENCY_RE = re.compile(r"\b(?:no|not|without)\s+high[\s-]?latency\b", re.IGNORECASE)
_LATENCY_RE = re.compile(r"\b(low|medium)[\s-]?latency\b", re.IGNORECASE)
_AT_MOST_LATENCY_RE = re.compile(
    r"\b(?:at\s+most|max(?:imum)?|require[sd]?|must\s+be)\s+(low|medium)\s+latency\b", re.IGNORECASE
)


class AspectAgent:
    """Deterministic parser and evaluator for cross-cutting service aspects."""

    # ------------------------------------------------------------------
    # Constraint extraction / merging
    # ------------------------------------------------------------------
    def extract_constraints(self, query: str) -> AspectConstraints:
        """Parse explicit compliance, idempotency, format, auth, rate and latency clauses."""

        text = query or ""
        compliance = [
            standard for standard, pattern in _COMPLIANCE_PATTERNS.items() if pattern.search(text)
        ]

        preferred_data_format: DataFormat | None = None
        match = _PREFERRED_FORMAT_RE.search(text)
        if match:
            token = (match.group(1) or match.group(2) or "").lower()
            if token:
                preferred_data_format = DataFormat(token)

        allowed_authentication: list[AuthenticationType] | None = None
        if _AUTH_NONE_RE.search(text):
            allowed_authentication = [AuthenticationType.NONE]
        elif _AUTH_API_KEY_RE.search(text):
            allowed_authentication = [AuthenticationType.API_KEY]
        elif _AUTH_OAUTH_RE.search(text):
            allowed_authentication = [AuthenticationType.OAUTH2]
        elif _AUTH_JWT_RE.search(text):
            allowed_authentication = [AuthenticationType.JWT]

        min_rate_limit: int | None = None
        match = _MIN_RATE_RE.search(text)
        if match:
            raw_rate = match.group(1) or match.group(2)
            if raw_rate:
                parsed_rate = int(raw_rate)
                if parsed_rate > 0:
                    min_rate_limit = parsed_rate

        max_latency_tier: LatencyTier | None = None
        if _NO_HIGH_LATENCY_RE.search(text):
            max_latency_tier = LatencyTier.MEDIUM
        else:
            match = _AT_MOST_LATENCY_RE.search(text) or _LATENCY_RE.search(text)
            if match:
                max_latency_tier = LatencyTier(match.group(1).lower())

        return AspectConstraints(
            required_compliance=compliance,
            allowed_authentication=allowed_authentication,
            preferred_data_format=preferred_data_format,
            require_idempotency=bool(_IDEMPOTENCY_RE.search(text)),
            min_rate_limit=min_rate_limit,
            max_latency_tier=max_latency_tier,
        )

    def merge_constraints(
        self,
        parsed: AspectConstraints,
        explicit: AspectConstraints | None,
    ) -> AspectConstraints:
        """Merge *explicit* constraints over *parsed* ones (compliance is unioned)."""

        return parsed.merged_with(explicit)

    # ------------------------------------------------------------------
    # Evaluation wrappers
    # ------------------------------------------------------------------
    def evaluate_service(
        self, constraints: AspectConstraints, aspects: AspectSpec
    ) -> ConstraintEvaluation:
        """Evaluate global constraints against one service's aspects."""

        return evaluate_constraints(constraints, aspects)

    def evaluate_transition(self, source: AspectSpec, target: AspectSpec) -> list[AspectMismatch]:
        """Evaluate the deterministic aspect compatibility matrix for one edge."""

        return evaluate_transition(source, target)

    def summarize(self, aspects: AspectSpec) -> dict[str, object]:
        """Return a compact summary of one service's aspects."""

        return aspects_summary(aspects)

    def describe_constraints(self, constraints: AspectConstraints) -> list[str]:
        """Render active constraints as deterministic human-readable strings."""

        lines: list[str] = []
        if constraints.required_compliance:
            lines.append("required compliance: " + ", ".join(constraints.required_compliance))
        if constraints.allowed_authentication:
            lines.append(
                "allowed authentication: "
                + ", ".join(auth.value for auth in constraints.allowed_authentication)
            )
        if constraints.preferred_data_format:
            lines.append("preferred data format: " + constraints.preferred_data_format.value)
        if constraints.require_idempotency:
            lines.append("idempotency required (soft: guarded by woven adapters)")
        if constraints.min_rate_limit is not None:
            lines.append(f"minimum rate limit: {constraints.min_rate_limit} req/min")
        if constraints.max_latency_tier is not None:
            lines.append("maximum latency tier: " + constraints.max_latency_tier.value)
        return lines
