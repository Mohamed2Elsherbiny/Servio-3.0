"""P1 adapters from OpenAPI, XML aspect, REST, and MCP descriptors.

The existing registry parser remains the runtime source of truth. These adapters
provide validation and capability conversion primitives for additional descriptor
inputs without introducing a dedicated graph or service database.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from servio.aspects.models import (
    CapabilityModel,
    CompatibilityAspect,
    FunctionalAspect,
    GovernanceAspect,
    OperationalAspect,
)
from servio.core.contracts import EvidenceKind, EvidenceRecord

if TYPE_CHECKING:
    from collections.abc import Mapping


class MCPDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    description: str = ""
    version: str = "1.0.0"
    transport: str = "stdio"
    protocol: str = "mcp"
    authentication: str = "none"
    data_residency: list[str] = Field(default_factory=list)
    compliance: list[str] = Field(default_factory=list)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)


class RESTDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    openapi_version: str = Field(min_length=1)
    base_url: str = Field(min_length=1)
    capabilities: list[str] = Field(default_factory=list)
    authentication: str = "none"
    data_format: str = "json"
    rate_limit: int = Field(default=1, gt=0)
    p95_latency_ms: int | None = Field(default=None, ge=0)
    compliance: list[str] = Field(default_factory=list)


def import_mcp_descriptor(document: Mapping[str, Any], *, source: str) -> CapabilityModel:
    """Validate an MCP tool/service descriptor and convert it to a capability model."""

    try:
        descriptor = MCPDescriptor.model_validate(document)
    except ValidationError as exc:
        raise ValueError(f"invalid MCP descriptor at {source}: {exc}") from exc

    evidence = [
        EvidenceRecord(
            kind=EvidenceKind.DECLARED,
            source=source,
            source_ref="#",
            claim=f"MCP descriptor declares capability '{descriptor.name}'",
        )
    ]
    supported_schemas = [
        name
        for name, schema in (
            ("input_schema", descriptor.input_schema),
            ("output_schema", descriptor.output_schema),
        )
        if schema
    ]
    return CapabilityModel(
        service_id=descriptor.name,
        service_version=descriptor.version,
        functional=FunctionalAspect(
            capabilities=[descriptor.name],
            domains=[],
            input_formats=["json"] if descriptor.input_schema else [],
            output_formats=["json"] if descriptor.output_schema else [],
            evidence=evidence,
        ),
        operational=OperationalAspect(evidence=evidence),
        governance=GovernanceAspect(
            authentication=descriptor.authentication,
            data_residency=descriptor.data_residency,
            compliance=descriptor.compliance,
            evidence=evidence,
        ),
        compatibility=CompatibilityAspect(
            api_version=descriptor.version,
            protocol=descriptor.protocol,
            dependencies=[descriptor.transport],
            supported_schemas=supported_schemas,
            evidence=evidence,
        ),
    )


def import_rest_descriptor(document: Mapping[str, Any], *, source: str) -> CapabilityModel:
    """Validate a compact REST/OpenAPI-derived descriptor."""

    try:
        descriptor = RESTDescriptor.model_validate(document)
    except ValidationError as exc:
        raise ValueError(f"invalid REST descriptor at {source}: {exc}") from exc

    evidence = [
        EvidenceRecord(
            kind=EvidenceKind.DOCUMENTED,
            source=source,
            source_ref="#/info",
            claim=f"REST service {descriptor.service_id} is documented at version {descriptor.version}",
        )
    ]
    return CapabilityModel(
        service_id=descriptor.service_id,
        service_version=descriptor.version,
        functional=FunctionalAspect(
            capabilities=descriptor.capabilities,
            input_formats=[descriptor.data_format],
            output_formats=[descriptor.data_format],
            evidence=evidence,
        ),
        operational=OperationalAspect(
            p95_latency_ms=descriptor.p95_latency_ms,
            throughput_rpm=descriptor.rate_limit,
            evidence=evidence,
        ),
        governance=GovernanceAspect(
            authentication=descriptor.authentication,
            compliance=descriptor.compliance,
            evidence=evidence,
        ),
        compatibility=CompatibilityAspect(
            api_version=descriptor.openapi_version,
            protocol=descriptor.base_url.split(":", 1)[0]
            if ":" in descriptor.base_url
            else "https",
            supported_schemas=["json-schema"],
            evidence=evidence,
        ),
    )
