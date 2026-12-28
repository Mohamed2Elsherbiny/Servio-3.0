"""Async DAG execution engine (deterministic dry-run + real HTTP mode).

The executor walks the plan's topological ``execution_order`` level by level, running
nodes within a level concurrently. For every node it:

1. gathers payload values from incoming edge mappings (applying casts),
2. fills unbound inputs from constant/external bindings, schema defaults, or (dry-run
   only) deterministic mock values,
3. validates the request payload against the node's input JSON Schema,
4. in dry-run mode synthesizes a deterministic, schema-valid response;
   in real mode sends the request (JSON or XML, credentials and woven adapters
   applied) and validates the decoded response against the output JSON Schema,
5. records a :class:`NodeTrace` with the adapters applied and timing.

Node failures are captured in the trace, downstream dependents are marked ``skipped``
and the overall result status becomes ``failed``. Real-mode configuration problems
(missing credentials, missing required external inputs, unsupported protobuf wire
format) raise typed exceptions before any request is sent.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import networkx as nx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from lxml import etree
from servio.aspects.models import capability_constraint_failures
from servio.composition.schema_matcher import (
    cast_value,
    flatten_schema_fields,
    has_path,
    read_path,
    type_compatible,
    write_path,
)
from servio.core.contracts import RuntimeFeedbackRecord
from servio.core.exceptions import (
    CircuitBreakerOpenError,
    ExecutionCheckpointNotFoundError,
    ExecutionError,
    ExecutionInputError,
    MissingCredentialError,
    PlanValidationError,
    UnsupportedTransformError,
)
from servio.core.models import (
    AuthenticationType,
    CompositionPlan,
    DataFormat,
    ExecutionCheckpoint,
    ExecutionResult,
    FieldSpec,
    NodeTrace,
    PlanEdge,
    PlanNode,
    WovenAspect,
    WovenAspectKind,
    new_id,
    utc_now,
)
from servio.retrieval.aspect_parser import evaluate_constraints
from servio.runtime.feedback import RuntimeFeedbackStore
from servio.runtime.policy import PolicyDecision, validate_execution_policy

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from servio.core.config import Settings

_MOCK_BASE_DATETIME = datetime(2026, 1, 1, tzinfo=UTC)
_MOCK_BASE_DATE = date(2026, 1, 1)
_XML_TAG_INVALID_RE = re.compile(r"[^A-Za-z0-9_.-]")


class _HttpStatusError(Exception):
    """Internal: a real HTTP call returned a non-2xx status."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


class _TransportFailure(ExecutionError):
    """Internal typed wrapper for exhausted HTTP transport retries."""


@dataclass
class _CheckpointState:
    checkpoint_id: str
    outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    traces: dict[str, NodeTrace] = field(default_factory=dict)
    completed_node_ids: set[str] = field(default_factory=set)


@dataclass
class _CircuitState:
    consecutive_failures: int = 0
    opened_at: float | None = None


# ---------------------------------------------------------------------------
# XML helpers (XXE-hardened)
# ---------------------------------------------------------------------------
def _xml_tag(name: str) -> str:
    tag = _XML_TAG_INVALID_RE.sub("_", name)
    if not tag or not (tag[0].isalpha() or tag[0] == "_"):
        tag = f"_{tag}"
    return tag


def _append_xml_value(parent: etree._Element, tag: str, value: Any) -> None:
    element = etree.SubElement(parent, _xml_tag(tag))
    if isinstance(value, dict):
        for key, item in value.items():
            _append_xml_value(element, str(key), item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _append_xml_value(element, "item", item)
    elif value is None:
        return
    elif isinstance(value, bool):
        element.text = "true" if value else "false"
    else:
        element.text = str(value)


def encode_xml_payload(payload: Mapping[str, Any], *, root_tag: str = "request") -> bytes:
    """Encode a JSON-like payload into a deterministic XML document."""

    root = etree.Element(root_tag)
    for key, value in payload.items():
        _append_xml_value(root, str(key), value)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=False)


def _xml_element_to_value(element: etree._Element) -> Any:
    children = [child for child in element if isinstance(child.tag, str)]
    if not children:
        return element.text or ""
    if all(child.tag == "item" for child in children):
        return [_xml_element_to_value(child) for child in children]
    result: dict[str, Any] = {}
    repeated: set[str] = set()
    for child in children:
        tag = str(child.tag)
        value = _xml_element_to_value(child)
        if tag not in result:
            result[tag] = value
        elif tag in repeated:
            result[tag].append(value)
        else:
            result[tag] = [result[tag], value]
            repeated.add(tag)
    return result


def decode_xml_payload(raw: bytes, *, root_tag: str | None = None) -> dict[str, Any]:
    """Decode an XML document (XXE-safe parser) into a JSON-like dict."""

    if b"<!doctype" in raw.lower() or b"<!entity" in raw.lower():
        raise ExecutionError(
            "XML payload contains a DOCTYPE or ENTITY declaration, which is not allowed"
        )
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        recover=False,
        remove_comments=True,
    )
    if not raw.strip():
        raise ExecutionError("XML response body is empty")
    try:
        root = etree.fromstring(raw, parser=parser)
    except etree.XMLSyntaxError as exc:
        raise ExecutionError(f"response is not well-formed XML: {exc}") from exc
    if root_tag is not None and root.tag != root_tag:
        raise ExecutionError(f"expected XML root <{root_tag}> but got <{root.tag}>")
    value = _xml_element_to_value(root)
    if not isinstance(value, dict):
        raise ExecutionError("XML payload root must contain child elements")
    return value


# ---------------------------------------------------------------------------
# Deterministic dry-run mock generation
# ---------------------------------------------------------------------------
def mock_value_for_field(field: FieldSpec, *, service_id: str, operation_id: str) -> Any:
    """Generate a deterministic, schema-valid mock value for one flattened field."""

    digest = hashlib.sha256(f"{service_id}:{operation_id}:{field.path}".encode()).hexdigest()
    seed = int(digest[:6], 16)
    short = digest[:4]

    if field.enum:
        return field.enum[seed % len(field.enum)]

    if field.type == "string":
        format_name = field.format
        if format_name == "date-time":
            moment = _MOCK_BASE_DATETIME + timedelta(seconds=seed % 86400)
            return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        if format_name == "date":
            return (_MOCK_BASE_DATE + timedelta(days=seed % 365)).isoformat()
        if format_name == "email":
            return f"recipient-{digest[:4]}@example.test"
        tokens = set(field.name.lower().split("_"))
        if format_name in {"uri", "url"} or tokens & {"url", "uri", "webhook"}:
            return f"https://example.test/dry-run/{service_id}/{digest[:6]}"
        if field.name == "tax_id":
            return f"TAX-{digest[:6].upper()}"
        if field.name == "invoice_number":
            return f"INV-2026-{digest[:4].upper()}"
        if field.name == "country_code":
            return "DE"
        if field.name == "currency":
            return "EUR"
        if field.name == "language":
            return "en"
        if field.name in {"phone", "phone_number"}:
            return f"+1555010{seed % 10000:04d}"
        if field.name.endswith("_id") or "id" in tokens:
            return f"dryrun-{field.name.replace('_', '-')}-{short}"
        return f"Dry-run {field.name.replace('_', ' ')} from {service_id} ({short})"

    if field.type == "number":
        tokens = set(field.name.lower().split("_"))
        if tokens & {"confidence", "score"}:
            return 0.97
        if tokens & {"amount", "total", "price", "cost"}:
            return 1250.0
        return round(1.0 + (seed % 900) / 10.0, 2)

    if field.type == "integer":
        tokens = set(field.name.lower().split("_"))
        if field.name == "word_count":
            return 12
        if tokens & {"year", "years"}:
            return 7
        return 1 + (seed % 50)

    if field.type == "boolean":
        return True

    if field.type == "array":
        if field.items_type == "string":
            return [f"Dry-run {field.name.replace('_', ' ')} item 1 ({short})"]
        return []

    if field.type == "object":
        return {"mock": True, "digest": digest[:8]}

    if field.type == "null":
        return None

    raise ExecutionError(f"cannot generate a dry-run mock for unsupported JSON type {field.type!r}")


def _value_matches_field_type(value: Any, field: FieldSpec) -> bool:
    """Return True when a request value can be echoed into an output field of *field*'s type."""

    if field.enum and value not in field.enum:
        return False
    if field.type == "string":
        return isinstance(value, str)
    if field.type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if field.type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if field.type == "boolean":
        return isinstance(value, bool)
    if field.type == "array":
        return isinstance(value, list)
    if field.type == "object":
        return isinstance(value, dict)
    return False


def generate_mock_payload(
    node: PlanNode, request_payload: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Build a deterministic mock response for *node* from its output fields.

    Output fields that share a path with a supplied *request_payload* field of a compatible
    type are echoed back (so dry-run traces stay internally coherent, e.g. a validator
    returns the tax id it was asked to validate); every other field gets a deterministic
    synthesized value.
    """

    fields = node.output_fields or flatten_schema_fields(
        node.output_schema, context=f"node {node.id} ({node.service_id}) output schema"
    )
    payload: dict[str, Any] = {}
    for f in fields:
        value: Any = None
        echoed = False
        if request_payload:
            try:
                candidate_value = read_path(dict(request_payload), f.path)
            except KeyError:
                candidate_value = None
            else:
                if _value_matches_field_type(candidate_value, f):
                    value = copy.deepcopy(candidate_value)
                    echoed = True
        if not echoed:
            value = mock_value_for_field(
                f, service_id=node.service_id, operation_id=node.operation_id
            )
        write_path(payload, f.path, value)
    return payload


def _lookup_input(inputs: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    """Look up a caller input by dotted path or by its leaf field name."""

    if path in inputs and inputs[path] is not None:
        return True, inputs[path]
    leaf = path.rsplit(".", 1)[-1]
    if leaf in inputs and inputs[leaf] is not None:
        return True, inputs[leaf]
    return False, None


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------
class PlanExecutor:
    """Executes :class:`CompositionPlan` objects level by level."""

    def __init__(
        self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        # Optional transport override (tests / custom TLS/proxy setups); real calls use http(s).
        self._transport = transport
        self._checkpoints: dict[str, _CheckpointState] = {}
        self._circuit_breakers: dict[str, _CircuitState] = {}
        self.feedback = RuntimeFeedbackStore(
            failure_penalty_ms=settings.adaptive_routing_failure_penalty_ms
        )

    def ingest_runtime_feedback(self, record: RuntimeFeedbackRecord) -> None:
        """Ingest an observed service outcome for optional adaptive routing."""

        if self.settings.runtime_feedback_enabled:
            self.feedback.ingest(record)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def execute(
        self,
        plan: CompositionPlan,
        *,
        inputs: Mapping[str, Any] | None = None,
        dry_run: bool = True,
        resume: bool = False,
        approvals: Mapping[str, bool] | None = None,
    ) -> ExecutionResult:
        """Execute *plan*.

        Raises:
            PlanValidationError: the plan structure/schema is invalid.
            MissingCredentialError: real mode and a node's authentication secret is unset.
            ExecutionInputError: real mode and a required external input was not supplied.
            UnsupportedTransformError: real mode requested an unsupported wire format.
        """

        inputs = dict(inputs or {})
        self._validate_plan_structure(plan)
        self._validate_plan_constraints(plan)
        policy_decisions = validate_execution_policy(plan, approvals=approvals)
        if not dry_run:
            self._validate_real_requirements(plan, inputs)

        fingerprint = self._checkpoint_fingerprint(plan, inputs, dry_run)
        checkpoint = self._checkpoints.get(fingerprint) if resume else None
        if resume and checkpoint is None:
            raise ExecutionCheckpointNotFoundError(
                f"no process-local checkpoint matches plan '{plan.plan_id}' and supplied inputs",
                details={"plan_id": plan.plan_id},
            )
        if checkpoint is None:
            checkpoint = _CheckpointState(checkpoint_id=new_id("checkpoint"))

        execution_id = new_id("exec")
        started_at = utc_now()
        start_perf = time.perf_counter()

        nodes_by_id = {node.id: node for node in plan.nodes}
        incoming_edges: dict[str, list[PlanEdge]] = {node.id: [] for node in plan.nodes}
        outgoing_edges: dict[str, list[PlanEdge]] = {node.id: [] for node in plan.nodes}
        for edge in plan.edges:
            incoming_edges[edge.target_node_id].append(edge)
            outgoing_edges[edge.source_node_id].append(edge)
        woven_by_id = {woven.id: woven for woven in plan.woven_aspects}
        node_scoped_woven: dict[str, list[WovenAspect]] = defaultdict(list)
        for woven in plan.woven_aspects:
            if woven.attach_to == "node":
                node_scoped_woven[woven.target_node_id].append(woven)

        outputs: dict[str, dict[str, Any]] = copy.deepcopy(checkpoint.outputs)
        status_by_node: dict[str, str] = dict.fromkeys(checkpoint.completed_node_ids, "succeeded")
        traces_by_node: dict[str, NodeTrace] = dict(checkpoint.traces)
        traces_in_order: list[NodeTrace] = []

        client: httpx.AsyncClient | None = None
        if not dry_run:
            client = httpx.AsyncClient(
                follow_redirects=False, trust_env=False, transport=self._transport
            )
        try:
            for level in plan.execution_order:
                level_nodes = [nodes_by_id[node_id] for node_id in level.node_ids]
                active_nodes = [
                    node for node in level_nodes if node.id not in checkpoint.completed_node_ids
                ]
                results = await asyncio.gather(
                    *(
                        self._execute_single(
                            plan=plan,
                            node=node,
                            level=level.level,
                            incoming_edges=incoming_edges[node.id],
                            outputs=outputs,
                            status_by_node=status_by_node,
                            inputs=inputs,
                            dry_run=dry_run,
                            http_client=client,
                            woven_by_id=woven_by_id,
                            node_scoped_woven=node_scoped_woven[node.id],
                            policy_decision=policy_decisions[node.id],
                        )
                        for node in active_nodes
                    )
                )
                traces_for_active = dict(
                    zip((node.id for node in active_nodes), results, strict=True)
                )
                for node in level_nodes:
                    if node.id in checkpoint.completed_node_ids:
                        trace = checkpoint.traces[node.id].model_copy(
                            update={"replayed": True, "started_at": utc_now(), "duration_ms": 0.0}
                        )
                    else:
                        trace = traces_for_active[node.id]
                    traces_by_node[node.id] = trace
                    traces_in_order.append(trace)
                    status_by_node[node.id] = trace.status
                    if trace.status == "succeeded" and trace.response_payload is not None:
                        outputs[node.id] = trace.response_payload
                        checkpoint.outputs[node.id] = copy.deepcopy(trace.response_payload)
                        checkpoint.traces[node.id] = trace.model_copy(update={"replayed": False})
                        checkpoint.completed_node_ids.add(node.id)
                self._save_checkpoint(fingerprint, checkpoint)
        finally:
            if client is not None:
                await client.aclose()

        duration_ms = round(max(0.0, (time.perf_counter() - start_perf) * 1000), 3)
        failed = [trace for trace in traces_in_order if trace.status == "failed"]
        status = "failed" if failed else "completed"
        error: str | None = None
        if failed:
            error = "; ".join(
                f"node {trace.node_id} ({trace.service_id}) failed: {trace.error}"
                for trace in failed[:3]
            )

        final_outputs: dict[str, dict[str, Any]] = {}
        for node in plan.nodes:
            if not outgoing_edges[node.id] and node.id in outputs:
                final_outputs[node.id] = outputs[node.id]

        return ExecutionResult(
            execution_id=execution_id,
            plan_id=plan.plan_id,
            dry_run=dry_run,
            status=status,
            node_traces=traces_in_order,
            final_outputs=final_outputs,
            started_at=started_at,
            duration_ms=duration_ms,
            error=error,
            checkpoint=ExecutionCheckpoint(
                checkpoint_id=checkpoint.checkpoint_id,
                plan_id=plan.plan_id,
                completed_node_ids=[
                    node.id for node in plan.nodes if node.id in checkpoint.completed_node_ids
                ],
            ),
        )

    def _checkpoint_fingerprint(
        self, plan: CompositionPlan, inputs: Mapping[str, Any], dry_run: bool
    ) -> str:
        payload = json.dumps(
            {
                "plan": plan.model_dump(mode="json"),
                "inputs": inputs,
                "dry_run": dry_run,
            },
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _save_checkpoint(self, fingerprint: str, checkpoint: _CheckpointState) -> None:
        self._checkpoints[fingerprint] = checkpoint
        while len(self._checkpoints) > self.settings.execution_checkpoint_capacity:
            oldest = next(iter(self._checkpoints))
            del self._checkpoints[oldest]

    def _check_circuit_breaker(self, service_id: str) -> None:
        state = self._circuit_breakers.get(service_id)
        if state is None or state.opened_at is None:
            return
        if time.monotonic() - state.opened_at >= self.settings.circuit_breaker_reset_seconds:
            state.opened_at = None
            return
        raise CircuitBreakerOpenError(
            f"circuit breaker is open for service '{service_id}'",
            details={
                "service_id": service_id,
                "retry_after_seconds": max(
                    0.0,
                    self.settings.circuit_breaker_reset_seconds
                    - (time.monotonic() - state.opened_at),
                ),
            },
        )

    def _record_transient_failure(self, service_id: str) -> None:
        state = self._circuit_breakers.setdefault(service_id, _CircuitState())
        state.consecutive_failures += 1
        if state.consecutive_failures >= self.settings.circuit_breaker_failure_threshold:
            state.opened_at = time.monotonic()

    def _record_service_success(self, service_id: str) -> None:
        self._circuit_breakers.pop(service_id, None)

    # ------------------------------------------------------------------
    # Plan validation (structure + schemas + real-mode preconditions)
    # ------------------------------------------------------------------
    def _validate_plan_structure(self, plan: CompositionPlan) -> None:
        node_ids = [node.id for node in plan.nodes]
        if len(set(node_ids)) != len(node_ids):
            raise PlanValidationError(f"plan '{plan.plan_id}' has duplicate node ids")
        known = set(node_ids)
        level_of: dict[str, int] = {}
        for index, level in enumerate(plan.execution_order):
            if level.level != index:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' execution levels must be contiguous from 0 (found level {level.level} at index {index})"
                )
            for node_id in level.node_ids:
                if node_id not in known:
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' execution_order references unknown node '{node_id}'"
                    )
                if node_id in level_of:
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' lists node '{node_id}' in multiple execution levels"
                    )
                level_of[node_id] = level.level
        if set(level_of) != known:
            missing = sorted(known - set(level_of))
            raise PlanValidationError(
                f"plan '{plan.plan_id}' execution_order is missing nodes: {missing}"
            )

        graph: nx.DiGraph = nx.DiGraph()
        graph.add_nodes_from(node_ids)
        seen_edge_ids: set[str] = set()
        for edge in plan.edges:
            if edge.id in seen_edge_ids:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' has duplicate edge id '{edge.id}'"
                )
            seen_edge_ids.add(edge.id)
            if edge.source_node_id not in known or edge.target_node_id not in known:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' edge '{edge.id}' references unknown nodes "
                    f"({edge.source_node_id} -> {edge.target_node_id})"
                )
            if not edge.mappings:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' edge '{edge.id}' has no field mappings"
                )
            graph.add_edge(edge.source_node_id, edge.target_node_id)
        if not nx.is_directed_acyclic_graph(graph):
            found = nx.find_cycle(graph)
            cycle = [item[0] for item in found] + [found[0][0]]
            raise PlanValidationError(
                f"plan '{plan.plan_id}' contains a cycle: " + " -> ".join(cycle),
                details={"cycle": cycle},
            )
        for edge in plan.edges:
            if level_of[edge.source_node_id] >= level_of[edge.target_node_id]:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' edge '{edge.id}' ({edge.source_node_id} -> {edge.target_node_id}) "
                    "does not point to a strictly later execution level"
                )

        woven_ids = {woven.id for woven in plan.woven_aspects}
        for edge in plan.edges:
            for woven_id in edge.woven_aspect_ids:
                if woven_id not in woven_ids:
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' edge '{edge.id}' references unknown woven aspect '{woven_id}'"
                    )
        for woven in plan.woven_aspects:
            if woven.target_node_id not in known:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' woven aspect '{woven.id}' references unknown node '{woven.target_node_id}'"
                )
            if woven.attach_to == "edge" and woven.source_node_id not in known:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' edge-scoped woven aspect '{woven.id}' has unknown source node"
                )

        for node in plan.nodes:
            for label, schema in (
                ("input_schema", node.input_schema),
                ("output_schema", node.output_schema),
            ):
                try:
                    Draft202012Validator.check_schema(schema)
                except SchemaError as exc:
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' node {node.id} ({node.service_id}) {label} is not a valid "
                        f"JSON Schema: {exc.message}"
                    ) from exc
            for fallback in node.fallbacks:
                if (
                    fallback.input_schema != node.input_schema
                    or fallback.output_schema != node.output_schema
                    or fallback.input_fields != node.input_fields
                    or fallback.output_fields != node.output_fields
                    or fallback.aspects.model_dump(exclude={"service_id"})
                    != node.aspects.model_dump(exclude={"service_id"})
                ):
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' fallback '{fallback.service_id}' for node {node.id} "
                        "is not schema- and aspect-compatible",
                        details={"code": "schema_incompatible", "node_id": node.id},
                    )
                failures = capability_constraint_failures(fallback.capability, plan.constraints)
                if failures:
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' fallback '{fallback.service_id}' violates constraints: "
                        + "; ".join(failures),
                        details={
                            "code": "hard_constraint_conflict",
                            "node_id": node.id,
                            "service_id": fallback.service_id,
                            "failures": failures,
                        },
                    )

        nodes_by_id = {node.id: node for node in plan.nodes}
        for edge in plan.edges:
            source_fields = {
                field.path: field for field in nodes_by_id[edge.source_node_id].output_fields
            }
            target_fields = {
                field.path: field for field in nodes_by_id[edge.target_node_id].input_fields
            }
            for mapping in edge.mappings:
                source = source_fields.get(mapping.source_path)
                target = target_fields.get(mapping.target_path)
                if source is None or target is None:
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' edge '{edge.id}' mapping references a field absent from "
                        "the declared endpoint schemas",
                        details={
                            "code": "schema_incompatible",
                            "source_path": mapping.source_path,
                            "target_path": mapping.target_path,
                        },
                    )
                if source.type != mapping.source_type or target.type != mapping.target_type:
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' edge '{edge.id}' mapping types do not match declared fields",
                        details={
                            "code": "schema_incompatible",
                            "source_path": source.path,
                            "target_path": target.path,
                        },
                    )
                compatible, needs_cast = type_compatible(source.type, target.type)
                if not compatible or (
                    needs_cast and mapping.transform not in {"cast", "cast_and_rename"}
                ):
                    raise PlanValidationError(
                        f"plan '{plan.plan_id}' edge '{edge.id}' maps incompatible field types "
                        f"{source.type} -> {target.type}",
                        details={
                            "code": "schema_incompatible",
                            "source_type": source.type,
                            "target_type": target.type,
                        },
                    )

    def _validate_plan_constraints(self, plan: CompositionPlan) -> None:
        """Re-check hard governance and budget constraints for both dry and real execution."""

        total_cost = 0.0
        for node in plan.nodes:
            aspect_failures = evaluate_constraints(plan.constraints, node.aspects).hard_failures
            capability_failures = capability_constraint_failures(node.capability, plan.constraints)
            failures = [*aspect_failures, *capability_failures]
            if failures:
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' node {node.id} ({node.service_id}) violates execution constraints: "
                    + "; ".join(failures),
                    details={
                        "code": "hard_constraint_conflict",
                        "node_id": node.id,
                        "service_id": node.service_id,
                        "failures": failures,
                    },
                )
            if (
                node.capability is not None
                and node.capability.operational.cost_per_request is not None
            ):
                total_cost += node.capability.operational.cost_per_request

        if (
            plan.constraints.max_total_cost is not None
            and total_cost > plan.constraints.max_total_cost
        ):
            raise PlanValidationError(
                f"plan '{plan.plan_id}' estimated cost {total_cost} exceeds total budget "
                f"{plan.constraints.max_total_cost}",
                details={
                    "code": "budget_exceeded",
                    "estimated_cost": total_cost,
                    "budget": plan.constraints.max_total_cost,
                },
            )

    def _validate_real_requirements(self, plan: CompositionPlan, inputs: Mapping[str, Any]) -> None:
        missing_credentials: list[str] = []
        missing_inputs: list[str] = []
        unsupported: list[str] = []

        for node in plan.nodes:
            auth = node.aspects.authentication
            if auth == AuthenticationType.API_KEY and self.settings.auth_api_key is None:
                missing_credentials.append(
                    f"node {node.id} ({node.service_id}) uses api_key authentication; set SERVIO_AUTH_API_KEY"
                )
            elif auth == AuthenticationType.OAUTH2 and self.settings.auth_oauth2_token is None:
                missing_credentials.append(
                    f"node {node.id} ({node.service_id}) uses oauth2 authentication; set SERVIO_AUTH_OAUTH2_TOKEN"
                )
            elif auth == AuthenticationType.JWT and self.settings.auth_jwt_token is None:
                missing_credentials.append(
                    f"node {node.id} ({node.service_id}) uses jwt authentication; set SERVIO_AUTH_JWT_TOKEN"
                )
            if node.aspects.data_format not in (DataFormat.JSON, DataFormat.XML):
                unsupported.append(
                    f"node {node.id} ({node.service_id}) declares data_format "
                    f"'{node.aspects.data_format.value}', which cannot be sent over real HTTP by Servio"
                )
            if not node.base_url.startswith(("http://", "https://")):
                raise PlanValidationError(
                    f"plan '{plan.plan_id}' node {node.id} base_url '{node.base_url}' must use http:// or https://"
                )

        if missing_credentials:
            raise MissingCredentialError(
                "real execution requires credentials that are not configured: "
                + "; ".join(missing_credentials),
                details={"missing_credentials": missing_credentials},
            )
        if unsupported:
            raise UnsupportedTransformError(
                "real execution cannot send unsupported wire formats: " + "; ".join(unsupported),
                details={"unsupported_nodes": unsupported},
            )

        mapped_targets: dict[str, set[str]] = defaultdict(set)
        for edge in plan.edges:
            for mapping in edge.mappings:
                mapped_targets[edge.target_node_id].add(mapping.target_path)

        for node in plan.nodes:
            binding_by_path = {binding.target_path: binding for binding in node.bindings}
            for binding in node.bindings:
                if binding.kind != "external":
                    continue
                found, _value = _lookup_input(inputs, binding.target_path)
                if found:
                    continue
                if binding.value is not None:
                    continue
                if binding.required:
                    missing_inputs.append(
                        f"'{binding.target_path}' for node {node.id} ({node.service_id})"
                    )
            for f in node.input_fields:
                if not f.required or f.has_default:
                    continue
                if f.path in mapped_targets[node.id] or f.path in binding_by_path:
                    continue
                missing_inputs.append(
                    f"'{f.path}' for node {node.id} ({node.service_id}) has no mapping, binding or default"
                )

        if missing_inputs:
            raise ExecutionInputError(
                "real execution is missing required external input(s): "
                + ", ".join(missing_inputs)
                + ". Supply them in 'inputs' or run with dry_run=true.",
                details={"missing_inputs": missing_inputs},
            )

    # ------------------------------------------------------------------
    # Per-node execution
    # ------------------------------------------------------------------
    def _describe_adaptations(
        self,
        *,
        node: PlanNode,
        incoming_edges: Sequence[PlanEdge],
        woven_by_id: Mapping[str, WovenAspect],
        node_scoped_woven: Sequence[WovenAspect],
    ) -> tuple[list[str], list[WovenAspect]]:
        adaptations: list[str] = []
        for edge in incoming_edges:
            for woven_id in edge.woven_aspect_ids:
                woven = woven_by_id.get(woven_id)
                if woven is None:
                    continue
                if woven.kind == WovenAspectKind.FORMAT_TRANSFORM:
                    adaptations.append(
                        f"edge {edge.id} ({edge.source_node_id}->{edge.target_node_id}) format_transform: "
                        f"{woven.config.get('from_format')} -> {woven.config.get('to_format')}"
                    )
                elif woven.kind == WovenAspectKind.AUTH_BRIDGE:
                    adaptations.append(
                        f"edge {edge.id} ({edge.source_node_id}->{edge.target_node_id}) auth_bridge: "
                        f"{woven.config.get('strategy')} ({woven.config.get('from_auth')} -> "
                        f"{woven.config.get('to_auth')}, header {woven.config.get('target_header')})"
                    )
                else:
                    adaptations.append(
                        f"edge {edge.id} ({edge.source_node_id}->{edge.target_node_id}) {woven.kind.value}"
                    )
            for mismatch in edge.mismatches:
                if mismatch.code.value == "IDEMPOTENCY_RISK":
                    adaptations.append(
                        f"edge {edge.id} ({edge.source_node_id}->{edge.target_node_id}) idempotency_risk: "
                        "automatic retries disabled for non-idempotent target"
                    )
        for woven in node_scoped_woven:
            if woven.kind == WovenAspectKind.IDEMPOTENCY_GUARD:
                adaptations.append(
                    f"node {node.id} idempotency_guard: derive '{woven.config.get('key_header')}' "
                    f"({woven.config.get('derivation')})"
                )
            elif woven.kind == WovenAspectKind.RATE_LIMIT_GUARD:
                adaptations.append(
                    f"node {node.id} rate_limit_guard: {woven.config.get('requests_per_minute')} req/min "
                    f"burst {woven.config.get('burst')} with exponential backoff"
                )
            elif woven.kind == WovenAspectKind.TIMEOUT_BUDGET:
                adaptations.append(
                    f"node {node.id} timeout_budget: {woven.config.get('timeout_seconds')}s "
                    f"(p95 {woven.config.get('target_p95_ms')}ms, tier "
                    f"{woven.config.get('from_tier')} -> {woven.config.get('to_tier')})"
                )
            else:  # pragma: no cover - node-scoped woven aspects are fixed by the weaver
                adaptations.append(f"node {node.id} {woven.kind.value}")
        return adaptations, list(node_scoped_woven)

    async def _execute_single(
        self,
        *,
        plan: CompositionPlan,
        node: PlanNode,
        level: int,
        incoming_edges: Sequence[PlanEdge],
        outputs: Mapping[str, dict[str, Any]],
        status_by_node: Mapping[str, str],
        inputs: Mapping[str, Any],
        dry_run: bool,
        http_client: httpx.AsyncClient | None,
        woven_by_id: Mapping[str, WovenAspect],
        node_scoped_woven: Sequence[WovenAspect],
        policy_decision: PolicyDecision,
    ) -> NodeTrace:
        started_at = utc_now()
        start_perf = time.perf_counter()
        request_url = node.base_url.rstrip("/") + "/" + node.path.lstrip("/")
        executed_node = node
        fallback_from: str | None = None
        adaptations, active_woven = self._describe_adaptations(
            node=node,
            incoming_edges=incoming_edges,
            woven_by_id=woven_by_id,
            node_scoped_woven=node_scoped_woven,
        )

        failed_upstream = sorted(
            {
                edge.source_node_id
                for edge in incoming_edges
                if status_by_node.get(edge.source_node_id) != "succeeded"
            }
        )
        if failed_upstream:
            duration_ms = round(max(0.0, (time.perf_counter() - start_perf) * 1000), 3)
            return NodeTrace(
                node_id=node.id,
                service_id=node.service_id,
                level=level,
                status="skipped",
                dry_run=dry_run,
                request_url=request_url,
                request_payload={},
                response_payload=None,
                adaptations=[],
                started_at=started_at,
                duration_ms=duration_ms,
                error=f"skipped: upstream node(s) {', '.join(failed_upstream)} did not succeed",
                policy_decision=policy_decision.model_dump(mode="json"),
            )

        status: str = "failed"
        response_payload: dict[str, Any] | None = None
        http_status: int | None = None
        error: str | None = None
        payload: dict[str, Any] = {}
        try:
            payload = self._build_payload(
                node=node,
                incoming_edges=incoming_edges,
                outputs=outputs,
                inputs=inputs,
                dry_run=dry_run,
            )
            if dry_run:
                response_payload = generate_mock_payload(node, payload)
                self._validate_payload(
                    node.output_schema, response_payload, node=node, direction="output"
                )
                status = "succeeded"
            else:
                if http_client is None:  # pragma: no cover - guarded by execute()
                    raise ExecutionError(
                        "internal error: HTTP client is not initialised for real execution"
                    )
                (
                    response_payload,
                    http_status,
                    executed_node,
                    fallback_from,
                    failed_services,
                ) = await self._call_real_with_fallback(
                    plan=plan,
                    node=node,
                    payload=payload,
                    active_woven=active_woven,
                    client=http_client,
                )
                for failed_service in failed_services:
                    self._record_transient_failure(failed_service)
                self._record_service_success(executed_node.service_id)
                request_url = (
                    executed_node.base_url.rstrip("/") + "/" + executed_node.path.lstrip("/")
                )
                if fallback_from is not None:
                    adaptations.append(
                        f"runtime fallback: {fallback_from} -> {executed_node.service_id}"
                    )
                status = "succeeded"
        except Exception as exc:  # noqa: BLE001 - every node failure must become a trace record
            response_payload = None
            status = "failed"
            if isinstance(exc, _HttpStatusError):
                http_status = exc.status
                error = str(exc)
            else:
                error = f"{type(exc).__name__}: {exc}"

        duration_ms = round(max(0.0, (time.perf_counter() - start_perf) * 1000), 3)
        return NodeTrace(
            node_id=node.id,
            level=level,
            status=status,
            dry_run=dry_run,
            service_id=executed_node.service_id,
            request_url=request_url,
            request_payload=payload,
            response_payload=response_payload,
            adaptations=adaptations,
            started_at=started_at,
            duration_ms=duration_ms,
            error=error,
            http_status=http_status,
            fallback_from=fallback_from,
            policy_decision=policy_decision.model_dump(mode="json"),
        )

    def _build_payload(
        self,
        *,
        node: PlanNode,
        incoming_edges: Sequence[PlanEdge],
        outputs: Mapping[str, dict[str, Any]],
        inputs: Mapping[str, Any],
        dry_run: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        fields_by_path = {field.path: field for field in node.input_fields}

        for edge in incoming_edges:
            if edge.source_node_id not in outputs:
                raise ExecutionError(
                    f"node {node.id} ({node.service_id}) cannot read output of upstream node "
                    f"{edge.source_node_id}: output is unavailable"
                )
            source_output = outputs[edge.source_node_id]
            for mapping in edge.mappings:
                if mapping.target_node_id != node.id:
                    continue
                target_field = fields_by_path.get(mapping.target_path)
                try:
                    value = read_path(source_output, mapping.source_path)
                except KeyError as exc:
                    if target_field is not None and target_field.required:
                        raise ExecutionError(
                            f"node {node.id} ({node.service_id}) required input '{mapping.target_path}' "
                            f"could not be satisfied: upstream node {edge.source_node_id} output "
                            f"'{mapping.source_path}' is missing"
                        ) from exc
                    continue
                if mapping.transform in ("cast", "cast_and_rename"):
                    value = cast_value(value, mapping.source_type, mapping.target_type)
                write_path(payload, mapping.target_path, value)

        for binding in node.bindings:
            if has_path(payload, binding.target_path):
                continue  # explicit data-flow mapping takes precedence
            field = fields_by_path.get(binding.target_path)
            if binding.kind == "constant":
                if binding.value is not None:
                    value = copy.deepcopy(binding.value)
                elif dry_run:
                    value = self._mock_input_value(node, field, binding.target_path)
                else:
                    raise ExecutionError(
                        f"constant binding for '{binding.target_path}' on node {node.id} ({node.service_id}) has no value"
                    )
            else:
                found, supplied = _lookup_input(inputs, binding.target_path)
                if found:
                    value = supplied
                elif binding.value is not None:
                    value = copy.deepcopy(binding.value)
                elif dry_run:
                    value = self._mock_input_value(node, field, binding.target_path)
                elif binding.required:
                    raise ExecutionInputError(
                        f"missing required external input '{binding.target_path}' for node {node.id} ({node.service_id})"
                    )
                else:
                    continue
            write_path(payload, binding.target_path, value)

        for field in node.input_fields:
            if field.has_default and not has_path(payload, field.path):
                write_path(payload, field.path, copy.deepcopy(field.default))

        self._validate_payload(node.input_schema, payload, node=node, direction="input")
        return payload

    def _mock_input_value(self, node: PlanNode, field: FieldSpec | None, path: str) -> Any:
        if field is None:
            raise ExecutionError(
                f"cannot synthesize dry-run input '{path}' for node {node.id} ({node.service_id}): "
                "field metadata is missing from input_fields"
            )
        return mock_value_for_field(
            field, service_id=node.service_id, operation_id=node.operation_id
        )

    def _validate_payload(
        self, schema: dict[str, Any], payload: dict[str, Any], *, node: PlanNode, direction: str
    ) -> None:
        validator = Draft202012Validator(schema)
        errors = sorted(
            validator.iter_errors(payload),
            key=lambda err: ([str(part) for part in err.absolute_path], err.message),
        )
        if not errors:
            return
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "<root>"
        if direction == "input":
            raise ExecutionError(
                f"request payload for node {node.id} ({node.service_id}) violates its input schema "
                f"at '{location}': {first.message}"
            )
        raise ExecutionError(
            f"response from node {node.id} ({node.service_id}) violates its output schema "
            f"at '{location}': {first.message}"
        )

    # ------------------------------------------------------------------
    # Real HTTP calls
    # ------------------------------------------------------------------
    def _auth_headers(self, node: PlanNode) -> dict[str, str]:
        auth = node.aspects.authentication
        if auth == AuthenticationType.NONE:
            return {}
        if auth == AuthenticationType.API_KEY:
            if self.settings.auth_api_key is None:
                raise MissingCredentialError(
                    f"node {node.id} ({node.service_id}) requires api_key; set SERVIO_AUTH_API_KEY"
                )
            return {self.settings.api_key_header: self.settings.auth_api_key.get_secret_value()}
        if auth == AuthenticationType.OAUTH2:
            if self.settings.auth_oauth2_token is None:
                raise MissingCredentialError(
                    f"node {node.id} ({node.service_id}) requires oauth2; set SERVIO_AUTH_OAUTH2_TOKEN"
                )
            return {"Authorization": f"Bearer {self.settings.auth_oauth2_token.get_secret_value()}"}
        if auth == AuthenticationType.JWT:
            if self.settings.auth_jwt_token is None:
                raise MissingCredentialError(
                    f"node {node.id} ({node.service_id}) requires jwt; set SERVIO_AUTH_JWT_TOKEN"
                )
            return {"Authorization": f"Bearer {self.settings.auth_jwt_token.get_secret_value()}"}
        raise MissingCredentialError(
            f"unsupported authentication type '{auth.value}' on node {node.id}"
        )

    async def _call_real_with_fallback(
        self,
        *,
        plan: CompositionPlan,
        node: PlanNode,
        payload: dict[str, Any],
        active_woven: Sequence[WovenAspect],
        client: httpx.AsyncClient,
    ) -> tuple[dict[str, Any], int, PlanNode, str | None, list[str]]:
        safe_to_reroute = node.aspects.idempotency or any(
            woven.kind == WovenAspectKind.IDEMPOTENCY_GUARD for woven in active_woven
        )
        fallbacks = node.fallbacks if safe_to_reroute else []

        route_nodes = [node]
        for fallback in fallbacks:
            route_nodes.append(
                node.model_copy(
                    update={
                        "service_id": fallback.service_id,
                        "name": fallback.name,
                        "registry": fallback.registry,
                        "base_url": fallback.base_url,
                        "operation_id": fallback.operation_id,
                        "method": fallback.method,
                        "path": fallback.path,
                        "aspects": fallback.aspects,
                        "input_schema": fallback.input_schema,
                        "output_schema": fallback.output_schema,
                        "input_fields": fallback.input_fields,
                        "output_fields": fallback.output_fields,
                        "request_content_type": fallback.request_content_type,
                        "response_content_type": fallback.response_content_type,
                        "capability": fallback.capability,
                        "provenance": fallback.provenance,
                        "fallbacks": [],
                    }
                )
            )
        if (
            self.settings.runtime_feedback_enabled
            and self.settings.adaptive_routing_enabled
            and safe_to_reroute
            and len(route_nodes) > 1
        ):
            ordered_ids = self.feedback.order(
                [candidate.service_id for candidate in route_nodes],
                minimum_observations=self.settings.adaptive_routing_min_observations,
            )
            by_id = {candidate.service_id: candidate for candidate in route_nodes}
            route_nodes = [by_id[service_id] for service_id in ordered_ids]

        failed_services: list[str] = []
        first_error: Exception | None = None
        for route_node in route_nodes:
            try:
                self._check_circuit_breaker(route_node.service_id)
            except CircuitBreakerOpenError as exc:
                if first_error is None:
                    first_error = exc
                continue

            started = time.perf_counter()
            try:
                response, status = await self._call_real(
                    plan=plan,
                    node=route_node,
                    payload=payload,
                    active_woven=active_woven,
                    client=client,
                )
            except Exception as exc:
                latency_ms = max(0.0, (time.perf_counter() - started) * 1000)
                if self._is_recoverable(exc):
                    status_code = exc.status if isinstance(exc, _HttpStatusError) else None
                    self.ingest_runtime_feedback(
                        RuntimeFeedbackRecord(
                            service_id=route_node.service_id,
                            success=False,
                            latency_ms=latency_ms,
                            status_code=status_code,
                        )
                    )
                    failed_services.append(route_node.service_id)
                    if first_error is None:
                        first_error = exc
                    continue
                for failed_service in failed_services:
                    self._record_transient_failure(failed_service)
                raise
            latency_ms = max(0.0, (time.perf_counter() - started) * 1000)
            self.ingest_runtime_feedback(
                RuntimeFeedbackRecord(
                    service_id=route_node.service_id,
                    success=True,
                    latency_ms=latency_ms,
                    status_code=status,
                )
            )
            used_fallback = route_node.service_id != node.service_id
            return (
                response,
                status,
                route_node,
                node.service_id if used_fallback else None,
                failed_services,
            )

        for failed_service in failed_services:
            self._record_transient_failure(failed_service)
        if first_error is not None:
            raise first_error
        raise CircuitBreakerOpenError(
            f"all routes are unavailable for service '{node.service_id}'",
            details={"service_id": node.service_id},
        )

    @staticmethod
    def _is_recoverable(error: Exception) -> bool:
        return isinstance(error, _TransportFailure) or (
            isinstance(error, _HttpStatusError) and (error.status == 429 or error.status >= 500)
        )

    async def _call_real(
        self,
        *,
        plan: CompositionPlan,
        node: PlanNode,
        payload: dict[str, Any],
        active_woven: Sequence[WovenAspect],
        client: httpx.AsyncClient,
    ) -> tuple[dict[str, Any], int]:
        request_url = node.base_url.rstrip("/") + "/" + node.path.lstrip("/")
        data_format = node.aspects.data_format
        headers: dict[str, str] = {
            "Accept": node.response_content_type or data_format.media_type,
        }
        headers.update(self._auth_headers(node))

        has_idempotency_guard = any(
            woven.kind == WovenAspectKind.IDEMPOTENCY_GUARD for woven in active_woven
        )
        if has_idempotency_guard:
            guard = next(
                woven for woven in active_woven if woven.kind == WovenAspectKind.IDEMPOTENCY_GUARD
            )
            header_name = str(guard.config.get("key_header") or node.aspects.idempotency_key_header)
            canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
            key = hashlib.sha256(f"{plan.plan_id}:{node.id}:{canonical}".encode()).hexdigest()
            headers[header_name] = key

        timeout_seconds = self.settings.execution_timeout_seconds
        timeout_guard = next(
            (w for w in active_woven if w.kind == WovenAspectKind.TIMEOUT_BUDGET), None
        )
        if timeout_guard is not None:
            try:
                timeout_seconds = float(
                    timeout_guard.config.get("timeout_seconds", timeout_seconds)
                )
            except (TypeError, ValueError) as exc:
                raise ExecutionError(
                    f"node {node.id} has an invalid timeout_budget config: {timeout_guard.config.get('timeout_seconds')!r}"
                ) from exc

        request_kwargs: dict[str, Any] = {"headers": headers}
        if data_format == DataFormat.JSON:
            headers["Content-Type"] = DataFormat.JSON.media_type
            request_kwargs["json"] = payload
        elif data_format == DataFormat.XML:
            headers["Content-Type"] = DataFormat.XML.media_type
            request_kwargs["content"] = encode_xml_payload(payload, root_tag="request")
        else:  # pragma: no cover - pre-validated in _validate_real_requirements
            raise UnsupportedTransformError(
                f"node {node.id} ({node.service_id}) uses unsupported data_format '{data_format.value}'"
            )

        attempts = (
            self.settings.http_max_attempts
            if (node.aspects.idempotency or has_idempotency_guard)
            else 1
        )
        response: httpx.Response | None = None
        last_transport_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                response = await client.request(
                    node.method,
                    request_url,
                    timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
                    **request_kwargs,
                )
            except httpx.HTTPError as exc:
                response = None
                last_transport_error = exc
                if attempt < attempts:
                    await asyncio.sleep(self.settings.retry_backoff_seconds * attempt)
                    continue
                break
            if (response.status_code == 429 or response.status_code >= 500) and attempt < attempts:
                await asyncio.sleep(self.settings.retry_backoff_seconds * attempt)
                continue
            break

        if response is None:
            raise _TransportFailure(
                f"HTTP {node.method} {request_url} failed after {attempts} attempt(s): "
                f"{type(last_transport_error).__name__}: {last_transport_error}"
            )
        if not (200 <= response.status_code < 300):
            snippet = response.text[:300].replace("\n", " ")
            raise _HttpStatusError(
                f"HTTP {response.status_code} from {node.method} {request_url}: {snippet}",
                status=response.status_code,
            )
        decoded = self._decode_response(node, response)
        self._validate_payload(node.output_schema, decoded, node=node, direction="output")
        return decoded, response.status_code

    def _decode_response(self, node: PlanNode, response: httpx.Response) -> dict[str, Any]:
        content_type = response.headers.get("content-type", "").lower()
        text = response.text
        if not text.strip():
            return {}
        looks_xml = text.lstrip().startswith("<")
        if "xml" in content_type or (looks_xml and "json" not in content_type):
            return decode_xml_payload(response.content)
        try:
            data = response.json()
        except ValueError as exc:
            raise ExecutionError(
                f"node {node.id} ({node.service_id}) returned a response that is neither JSON nor XML "
                f"(content-type: {content_type or 'unknown'})"
            ) from exc
        if not isinstance(data, dict):
            raise ExecutionError(
                f"node {node.id} ({node.service_id}) returned JSON of type {type(data).__name__}; "
                "an object response is required"
            )
        return data
