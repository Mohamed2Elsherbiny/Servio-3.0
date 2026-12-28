"""Unified capability aspect models used by Servio registry contracts.

These models complement the runtime `AspectSpec` representation and are populated
by OpenAPI/XML, MCP, and REST ingestion adapters.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field
from servio.core.contracts import EvidenceKind, EvidenceRecord

if TYPE_CHECKING:
    from servio.core.models import AspectConstraints


class FunctionalAspect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capabilities: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    input_formats: list[str] = Field(default_factory=list)
    output_formats: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class OperationalAspect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    p95_latency_ms: int | None = Field(default=None, ge=0)
    availability: float | None = Field(default=None, ge=0.0, le=1.0)
    throughput_rpm: int | None = Field(default=None, ge=0)
    cost_per_request: float | None = Field(default=None, ge=0.0)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class GovernanceAspect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authentication: str
    permissions: list[str] = Field(default_factory=list)
    privacy_mode: str | None = None
    data_residency: list[str] = Field(default_factory=list)
    compliance: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class CompatibilityAspect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_version: str | None = None
    protocol: str
    dependencies: list[str] = Field(default_factory=list)
    supported_schemas: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRecord] = Field(default_factory=list)


class CapabilityModel(BaseModel):
    """Unified functional, operational, governance, and compatibility representation."""

    model_config = ConfigDict(extra="forbid")

    service_id: str
    service_version: str
    functional: FunctionalAspect
    operational: OperationalAspect
    governance: GovernanceAspect
    compatibility: CompatibilityAspect


def capability_constraint_failures(
    capability: CapabilityModel | None,
    constraints: AspectConstraints,
) -> list[str]:
    """Evaluate governance and budget requirements with fail-closed handling of unknowns."""

    failures: list[str] = []
    needs_capability = bool(
        constraints.required_permissions
        or constraints.allowed_data_residency is not None
        or constraints.max_cost_per_service is not None
        or constraints.max_total_cost is not None
    )
    if capability is None:
        if needs_capability:
            return [
                "capability metadata is unavailable for permission, residency, or budget verification"
            ]
        return failures

    missing_permissions = sorted(
        set(constraints.required_permissions) - set(capability.governance.permissions)
    )
    if missing_permissions:
        failures.append("missing required permissions: " + ", ".join(missing_permissions))

    if constraints.allowed_data_residency is not None:
        if not capability.governance.data_residency:
            failures.append("data residency is unknown")
        else:
            disallowed = sorted(
                set(capability.governance.data_residency) - set(constraints.allowed_data_residency)
            )
            if disallowed:
                failures.append("data residency is not allowed: " + ", ".join(disallowed))

    budget_limit = constraints.max_cost_per_service
    if constraints.max_total_cost is not None:
        budget_limit = (
            constraints.max_total_cost
            if budget_limit is None
            else min(budget_limit, constraints.max_total_cost)
        )
    if budget_limit is not None:
        cost = capability.operational.cost_per_request
        if cost is None:
            failures.append("service cost is unknown; budget cannot be verified")
        elif cost > budget_limit:
            failures.append(f"service cost {cost} exceeds budget {budget_limit}")
    return failures


def build_documented_evidence(
    *,
    source: str,
    service_id: str,
    service_version: str,
    openapi_version: str | None,
    aspects_source: str,
    aspect_schema_version: str,
    tags: list[str],
) -> list[EvidenceRecord]:
    """Build deterministic evidence for one OpenAPI + XML aspect import."""

    evidence = [
        EvidenceRecord(
            kind=EvidenceKind.DOCUMENTED,
            source=source,
            source_ref="#/info",
            claim=f"{service_id} is documented as service version {service_version}",
        ),
        EvidenceRecord(
            kind=EvidenceKind.DECLARED,
            source=source,
            source_ref="#/info/x-servio-tags",
            claim="Service tags: " + ", ".join(sorted(set(tags))),
        ),
        EvidenceRecord(
            kind=EvidenceKind.DECLARED,
            source=aspects_source,
            source_ref="/aspects/@schemaVersion",
            claim=f"Aspect metadata is declared at schema version {aspect_schema_version}",
        ),
    ]
    if openapi_version:
        evidence.append(
            EvidenceRecord(
                kind=EvidenceKind.DOCUMENTED,
                source=source,
                source_ref="#/openapi",
                claim=f"Descriptor uses OpenAPI {openapi_version}",
            )
        )
    return evidence
