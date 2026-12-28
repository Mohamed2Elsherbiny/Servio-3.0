"""DAG validation/topological ordering and the deterministic composition engine.

Two pieces live here:

* :class:`CompositionGraphBuilder` - a thin wrapper around a NetworkX ``DiGraph`` that
  rejects cycles at edge-insertion time (``nx.is_directed_acyclic_graph``) and computes
  deterministic topological generations for level-by-level execution.
* :class:`CompositionEngine` - resolves schema bindings, checks aspect transitions and
  searches candidate combinations (best summed retrieval score first) until a feasible
  :class:`CompositionPlan` is found. Unresolvable schema or compliance conflicts reject
  a combination and the search automatically falls back to the next alternative.
"""

from __future__ import annotations

import copy
import heapq
import math
import re
from typing import TYPE_CHECKING, Any

import networkx as nx
from servio.aspects.models import capability_constraint_failures
from servio.composition.aspect_weaver import AspectWeaver
from servio.composition.schema_matcher import (
    FieldMatchCandidate,
    SchemaMatcher,
    name_tokens,
    type_compatible,
)
from servio.core.contracts import EvidenceKind, EvidenceRecord, ProvenanceRecord
from servio.core.exceptions import (
    CompositionError,
    CompositionSearchError,
    CycleDetectedError,
    NoFeasiblePlanError,
)
from servio.core.models import (
    AspectConstraints,
    CompositionPlan,
    EndpointSpec,
    ExecutionLevel,
    FallbackService,
    FieldMapping,
    FieldSpec,
    InputBinding,
    MismatchSeverity,
    PlanEdge,
    PlanNode,
    RejectedAttempt,
    ScoredCandidate,
    ServiceRecord,
    SubTask,
    UnmetConstraint,
    WovenAspect,
    WovenAspectKind,
    new_id,
)
from servio.retrieval.aspect_parser import evaluate_constraints, evaluate_transition

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from servio.core.config import Settings

_RULE_PRIORITY: dict[str, int] = {
    "exact_name": 0,
    "name_token_overlap": 1,
    "lexical_synonym": 2,
    "type_fallback": 3,
}
_MAX_PLAN_REJECTIONS = 25
_MAX_ERROR_REJECTIONS = 15


def _node_sort_key(node_id: str) -> tuple[int, str]:
    """Sort ``n1, n2, ..., n10`` naturally; other ids sort lexicographically after."""

    match = re.search(r"(\d+)$", node_id)
    if match and node_id[: match.start()] == "n":
        return (int(match.group(1)), node_id)
    return (10**9, node_id)


def _candidate_provenance(candidate: ScoredCandidate) -> ProvenanceRecord:
    if candidate.provenance is not None:
        return candidate.provenance
    return ProvenanceRecord(
        evidence=[
            EvidenceRecord(
                kind=EvidenceKind.UNCERTAIN,
                source="composition-input",
                claim="No candidate evidence provenance was provided to the composition engine",
            )
        ],
        policy_id="servio-composition",
        policy_version="2.0.0",
    )


class CompositionGraphBuilder:
    """Deterministic DAG builder that refuses to create cycles."""

    def __init__(self, node_ids: Iterable[str] = ()) -> None:
        self._graph: nx.DiGraph = nx.DiGraph()
        for node_id in node_ids:
            self.add_node(node_id)

    @property
    def graph(self) -> nx.DiGraph:
        """The underlying NetworkX directed graph (read-only by convention)."""

        return self._graph

    def add_node(self, node_id: str) -> None:
        """Add a node; duplicate ids raise :class:`CompositionError`."""

        if node_id in self._graph:
            raise CompositionError(
                f"duplicate plan node id '{node_id}'", details={"node_id": node_id}
            )
        self._graph.add_node(node_id)

    def has_node(self, node_id: str) -> bool:
        """Return True when *node_id* exists in the graph."""

        return node_id in self._graph

    def has_edge(self, source_node_id: str, target_node_id: str) -> bool:
        """Return True when the directed edge exists."""

        return self._graph.has_edge(source_node_id, target_node_id)

    def would_create_cycle(self, source_node_id: str, target_node_id: str) -> bool:
        """Return True if inserting ``source -> target`` would introduce a cycle."""

        if source_node_id not in self._graph or target_node_id not in self._graph:
            raise CompositionError(
                f"cannot add edge {source_node_id} -> {target_node_id}: unknown node "
                f"(known nodes: {sorted(self._graph.nodes, key=_node_sort_key)})"
            )
        if source_node_id == target_node_id:
            return True
        if self._graph.has_edge(source_node_id, target_node_id):
            return False
        return bool(nx.has_path(self._graph, target_node_id, source_node_id))

    def add_edge(
        self,
        source_node_id: str,
        target_node_id: str,
        *,
        data: Mapping[str, Any] | None = None,
    ) -> None:
        """Add ``source -> target`` or raise :class:`CycleDetectedError` with the cycle path."""

        if source_node_id not in self._graph or target_node_id not in self._graph:
            raise CompositionError(
                f"cannot add edge {source_node_id} -> {target_node_id}: unknown node "
                f"(known nodes: {sorted(self._graph.nodes, key=_node_sort_key)})"
            )
        if source_node_id == target_node_id:
            raise CycleDetectedError(
                f"self-loop edge {source_node_id} -> {target_node_id} is not allowed",
                details={
                    "source": source_node_id,
                    "target": target_node_id,
                    "cycle": [source_node_id, target_node_id],
                },
            )
        if self._graph.has_edge(source_node_id, target_node_id):
            raise CompositionError(
                f"duplicate edge {source_node_id} -> {target_node_id}",
                details={"source": source_node_id, "target": target_node_id},
            )
        if self.would_create_cycle(source_node_id, target_node_id):
            path = nx.shortest_path(self._graph, target_node_id, source_node_id)
            cycle = [source_node_id, *path]
            raise CycleDetectedError(
                f"adding edge {source_node_id} -> {target_node_id} would create a cycle: "
                + " -> ".join(cycle),
                details={"source": source_node_id, "target": target_node_id, "cycle": cycle},
            )
        if data:
            self._graph.add_edge(source_node_id, target_node_id, **data)
        else:
            self._graph.add_edge(source_node_id, target_node_id)

    def edge_data(self, source_node_id: str, target_node_id: str) -> dict[str, Any]:
        """Return the attribute dict of an existing edge."""

        return dict(self._graph[source_node_id][target_node_id])

    def is_acyclic(self) -> bool:
        """Return the result of ``networkx.is_directed_acyclic_graph``."""

        return bool(nx.is_directed_acyclic_graph(self._graph))

    def verify_acyclic(self) -> None:
        """Raise :class:`CycleDetectedError` if the graph contains a cycle."""

        if self.is_acyclic():
            return
        try:
            found = nx.find_cycle(self._graph)
            cycle = [edge[0] for edge in found] + [found[0][0]]
        except nx.NetworkXNoCycle:  # pragma: no cover - contradictory, but fail loudly
            cycle = []
        raise CycleDetectedError(
            "composition graph contains a cycle: " + " -> ".join(cycle),
            details={"cycle": cycle},
        )

    def topological_order(self) -> list[str]:
        """Return a deterministic topological ordering of all nodes."""

        self.verify_acyclic()
        return list(nx.lexicographical_topological_sort(self._graph, key=_node_sort_key))

    def execution_levels(self) -> list[ExecutionLevel]:
        """Group nodes into topological generations (each level can run concurrently)."""

        self.verify_acyclic()
        levels: list[ExecutionLevel] = []
        for index, generation in enumerate(nx.topological_generations(self._graph)):
            ordered = sorted(generation, key=_node_sort_key)
            levels.append(ExecutionLevel(level=index, node_ids=ordered))
        return levels


class _AttemptRejected(Exception):
    """Internal signal: the current candidate combination is infeasible."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason


class CompositionEngine:
    """Builds executable :class:`CompositionPlan` DAGs from ranked discovery candidates."""

    def __init__(self, *, settings: Settings, matcher: SchemaMatcher) -> None:
        self.settings = settings
        self.matcher = matcher

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def compose(
        self,
        *,
        query: str,
        subtasks: Sequence[SubTask],
        candidates: Mapping[str, Sequence[ScoredCandidate]],
        constraints: AspectConstraints | None = None,
        caller_inputs: Mapping[str, Any] | None = None,
        planner_mode: str = "deterministic",
    ) -> CompositionPlan:
        """Search candidate combinations (highest summed retrieval score first) until one
        yields a feasible plan.

        Raises:
            NoFeasiblePlanError: every combination was rejected and the search space was
                exhausted within the configured bound.
            CompositionSearchError: the configured ``max_composition_combinations`` bound
                was hit before the search space was exhausted.
        """

        constraints = constraints or AspectConstraints()
        caller_input_keys = {str(key) for key in (caller_inputs or {})}
        if not subtasks:
            raise NoFeasiblePlanError("cannot compose a plan without sub-tasks")

        eligible_lists: list[list[ScoredCandidate]] = []
        empty_subtasks: list[str] = []
        capability_rejections: list[RejectedAttempt] = []
        for subtask in subtasks:
            raw = list(candidates.get(subtask.id, []))
            deduped: dict[str, ScoredCandidate] = {}
            for candidate in sorted(
                raw,
                key=lambda item: (-item.score.final_score, item.service.service_id),
            ):
                failures = [
                    *evaluate_constraints(constraints, candidate.service.aspects).hard_failures,
                    *capability_constraint_failures(candidate.service.capability, constraints),
                ]
                if (
                    candidate.score.eligible
                    and not failures
                    and candidate.service.service_id not in deduped
                ):
                    deduped[candidate.service.service_id] = candidate
                elif failures:
                    capability_rejections.append(
                        RejectedAttempt(
                            selection={subtask.id: candidate.service.service_id},
                            code="hard_constraint",
                            reason="; ".join(failures),
                            provenance=_candidate_provenance(candidate),
                        )
                    )
            if not deduped:
                empty_subtasks.append(subtask.id)
            eligible_lists.append(list(deduped.values()))
        if empty_subtasks:
            raise NoFeasiblePlanError(
                "no eligible candidates available for sub-task(s): " + ", ".join(empty_subtasks),
                details={
                    "code": "no_eligible_candidate",
                    "subtasks_without_candidates": empty_subtasks,
                    "rejections": [
                        rejection.model_dump(mode="json")
                        for rejection in capability_rejections[:_MAX_ERROR_REJECTIONS]
                    ],
                },
            )

        node_count = len(subtasks)
        start = tuple(0 for _ in range(node_count))
        # Round the priority so floating-point noise cannot reorder tied combinations;
        # ties then fall back to lexicographic candidate-index order (earlier sub-tasks first).
        initial_score = -round(
            sum(eligible_lists[i][0].score.final_score for i in range(node_count)), 9
        )
        heap: list[tuple[float, tuple[int, ...]]] = [(initial_score, start)]
        visited: set[tuple[int, ...]] = {start}
        rejected: list[RejectedAttempt] = list(capability_rejections)
        evaluated = 0
        max_combinations = self.settings.max_composition_combinations
        total_combinations = math.prod(len(items) for items in eligible_lists)

        while heap and evaluated < max_combinations:
            _negative_total, indices = heapq.heappop(heap)
            evaluated += 1
            combo = [eligible_lists[i][indices[i]] for i in range(node_count)]
            selection = {subtasks[i].id: combo[i].service.service_id for i in range(node_count)}
            try:
                return self._attempt(
                    query=query,
                    subtasks=subtasks,
                    combo=combo,
                    constraints=constraints,
                    caller_input_keys=caller_input_keys,
                    planner_mode=planner_mode,
                    prior_rejections=list(rejected[:_MAX_PLAN_REJECTIONS]),
                    fallback_lists={
                        subtasks[index].id: eligible_lists[index] for index in range(node_count)
                    },
                )
            except _AttemptRejected as rejection:
                rejected.append(
                    RejectedAttempt(
                        selection=selection,
                        code=rejection.code,
                        reason=rejection.reason,
                        provenance=ProvenanceRecord(
                            evidence=[
                                evidence
                                for candidate in combo
                                for evidence in _candidate_provenance(candidate).evidence
                            ],
                            policy_id="servio-composition",
                            policy_version="2.0.0",
                        ),
                    )
                )
            except CycleDetectedError as exc:
                rejected.append(
                    RejectedAttempt(
                        selection=selection,
                        code=exc.code,
                        reason=str(exc),
                        provenance=ProvenanceRecord(
                            evidence=[
                                evidence
                                for candidate in combo
                                for evidence in _candidate_provenance(candidate).evidence
                            ],
                            policy_id="servio-composition",
                            policy_version="2.0.0",
                        ),
                    )
                )

            for i in range(node_count):
                next_indices = list(indices)
                next_indices[i] += 1
                if next_indices[i] >= len(eligible_lists[i]):
                    continue
                next_tuple = tuple(next_indices)
                if next_tuple in visited:
                    continue
                visited.add(next_tuple)
                next_score = -round(
                    sum(
                        eligible_lists[j][next_tuple[j]].score.final_score
                        for j in range(node_count)
                    ),
                    9,
                )
                heapq.heappush(heap, (next_score, next_tuple))

        summaries = [rejection.model_dump() for rejection in rejected[:_MAX_ERROR_REJECTIONS]]
        details: dict[str, Any] = {
            "evaluated_combinations": evaluated,
            "total_combinations": total_combinations,
            "rejections": summaries,
        }
        if heap:  # bound hit while unexplored combinations remain
            raise CompositionSearchError(
                f"no feasible plan found after evaluating {evaluated} of {total_combinations} candidate "
                f"combinations (max_composition_combinations={max_combinations}); raise the bound or "
                "tighten the query/constraints",
                details=details,
            )
        raise NoFeasiblePlanError(
            f"no feasible composition plan found after evaluating {evaluated} candidate combination(s); "
            f"last rejection: {rejected[-1].code if rejected else 'none'}",
            details=details,
        )

    # ------------------------------------------------------------------
    # Single combination attempt
    # ------------------------------------------------------------------
    def _attempt(
        self,
        *,
        query: str,
        subtasks: Sequence[SubTask],
        combo: Sequence[ScoredCandidate],
        constraints: AspectConstraints,
        caller_input_keys: set[str],
        planner_mode: str,
        prior_rejections: list[RejectedAttempt],
        fallback_lists: Mapping[str, Sequence[ScoredCandidate]],
    ) -> CompositionPlan:
        seen_services = [candidate.service.service_id for candidate in combo]
        duplicates = sorted(
            {service_id for service_id in seen_services if seen_services.count(service_id) > 1}
        )
        if duplicates:
            raise _AttemptRejected(
                "duplicate_service",
                "combination selects the same service more than once: " + ", ".join(duplicates),
            )

        drafts: list[PlanNode] = []
        for index, (subtask, candidate) in enumerate(zip(subtasks, combo, strict=True)):
            node = self._draft_node(index, subtask, candidate)
            fallback_endpoints: list[FallbackService] = []
            for alternative in fallback_lists.get(subtask.id, ()):
                if alternative.service.service_id == candidate.service.service_id:
                    continue
                alt_node = self._draft_node(index, subtask, alternative)
                if (
                    alt_node.input_schema != node.input_schema
                    or alt_node.output_schema != node.output_schema
                    or alt_node.aspects.model_dump(exclude={"service_id"})
                    != node.aspects.model_dump(exclude={"service_id"})
                    or evaluate_constraints(constraints, alt_node.aspects).hard_failures
                    or capability_constraint_failures(alt_node.capability, constraints)
                ):
                    continue
                fallback_endpoints.append(
                    FallbackService(
                        service_id=alt_node.service_id,
                        name=alt_node.name,
                        registry=alt_node.registry,
                        base_url=alt_node.base_url,
                        operation_id=alt_node.operation_id,
                        method=alt_node.method,
                        path=alt_node.path,
                        aspects=alt_node.aspects,
                        input_schema=alt_node.input_schema,
                        output_schema=alt_node.output_schema,
                        input_fields=alt_node.input_fields,
                        output_fields=alt_node.output_fields,
                        request_content_type=alt_node.request_content_type,
                        response_content_type=alt_node.response_content_type,
                        capability=alt_node.capability,
                        provenance=alt_node.provenance,
                    )
                )
            drafts.append(node.model_copy(update={"fallbacks": fallback_endpoints}))
        if constraints.max_total_cost is not None:
            total_cost = sum(
                node.capability.operational.cost_per_request
                for node in drafts
                if node.capability is not None
                and node.capability.operational.cost_per_request is not None
            )
            if total_cost > constraints.max_total_cost:
                raise _AttemptRejected(
                    "budget_exceeded",
                    f"plan service cost {total_cost} exceeds total budget {constraints.max_total_cost}",
                )
        index_by_id = {node.id: index for index, node in enumerate(drafts)}

        graph = CompositionGraphBuilder(node.id for node in drafts)
        edge_mappings: dict[tuple[str, str], list[FieldMapping]] = {}
        used_source_fields: dict[str, set[tuple[str, str]]] = {node.id: set() for node in drafts}

        def edge_allowed(source_id: str, target_id: str) -> bool:
            if (source_id, target_id) in edge_mappings:
                return True
            return not graph.would_create_cycle(source_id, target_id)

        def record_mapping(
            source_node: PlanNode,
            candidate_match: FieldMatchCandidate,
            target_node: PlanNode,
            target_field: FieldSpec,
        ) -> None:
            mapping = self.matcher.make_mapping(
                source_node.id, target_node.id, candidate_match, target_field
            )
            key = (source_node.id, target_node.id)
            if key not in edge_mappings:
                edge_mappings[key] = []
                graph.add_edge(source_node.id, target_node.id)
            edge_mappings[key].append(mapping)
            used_source_fields[target_node.id].add((source_node.id, candidate_match.source.path))

        bindings_by_node: dict[str, list[InputBinding]] = {node.id: [] for node in drafts}
        unresolved: list[str] = []

        for target_index, target_node in enumerate(drafts):
            ordered_fields = sorted(target_node.input_fields, key=lambda spec: not spec.required)
            for field in ordered_fields:
                caller_hinted = field.path in caller_input_keys or field.name in caller_input_keys
                external_allowed = (
                    caller_hinted or field.name in self.settings.external_binding_fields
                )
                semantic_forward = self._semantic_candidates(
                    field, target_index, target_node, drafts, allow_backward=False
                )
                if not field.required:
                    semantic_forward = [
                        item
                        for item in semantic_forward
                        if item[1].confidence >= self.matcher.optional_confidence_floor
                    ]

                mapped = False
                for source_node, match in semantic_forward:
                    if not edge_allowed(source_node.id, target_node.id):
                        continue
                    record_mapping(source_node, match, target_node, field)
                    mapped = True
                    break
                if not mapped and field.required:
                    # Backward data flow is only a rescue path for required inputs.
                    for source_node, match in self._semantic_candidates(
                        field, target_index, target_node, drafts, allow_backward=True
                    ):
                        if index_by_id[source_node.id] < target_index:
                            continue
                        if not edge_allowed(source_node.id, target_node.id):
                            continue
                        record_mapping(source_node, match, target_node, field)
                        mapped = True
                        break
                if mapped:
                    continue

                if caller_hinted:
                    bindings_by_node[target_node.id].append(
                        InputBinding(
                            target_path=field.path,
                            kind="external",
                            value=None,
                            required=field.required,
                            description=f"Caller supplied '{field.name}' as an input hint.",
                        )
                    )
                    continue
                if field.has_default:
                    bindings_by_node[target_node.id].append(
                        InputBinding(
                            target_path=field.path,
                            kind="constant",
                            value=copy.deepcopy(field.default),
                            required=field.required,
                            description=f"Schema default for '{field.path}'."
                            + (f" {field.description}" if field.description else ""),
                        )
                    )
                    continue
                if external_allowed:
                    bindings_by_node[target_node.id].append(
                        InputBinding(
                            target_path=field.path,
                            kind="external",
                            value=None,
                            required=field.required,
                            description=(
                                f"No upstream service produces '{field.path}'; caller must supply it as an "
                                "external input."
                            ),
                        )
                    )
                    continue
                if not field.required:
                    continue

                # Required field with no semantic source and no binding: try a best-effort type fallback
                # from an unused, type-compatible upstream output.
                fallback_mapped = False
                for source_node, match in self._type_fallback_candidates(
                    field, target_index, target_node, drafts, used_source_fields[target_node.id]
                ):
                    if not edge_allowed(source_node.id, target_node.id):
                        continue
                    record_mapping(source_node, match, target_node, field)
                    fallback_mapped = True
                    break
                if fallback_mapped:
                    continue
                unresolved.append(
                    f"node {target_node.id} ({target_node.service_id}) required input '{field.path}' has no "
                    "compatible upstream output, no schema default, and is not an external binding field"
                )

        if unresolved:
            raise _AttemptRejected("unresolved_schema", "; ".join(unresolved))

        final_nodes = [
            node.model_copy(update={"bindings": bindings_by_node[node.id]}) for node in drafts
        ]
        final_by_id = {node.id: node for node in final_nodes}

        # Finalize edges in deterministic (source, target) order.
        ordered_edge_keys = sorted(
            edge_mappings, key=lambda key: (index_by_id[key[0]], index_by_id[key[1]])
        )
        weaver = AspectWeaver(api_key_header=self.settings.api_key_header)
        node_guard_keys: set[tuple[str, str]] = set()
        woven_aspects: list[WovenAspect] = []
        warnings: list[str] = []
        plan_edges: list[PlanEdge] = []

        for edge_index, key in enumerate(ordered_edge_keys, start=1):
            source_node = final_by_id[key[0]]
            target_node = final_by_id[key[1]]
            edge_id = f"e{edge_index}"
            mismatches = evaluate_transition(source_node.aspects, target_node.aspects)
            hard = [
                mismatch
                for mismatch in mismatches
                if mismatch.severity == MismatchSeverity.HARD_CONFLICT
            ]
            if hard:
                details = "; ".join(
                    f"{mismatch.code.value}: {mismatch.description}" for mismatch in hard
                )
                raise _AttemptRejected(
                    "aspect_conflict",
                    f"edge {source_node.id} ({source_node.service_id}) -> {target_node.id} "
                    f"({target_node.service_id}) has unresolvable aspect conflict(s): {details}",
                )
            edge = PlanEdge(
                id=edge_id,
                source_node_id=source_node.id,
                target_node_id=target_node.id,
                mappings=edge_mappings[key],
                mismatches=mismatches,
                woven_aspect_ids=[],
            )
            woven, edge_warnings = weaver.weave_edge(
                edge_id=edge_id,
                source=source_node,
                target=target_node,
                mismatches=mismatches,
                node_guard_keys=node_guard_keys,
            )
            woven_aspects.extend(woven)
            warnings.extend(edge_warnings)
            edge = edge.model_copy(
                update={"woven_aspect_ids": [item.id for item in woven if item.attach_to == "edge"]}
            )
            plan_edges.append(edge)

        woven_aspects.extend(
            weaver.weave_constraint_guards(
                nodes=final_nodes, constraints=constraints, node_guard_keys=node_guard_keys
            )
        )

        # Global hard constraints and soft unmet constraints per node.
        unmet: list[UnmetConstraint] = []
        for node in final_nodes:
            evaluation = evaluate_constraints(constraints, node.aspects)
            if not evaluation.eligible:
                raise _AttemptRejected(
                    "hard_constraint",
                    f"node {node.id} ({node.service_id}) violates hard constraints: "
                    + "; ".join(evaluation.hard_failures),
                )
            for item in evaluation.unmet:
                if "not idempotent" in item:
                    if (node.id, WovenAspectKind.IDEMPOTENCY_GUARD.value) in node_guard_keys:
                        warnings.append(
                            f"node {node.id} ({node.service_id}) is not idempotent; constraint "
                            "require_idempotency is mitigated by a woven idempotency guard"
                        )
                    else:
                        unmet.append(
                            UnmetConstraint(
                                constraint="require_idempotency",
                                detail=item,
                                severity="soft",
                                node_id=node.id,
                            )
                        )
                else:
                    constraint_key = (
                        "preferred_data_format" if "data_format" in item else "constraint"
                    )
                    unmet.append(
                        UnmetConstraint(
                            constraint=constraint_key,
                            detail=item,
                            severity="soft",
                            node_id=node.id,
                        )
                    )

        execution_order = graph.execution_levels()
        mean_candidate = sum(node.candidate_score for node in final_nodes) / len(final_nodes)
        mapping_confidences = [
            mapping.confidence for edge in plan_edges for mapping in edge.mappings
        ]
        mean_mapping = (
            sum(mapping_confidences) / len(mapping_confidences) if mapping_confidences else 1.0
        )
        penalty = min(0.2, 0.02 * len(woven_aspects) + 0.01 * len(unmet))
        confidence = round(
            max(0.0, min(1.0, 0.6 * mean_candidate + 0.4 * mean_mapping - penalty)), 4
        )

        return CompositionPlan(
            plan_id=new_id("plan"),
            query=query,
            nodes=final_nodes,
            edges=plan_edges,
            woven_aspects=woven_aspects,
            execution_order=execution_order,
            unmet_constraints=unmet,
            confidence_score=confidence,
            constraints=constraints,
            planner_mode=planner_mode,
            warnings=warnings,
            rejections=prior_rejections,
        )

    # ------------------------------------------------------------------
    # Node / endpoint construction helpers
    # ------------------------------------------------------------------
    def _select_endpoint(
        self, service: ServiceRecord, subtask: SubTask
    ) -> tuple[EndpointSpec, list[FieldSpec], list[FieldSpec]]:
        """Choose the operation that best matches *subtask* and flatten its I/O schemas."""

        subtask_tokens = set(
            name_tokens(subtask.description + " " + subtask.action + " " + subtask.obj)
        )
        best_endpoint = service.endpoints[0]
        best_score = -1
        for endpoint in service.endpoints:
            endpoint_tokens = set(name_tokens(endpoint.searchable_text() + " " + endpoint.path))
            score = len(subtask_tokens & endpoint_tokens)
            if score > best_score:
                best_score = score
                best_endpoint = endpoint

        context = f"{service.service_id}/{best_endpoint.operation_id}"
        input_fields = (
            list(best_endpoint.input_fields)
            if best_endpoint.input_fields
            else self.matcher.flatten(
                best_endpoint.input_schema, context=f"{context} request schema"
            )
        )
        output_fields = (
            list(best_endpoint.output_fields)
            if best_endpoint.output_fields
            else self.matcher.flatten(
                best_endpoint.output_schema, context=f"{context} response schema"
            )
        )
        return best_endpoint, input_fields, output_fields

    def _draft_node(self, index: int, subtask: SubTask, candidate: ScoredCandidate) -> PlanNode:
        service = candidate.service
        endpoint, input_fields, output_fields = self._select_endpoint(service, subtask)
        return PlanNode(
            id=f"n{index + 1}",
            subtask_id=subtask.id,
            service_id=service.service_id,
            name=service.name,
            registry=service.registry,
            base_url=service.base_url,
            operation_id=endpoint.operation_id,
            method=endpoint.method,
            path=endpoint.path,
            description=endpoint.summary,
            aspects=service.aspects,
            input_schema=endpoint.input_schema,
            output_schema=endpoint.output_schema,
            input_fields=input_fields,
            output_fields=output_fields,
            bindings=[],
            candidate_score=candidate.score.final_score,
            request_content_type=endpoint.request_content_type,
            response_content_type=endpoint.response_content_type,
            capability=service.capability,
            provenance=_candidate_provenance(candidate),
        )

    # ------------------------------------------------------------------
    # Field-source candidate ranking
    # ------------------------------------------------------------------
    def _semantic_candidates(
        self,
        target_field: FieldSpec,
        target_index: int,
        target_node: PlanNode,
        drafts: Sequence[PlanNode],
        *,
        allow_backward: bool = True,
    ) -> list[tuple[PlanNode, FieldMatchCandidate]]:
        """All name/synonym-based source candidates for *target_field*, best first."""

        ranked: list[tuple[tuple[Any, ...], PlanNode, FieldMatchCandidate]] = []
        for source_index, source_node in enumerate(drafts):
            if source_node.id == target_node.id:
                continue
            if not allow_backward and source_index >= target_index:
                continue
            for field_index, source_field in enumerate(source_node.output_fields):
                matches = self.matcher.match_candidates(
                    target_field, [source_field], include_type_fallback=False
                )
                if not matches:
                    continue
                match = matches[0]
                direction = 0 if source_index < target_index else 1
                distance = abs(source_index - target_index)
                sort_key = (
                    _RULE_PRIORITY[match.rule],
                    -match.confidence,
                    direction,
                    distance,
                    field_index,
                )
                ranked.append((sort_key, source_node, match))
        ranked.sort(key=lambda item: item[0])
        return [(source_node, match) for _, source_node, match in ranked]

    def _type_fallback_candidates(
        self,
        target_field: FieldSpec,
        target_index: int,
        target_node: PlanNode,
        drafts: Sequence[PlanNode],
        used_sources: set[tuple[str, str]],
    ) -> list[tuple[PlanNode, FieldMatchCandidate]]:
        """Type-compatible fallback sources for a required field, closest node first."""

        ranked: list[tuple[tuple[Any, ...], PlanNode, FieldMatchCandidate]] = []
        for source_index, source_node in enumerate(drafts):
            if source_node.id == target_node.id:
                continue
            direction = 0 if source_index < target_index else 1
            distance = abs(source_index - target_index)
            for field_index, source_field in enumerate(source_node.output_fields):
                if (source_node.id, source_field.path) in used_sources:
                    continue
                compatible, needs_cast = type_compatible(source_field.type, target_field.type)
                if not compatible:
                    continue
                match = FieldMatchCandidate(
                    source=source_field,
                    rule="type_fallback",
                    confidence=self.matcher.type_fallback_confidence,
                )
                sort_key = (direction, distance, 1 if needs_cast else 0, field_index)
                ranked.append((sort_key, source_node, match))
        ranked.sort(key=lambda item: item[0])
        return [(source_node, match) for _, source_node, match in ranked]
