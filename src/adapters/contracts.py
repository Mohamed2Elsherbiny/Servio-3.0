"""Shared normalized adapter contracts for REST, MCP, XML, and agent descriptors."""

from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from servio.platform.models import ServiceIntelligence

if TYPE_CHECKING:
    from collections.abc import Mapping


class DescriptorKind(StrEnum):
    REST = "rest"
    MCP = "mcp"
    XML = "xml"
    AGENT = "agent"


class NormalizedDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "3.0"
    kind: DescriptorKind
    source: str = Field(min_length=1)
    service: ServiceIntelligence


class DescriptorAdapter(Protocol):
    kind: DescriptorKind

    def import_descriptor(
        self,
        document: Mapping[str, Any],
        *,
        source: str,
    ) -> NormalizedDescriptor:
        """Validate a source descriptor and normalize it to SIR."""
