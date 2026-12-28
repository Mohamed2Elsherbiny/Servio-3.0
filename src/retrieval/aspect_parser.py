"""XML aspect spec parsing (XSD-validated) and deterministic compatibility rules.

The aspect layer captures cross-cutting concerns (authentication, data format,
idempotency, rate limits, latency tier, compliance) that are orthogonal to any single
service's OpenAPI contract. This module provides:

* :func:`parse_aspect_xml` / :func:`load_aspect_spec` - strict parsing against
  ``specs/aspect_schema.xsd`` with typed errors for malformed XML, XSD violations and
  service-id mismatches.
* :func:`evaluate_transition` - the compatibility matrix for a chained pair of services
  (Service A -> Service B). It returns resolvable adapter requirements, warnings and
  hard conflicts.
* :func:`evaluate_constraints` - scores a service against global user constraints.
"""

from __future__ import annotations

import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from lxml import etree
from pydantic import ValidationError
from servio.core.exceptions import (
    AspectParseError,
    AspectSpecMismatchError,
    AspectValidationError,
)
from servio.core.models import (
    AspectConstraints,
    AspectMismatch,
    AspectSpec,
    AuthenticationType,
    ConstraintEvaluation,
    DataFormat,
    LatencyTier,
    MismatchCode,
    MismatchSeverity,
    WovenAspectKind,
)

ASPECT_NAMESPACE = "https://servio.dev/schemas/aspects/v2"
SUPPORTED_SCHEMA_VERSION = "2.0"

_TRUE_VALUES = frozenset({"true", "1"})
_FALSE_VALUES = frozenset({"false", "0"})
_SCHEMA_COMPILE_LOCK = threading.RLock()


def _safe_parser() -> etree.XMLParser:
    """Return a parser hardened against XXE / entity expansion / network access."""

    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        recover=False,
        remove_comments=True,
        collect_ids=False,
    )


@lru_cache(maxsize=8)
def _compile_schema(xsd_path: str) -> etree.XMLSchema:
    with _SCHEMA_COMPILE_LOCK:
        path = Path(xsd_path)
        if not path.is_file():
            raise AspectValidationError(
                f"Aspect XSD schema not found: {path}",
                details={"xsd_path": str(path)},
            )
        try:
            schema_doc = etree.parse(str(path), parser=_safe_parser())
            return etree.XMLSchema(schema_doc)
        except (OSError, etree.XMLSyntaxError) as exc:
            raise AspectValidationError(
                f"Aspect XSD schema at {path} could not be parsed: {exc}",
                details={"xsd_path": str(path)},
            ) from exc
        except etree.XMLSchemaParseError as exc:
            raise AspectValidationError(
                f"Aspect XSD schema at {path} is not a valid XML Schema: {exc}",
                details={"xsd_path": str(path)},
            ) from exc


def clear_schema_cache() -> None:
    """Clear the compiled XSD cache (useful when tests edit schema files)."""

    with _SCHEMA_COMPILE_LOCK:
        _compile_schema.cache_clear()


def load_aspect_schema(xsd_path: str | Path) -> etree.XMLSchema:
    """Compile and return the aspect XSD schema at *xsd_path*."""

    return _compile_schema(str(Path(xsd_path).resolve()))


def _tag(local_name: str) -> str:
    return f"{{{ASPECT_NAMESPACE}}}{local_name}"


def _require_child(root: etree._Element, local_name: str) -> etree._Element:
    child = root.find(_tag(local_name))
    if child is None:
        raise AspectValidationError(f"Aspect XML is missing required element <{local_name}>")
    return child


def _require_attr(element: etree._Element, name: str, *, context: str) -> str:
    value = element.get(name)
    if value is None or not value.strip():
        raise AspectValidationError(
            f"Aspect XML element <{context}> is missing required attribute '{name}'"
        )
    return value.strip()


def _parse_bool(raw: str, *, context: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise AspectValidationError(
        f"Aspect XML attribute {context} must be an xs:boolean (got {raw!r})"
    )


def _parse_positive_int(raw: str, *, context: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise AspectValidationError(
            f"Aspect XML attribute {context} must be an integer (got {raw!r})"
        ) from exc
    if value <= 0:
        raise AspectValidationError(
            f"Aspect XML attribute {context} must be positive (got {value})"
        )
    return value


def _parse_non_negative_int(raw: str, *, context: str) -> int:
    try:
        value = int(raw)
    except ValueError as exc:
        raise AspectValidationError(
            f"Aspect XML attribute {context} must be an integer (got {raw!r})"
        ) from exc
    if value < 0:
        raise AspectValidationError(
            f"Aspect XML attribute {context} must be non-negative (got {value})"
        )
    return value


def parse_aspect_xml(
    xml: str | bytes,
    *,
    xsd_path: str | Path,
    expected_service_id: str | None = None,
) -> AspectSpec:
    """Parse and XSD-validate an aspect XML document into an :class:`AspectSpec`.

    Raises:
        AspectParseError: the document is not well-formed XML.
        AspectValidationError: the document violates the aspect XSD schema.
        AspectSpecMismatchError: the XML ``serviceId`` differs from *expected_service_id*.
    """

    raw = xml.encode("utf-8") if isinstance(xml, str) else bytes(xml)
    if not raw.strip():
        raise AspectParseError("Aspect XML document is empty")
    try:
        root = etree.fromstring(raw, parser=_safe_parser())
    except etree.XMLSyntaxError as exc:
        raise AspectParseError(
            f"Aspect XML is not well-formed: {exc}",
            details={"line": getattr(exc, "lineno", None), "column": getattr(exc, "offset", None)},
        ) from exc

    schema = load_aspect_schema(xsd_path)
    if not schema.validate(root):
        errors = [
            f"line {entry.line}: {entry.message}" if entry.line else entry.message
            for entry in schema.error_log
        ]
        raise AspectValidationError(
            "Aspect XML failed XSD validation against "
            f"{Path(xsd_path).name}: " + "; ".join(errors[:8]),
            details={"errors": errors, "xsd_path": str(xsd_path)},
        )

    root_ns = etree.QName(root).namespace
    root_name = etree.QName(root).localname
    if root_name != "aspects" or root_ns != ASPECT_NAMESPACE:
        raise AspectValidationError(
            f"Aspect XML root must be <aspects> in namespace '{ASPECT_NAMESPACE}' "
            f"(got {{{root_ns}}}{root_name})"
        )

    service_id = _require_attr(root, "serviceId", context="aspects")
    schema_version = _require_attr(root, "schemaVersion", context="aspects")
    if schema_version != SUPPORTED_SCHEMA_VERSION:
        raise AspectValidationError(
            f"Unsupported aspect schemaVersion '{schema_version}' (expected '{SUPPORTED_SCHEMA_VERSION}')"
        )
    if expected_service_id is not None and service_id != expected_service_id:
        raise AspectSpecMismatchError(
            f"Aspect spec serviceId '{service_id}' does not match expected service '{expected_service_id}'",
            details={"expected_service_id": expected_service_id, "actual_service_id": service_id},
        )

    auth_el = _require_child(root, "authentication")
    format_el = _require_child(root, "dataFormat")
    idem_el = _require_child(root, "idempotency")
    rate_el = _require_child(root, "rateLimit")
    latency_el = _require_child(root, "latencyTier")
    compliance_el = root.find(_tag("compliance"))

    try:
        authentication = AuthenticationType(
            _require_attr(auth_el, "type", context="authentication")
        )
    except ValueError as exc:
        raise AspectValidationError(
            f"Unsupported authentication type in aspect XML: {exc}"
        ) from exc
    try:
        data_format = DataFormat(_require_attr(format_el, "primary", context="dataFormat"))
    except ValueError as exc:
        raise AspectValidationError(f"Unsupported data format in aspect XML: {exc}") from exc
    try:
        latency_tier = LatencyTier(_require_attr(latency_el, "tier", context="latencyTier"))
    except ValueError as exc:
        raise AspectValidationError(f"Unsupported latency tier in aspect XML: {exc}") from exc

    idempotency = _parse_bool(
        _require_attr(idem_el, "enabled", context="idempotency/@enabled"),
        context="idempotency/@enabled",
    )
    key_header = (idem_el.get("keyHeader") or "Idempotency-Key").strip()
    if not key_header:
        raise AspectValidationError("Aspect XML attribute idempotency/@keyHeader must not be blank")
    rate_limit = _parse_positive_int(
        _require_attr(rate_el, "requestsPerMinute", context="rateLimit/@requestsPerMinute"),
        context="rateLimit/@requestsPerMinute",
    )
    burst_raw = rate_el.get("burst")
    burst = (
        _parse_positive_int(burst_raw, context="rateLimit/@burst")
        if burst_raw is not None
        else None
    )
    p95_raw = latency_el.get("p95Ms")
    p95_ms = (
        _parse_non_negative_int(p95_raw, context="latencyTier/@p95Ms")
        if p95_raw is not None
        else None
    )

    compliance: list[str] = []
    if compliance_el is not None:
        for standard_el in compliance_el.findall(_tag("standard")):
            compliance.append(
                _require_attr(standard_el, "name", context="compliance/standard").lower()
            )

    try:
        return AspectSpec(
            service_id=service_id,
            schema_version=schema_version,
            authentication=authentication,
            data_format=data_format,
            idempotency=idempotency,
            rate_limit=rate_limit,
            rate_limit_burst=burst,
            latency_tier=latency_tier,
            p95_latency_ms=p95_ms,
            compliance=compliance,
            idempotency_key_header=key_header,
        )
    except ValidationError as exc:  # pragma: no cover - XSD should catch this first
        raise AspectValidationError(f"Aspect XML produced an invalid AspectSpec: {exc}") from exc


def load_aspect_spec(
    xml_path: str | Path,
    *,
    xsd_path: str | Path,
    expected_service_id: str | None = None,
) -> AspectSpec:
    """Read, parse and validate an aspect XML file from disk."""

    path = Path(xml_path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AspectParseError(
            f"Unable to read aspect spec at {path}: {exc}",
            details={"path": str(path)},
        ) from exc
    return parse_aspect_xml(raw, xsd_path=xsd_path, expected_service_id=expected_service_id)


# ---------------------------------------------------------------------------
# Compatibility matrix (Service A -> Service B)
# ---------------------------------------------------------------------------
def _auth_bridge_strategy(
    source: AuthenticationType, target: AuthenticationType
) -> tuple[str, str]:
    """Return ``(strategy, description)`` for an authentication transition."""

    if target == AuthenticationType.NONE:
        return (
            "strip_credentials",
            f"Upstream uses {source.value} but downstream requires no authentication; "
            "weave an auth bridge that withholds upstream credentials.",
        )
    if target == AuthenticationType.API_KEY:
        return (
            "inject_api_key",
            f"Credential-bridging requirement: upstream authenticates with {source.value} while downstream "
            "requires an api_key; weave an auth bridge that injects the downstream API key.",
        )
    if target == AuthenticationType.JWT:
        if source == AuthenticationType.OAUTH2:
            return (
                "token_exchange_oauth2_to_jwt",
                "Credential-bridging requirement: upstream uses oauth2 while downstream requires jwt; "
                "weave an auth bridge that exchanges the OAuth2 token for a JWT assertion.",
            )
        return (
            "inject_jwt",
            f"Credential-bridging requirement: upstream authenticates with {source.value} while downstream "
            "requires jwt; weave an auth bridge that injects a signed JWT.",
        )
    # target == OAUTH2 and source != OAUTH2
    return (
        "client_credentials_bridge",
        f"Credential-bridging requirement: upstream authenticates with {source.value} while downstream "
        "requires oauth2; weave an auth bridge that obtains an OAuth2 client-credentials token.",
    )


def evaluate_transition(source: AspectSpec, target: AspectSpec) -> list[AspectMismatch]:
    """Evaluate aspect compatibility for the chained transition ``source -> target``.

    The rules are fully deterministic and always return mismatches in the same order:
    data format, authentication, idempotency, rate limit, latency tier, compliance.
    A ``hard_conflict`` mismatch makes the edge infeasible; ``adapter_required``
    mismatches are resolved by :mod:`servio.composition.aspect_weaver`.
    """

    mismatches: list[AspectMismatch] = []

    # 1. Wire format ---------------------------------------------------------
    if source.data_format != target.data_format:
        mismatches.append(
            AspectMismatch(
                code=MismatchCode.DATA_FORMAT,
                aspect="data_format",
                source_value=source.data_format.value,
                target_value=target.data_format.value,
                severity=MismatchSeverity.ADAPTER_REQUIRED,
                resolvable=True,
                adapter_kind=WovenAspectKind.FORMAT_TRANSFORM,
                resolution=f"convert_{source.data_format.value}_to_{target.data_format.value}",
                description=(
                    f"Upstream '{source.service_id}' emits {source.data_format.value.upper()} while downstream "
                    f"'{target.service_id}' expects {target.data_format.value.upper()}; weave a format transformer."
                ),
            )
        )

    # 2. Authentication ------------------------------------------------------
    if source.authentication != target.authentication:
        strategy, description = _auth_bridge_strategy(source.authentication, target.authentication)
        mismatches.append(
            AspectMismatch(
                code=MismatchCode.AUTHENTICATION,
                aspect="authentication",
                source_value=source.authentication.value,
                target_value=target.authentication.value,
                severity=MismatchSeverity.ADAPTER_REQUIRED,
                resolvable=True,
                adapter_kind=WovenAspectKind.AUTH_BRIDGE,
                resolution=strategy,
                description=description,
            )
        )

    # 3. Idempotency ---------------------------------------------------------
    if not source.idempotency and target.idempotency:
        mismatches.append(
            AspectMismatch(
                code=MismatchCode.IDEMPOTENCY_GAP,
                aspect="idempotency",
                source_value="false",
                target_value="true",
                severity=MismatchSeverity.ADAPTER_REQUIRED,
                resolvable=True,
                adapter_kind=WovenAspectKind.IDEMPOTENCY_GUARD,
                resolution="derive_idempotency_key",
                description=(
                    f"Upstream '{source.service_id}' is not idempotent while downstream '{target.service_id}' "
                    "supports idempotent retries; weave an idempotency guard that derives a stable key "
                    f"and sends it in the '{target.idempotency_key_header}' header."
                ),
            )
        )
    elif source.idempotency and not target.idempotency:
        mismatches.append(
            AspectMismatch(
                code=MismatchCode.IDEMPOTENCY_RISK,
                aspect="idempotency",
                source_value="true",
                target_value="false",
                severity=MismatchSeverity.WARNING,
                resolvable=True,
                adapter_kind=None,
                resolution="disable_automatic_retry",
                description=(
                    f"Downstream '{target.service_id}' is not idempotent; retries on this edge must be disabled "
                    "to avoid duplicate side effects."
                ),
            )
        )

    # 4. Rate limit ----------------------------------------------------------
    if target.rate_limit < source.rate_limit:
        mismatches.append(
            AspectMismatch(
                code=MismatchCode.RATE_LIMIT_DROP,
                aspect="rate_limit",
                source_value=str(source.rate_limit),
                target_value=str(target.rate_limit),
                severity=MismatchSeverity.ADAPTER_REQUIRED,
                resolvable=True,
                adapter_kind=WovenAspectKind.RATE_LIMIT_GUARD,
                resolution="throttle_with_backoff",
                description=(
                    f"Downstream '{target.service_id}' allows {target.rate_limit} req/min, less than upstream "
                    f"'{source.service_id}' ({source.rate_limit} req/min); weave a rate-limit guard with backoff."
                ),
            )
        )

    # 5. Latency tier --------------------------------------------------------
    if target.latency_tier.rank > source.latency_tier.rank:
        mismatches.append(
            AspectMismatch(
                code=MismatchCode.LATENCY_TIER_DEGRADED,
                aspect="latency_tier",
                source_value=source.latency_tier.value,
                target_value=target.latency_tier.value,
                severity=MismatchSeverity.ADAPTER_REQUIRED,
                resolvable=True,
                adapter_kind=WovenAspectKind.TIMEOUT_BUDGET,
                resolution="extend_timeout_budget",
                description=(
                    f"Downstream '{target.service_id}' latency tier '{target.latency_tier.value}' is slower than "
                    f"upstream '{source.service_id}' tier '{source.latency_tier.value}'; weave a timeout-budget "
                    "adapter so the slower hop does not get cut off."
                ),
            )
        )

    # 6. Compliance ----------------------------------------------------------
    missing = sorted(set(source.compliance) - set(target.compliance))
    if missing:
        mismatches.append(
            AspectMismatch(
                code=MismatchCode.COMPLIANCE,
                aspect="compliance",
                source_value=",".join(source.compliance),
                target_value=",".join(target.compliance),
                severity=MismatchSeverity.HARD_CONFLICT,
                resolvable=False,
                adapter_kind=None,
                resolution=None,
                description=(
                    f"Downstream '{target.service_id}' lacks compliance standards {missing} required by upstream "
                    f"'{source.service_id}'; this transition cannot be resolved by an adapter."
                ),
            )
        )

    return mismatches


def hard_conflicts(mismatches: list[AspectMismatch]) -> list[AspectMismatch]:
    """Return only the unresolvable (hard conflict) mismatches."""

    return [
        mismatch for mismatch in mismatches if mismatch.severity == MismatchSeverity.HARD_CONFLICT
    ]


def adapter_requirements(mismatches: list[AspectMismatch]) -> list[AspectMismatch]:
    """Return only mismatches that require a woven adapter."""

    return [
        mismatch
        for mismatch in mismatches
        if mismatch.severity == MismatchSeverity.ADAPTER_REQUIRED
    ]


# ---------------------------------------------------------------------------
# Global constraint evaluation
# ---------------------------------------------------------------------------
def evaluate_constraints(
    constraints: AspectConstraints, aspects: AspectSpec
) -> ConstraintEvaluation:
    """Score *aspects* against the user's global cross-cutting *constraints*.

    Every active constraint carries equal weight. Hard constraints (compliance,
    allowed authentication, minimum rate limit, maximum latency tier) make a service
    ineligible when violated and force the aspect score to 0.0. Soft constraints
    (preferred data format, idempotency) reduce the score but can be woven later.
    """

    active = 0
    satisfied: list[str] = []
    unmet: list[str] = []
    hard_failures: list[str] = []

    if constraints.required_compliance:
        active += 1
        missing = sorted(set(constraints.required_compliance) - set(aspects.compliance))
        if missing:
            hard_failures.append(
                f"missing required compliance standards: {', '.join(missing)} "
                f"(service declares: {', '.join(aspects.compliance) or 'none'})"
            )
        else:
            satisfied.append("required_compliance")

    if constraints.allowed_authentication:
        active += 1
        allowed = [auth.value for auth in constraints.allowed_authentication]
        if aspects.authentication not in constraints.allowed_authentication:
            hard_failures.append(
                f"authentication '{aspects.authentication.value}' is not in the allowed set [{', '.join(allowed)}]"
            )
        else:
            satisfied.append("allowed_authentication")

    if constraints.preferred_data_format is not None:
        active += 1
        if aspects.data_format != constraints.preferred_data_format:
            unmet.append(
                f"preferred data_format '{constraints.preferred_data_format.value}' "
                f"but service uses '{aspects.data_format.value}' (weavable format transform)"
            )
        else:
            satisfied.append("preferred_data_format")

    if constraints.require_idempotency:
        active += 1
        if not aspects.idempotency:
            unmet.append("service is not idempotent (weavable idempotency guard)")
        else:
            satisfied.append("require_idempotency")

    if constraints.min_rate_limit is not None:
        active += 1
        if aspects.rate_limit < constraints.min_rate_limit:
            hard_failures.append(
                f"rate limit {aspects.rate_limit} req/min is below required minimum {constraints.min_rate_limit} req/min"
            )
        else:
            satisfied.append("min_rate_limit")

    if constraints.max_latency_tier is not None:
        active += 1
        if aspects.latency_tier.rank > constraints.max_latency_tier.rank:
            hard_failures.append(
                f"latency tier '{aspects.latency_tier.value}' exceeds maximum allowed "
                f"'{constraints.max_latency_tier.value}'"
            )
        else:
            satisfied.append("max_latency_tier")

    if active == 0:
        return ConstraintEvaluation(
            score=1.0, eligible=True, satisfied=[], unmet=[], hard_failures=[]
        )

    eligible = not hard_failures
    if not eligible:
        score = 0.0
    else:
        score = len(satisfied) / active
    return ConstraintEvaluation(
        score=max(0.0, min(1.0, score)),
        eligible=eligible,
        satisfied=satisfied,
        unmet=unmet,
        hard_failures=hard_failures,
    )


def aspects_summary(aspects: AspectSpec) -> dict[str, Any]:
    """Return a JSON-serializable summary of the aspects used in vector payloads."""

    return {
        "authentication": aspects.authentication.value,
        "data_format": aspects.data_format.value,
        "idempotency": aspects.idempotency,
        "rate_limit": aspects.rate_limit,
        "latency_tier": aspects.latency_tier.value,
        "compliance": list(aspects.compliance),
    }
