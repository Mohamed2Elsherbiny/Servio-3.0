"""Servio orchestrator agent: intent planning, discovery, composition and execution.

The orchestrator coordinates three sub-agents behind one runtime:

* :class:`~servio.mcp.sub_agents.registry_agent.RegistryAgent` loads and searches the
  disjoint registries (each with its own Qdrant collection).
* :class:`~servio.mcp.sub_agents.aspect_agent.AspectAgent` extracts and evaluates
  cross-cutting constraints.
* :class:`~servio.mcp.sub_agents.composer_agent.ComposerAgent` synthesizes and executes
  the composition DAG.

Intent decomposition has two implementations:

* A deterministic rule-based planner (always available offline) that splits a query
  into ordered action clauses and recognises implicit "summarize then send" steps.
* An optional local-Ollama (or explicitly configured OpenAI-compatible) LLM planner.
  Local Ollama failures fall back to the deterministic planner only when
  ``allow_deterministic_fallback`` is true, and the fallback is recorded in the intent
  plan's notes. OpenAI-compatible failures never fall back silently.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from servio.composition.schema_matcher import SchemaMatcher
from servio.core.exceptions import (
    LLMProviderError,
    LLMResponseError,
    RegistryLoadError,
)
from servio.core.llm_adapter import (
    LLMProvider,
    ResolvedEmbeddingProvider,
    ResolvedLLMProvider,
    extract_json_object,
    resolve_embedding_provider,
    resolve_llm_provider,
)
from servio.core.models import (
    AspectConstraints,
    CompositionPlan,
    DiscoveryResult,
    ExecuteResponse,
    ExecutionResult,
    HealthStatus,
    IntentPlan,
    RegistryInfo,
    SubTask,
    SubtaskCandidates,
)
from servio.discovery.intent import IntentExtractionResult, extract_business_intent
from servio.discovery.tradeoffs import explain_alternatives
from servio.mcp.sub_agents.aspect_agent import AspectAgent
from servio.mcp.sub_agents.composer_agent import ComposerAgent
from servio.mcp.sub_agents.registry_agent import RegistryAgent
from servio.retrieval.vector_store import (
    MultiRegistryVectorIndex,
    QdrantVectorStore,
)
from servio.retrieval.wordnet_scorer import WordNetScorer

if TYPE_CHECKING:
    from servio.core.config import Settings

logger = logging.getLogger("servio.orchestrator")

# ---------------------------------------------------------------------------
# Deterministic intent decomposition
# ---------------------------------------------------------------------------
_ACTION_VERBS: tuple[str, ...] = (
    "extract",
    "validate",
    "verify",
    "check",
    "summarize",
    "summarise",
    "condense",
    "send",
    "dispatch",
    "notify",
    "deliver",
    "archive",
    "store",
    "lookup",
    "look up",
    "post",
    "create",
    "process",
    "fetch",
    "find",
    "route",
    "escalate",
    "handle",
    "run",
    "call",
    "get",
    "generate",
    "convert",
    "translate",
    "parse",
    "classify",
    "scan",
    "detect",
    "compute",
    "calculate",
    "retrieve",
    "search",
    "enrich",
    "merge",
    "aggregate",
    "schedule",
    "update",
    "register",
    "publish",
    "upload",
    "download",
    "write",
    "read",
)
_VERB_ALTERNATION = "|".join(
    re.escape(verb) for verb in sorted(_ACTION_VERBS, key=len, reverse=True)
)
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:;|,|\s+\bthen\b\s+|\s+\bfinally\b\s+|\s+\band\s+(?=(?:" + _VERB_ALTERNATION + r")\b))",
    re.IGNORECASE,
)
_LEADING_FILLER_RE = re.compile(
    r"^(?:and|then|also|finally|please|first|next|after\s+that)\b[\s,]*", re.IGNORECASE
)
_STRIP_PUNCT_RE = re.compile(r"^[\s\-–—:;,.]+|[\s\-–—:;,.?!]+$")
_SUMMARY_HINT_RE = re.compile(
    r"\b(summary|summarize|summarise|summarized|condense|condensed|brief)\b", re.IGNORECASE
)
_SEND_LEAD_RE = re.compile(r"^(send|dispatch|notify|deliver|email|sms|text)\b", re.IGNORECASE)
_ALERT_HINT_RE = re.compile(
    r"\b(alert|notification|notify|message|email|sms|slack|webhook|dispatch)\b", re.IGNORECASE
)


def _normalize_clause(clause: str) -> str:
    cleaned = re.sub(r"\s+", " ", clause).strip()
    cleaned = _STRIP_PUNCT_RE.sub("", cleaned)
    while True:
        updated = _LEADING_FILLER_RE.sub("", cleaned, count=1).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return _STRIP_PUNCT_RE.sub("", cleaned)


def _starts_with_action(clause: str) -> bool:
    lowered = clause.lower()
    return any(lowered == verb or lowered.startswith(verb + " ") for verb in _ACTION_VERBS)


def _split_into_clauses(query: str) -> list[str]:
    """Split *query* into ordered action clauses, re-merging list fragments."""

    raw_fragments = _CLAUSE_SPLIT_RE.split(query.strip())
    clauses: list[str] = []
    for fragment in raw_fragments:
        cleaned = _normalize_clause(fragment)
        if not cleaned:
            continue
        if clauses and not _starts_with_action(cleaned):
            # A comma-separated list item (e.g. "email, SMS or Slack") belongs to the
            # previous instruction rather than forming its own sub-task.
            clauses[-1] = f"{clauses[-1]} {cleaned}".strip()
            continue
        clauses.append(cleaned)
    return clauses


def _subtask_from_text(text: str, *, order: int) -> SubTask:
    words = text.split()
    first = words[0].lower() if words else "process"
    action = first if first.isalpha() else "process"
    if " ".join(words[:2]).lower() == "look up":
        action = "lookup"
    obj = " ".join(words[1:]) if action != "process" or first.isalpha() else text
    return SubTask(id=f"st-{order + 1}", description=text, action=action, obj=obj, order=order)


def deterministic_subtasks(query: str) -> list[SubTask]:
    """Rule-based decomposition of a natural-language capability query.

    Splits on commas, semicolons, "then"/"finally" and "and <action verb>", then expands
    compound "send a summary alert" clauses into an explicit summarize step followed by
    the alert step so downstream composition can wire the summary into the alert message.
    """

    clauses = _split_into_clauses(query)
    if not clauses:
        clauses = [query.strip() or "process request"]
    descriptions: list[str] = []
    for clause in clauses:
        if (
            _SEND_LEAD_RE.match(clause)
            and _SUMMARY_HINT_RE.search(clause)
            and _ALERT_HINT_RE.search(clause)
        ):
            descriptions.append("summarize the extracted text into a concise summary brief")
            descriptions.append(clause)
        else:
            descriptions.append(clause)
    return [_subtask_from_text(text, order=index) for index, text in enumerate(descriptions)]


# ---------------------------------------------------------------------------
# LLM prompt
# ---------------------------------------------------------------------------
_LLM_SYSTEM_PROMPT = (
    "You are Servio's intent planner. Decompose the user's workflow request into an ordered "
    "list of capability sub-tasks that can each be fulfilled by one API service. Preserve "
    "execution order, split compound steps (for example a request to send a summary implies "
    "summarize first, then notify), and do not invent services that are unavailable. Also "
    "extract cross-cutting constraints mentioned in the request. Respond with ONLY a JSON "
    "object matching this shape: "
    '{"subtasks":[{"description":"...","action":"...","object":"..."}],'
    '"constraints":{"required_compliance":["gdpr"],"allowed_authentication":null,'
    '"preferred_data_format":null,"require_idempotency":false,"min_rate_limit":null,'
    '"max_latency_tier":null}}. Use lowercase snake_case compliance names from '
    "[gdpr, pci_dss, hipaa, soc2, iso27001]."
)


class OrchestratorAgent:
    """Stateful Servio orchestrator runtime (providers, registries, sub-agents)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.aspect_agent = AspectAgent()
        self.embedding_resolution: ResolvedEmbeddingProvider | None = None
        self.llm_resolution: ResolvedLLMProvider | None = None
        self.wordnet: WordNetScorer | None = None
        self.vector_store: QdrantVectorStore | None = None
        self.vector_index: MultiRegistryVectorIndex | None = None
        self.registry_agent: RegistryAgent | None = None
        self.matcher: SchemaMatcher | None = None
        self.composer_agent: ComposerAgent | None = None
        self._initialized = False
        self._startup_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _reset(self) -> None:
        self.embedding_resolution = None
        self.llm_resolution = None
        self.wordnet = None
        self.vector_store = None
        self.vector_index = None
        self.registry_agent = None
        self.matcher = None
        self.composer_agent = None
        self._initialized = False

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    async def startup(self) -> None:
        """Resolve providers, load WordNet/registries and build the sub-agents.

        Idempotent and concurrency-safe. Failures are loud typed exceptions
        (``ProviderUnavailableError``, ``WordNetUnavailableError``,
        ``RegistryLoadError``, spec errors, ...) and leave the runtime uninitialized.
        """

        if self._initialized:
            return
        async with self._startup_lock:
            if self._initialized:
                return
            try:
                embedding_resolution = resolve_embedding_provider(self.settings)
                llm_resolution = resolve_llm_provider(self.settings)
                if embedding_resolution.fallback_used:
                    logger.warning("embedding fallback active: %s", embedding_resolution.detail)
                if llm_resolution.fallback_used:
                    logger.warning("llm fallback active: %s", llm_resolution.detail)
                wordnet = await asyncio.to_thread(
                    WordNetScorer,
                    nltk_data_dir=self.settings.nltk_data_dir,
                    metric=self.settings.wordnet_similarity,
                    floor=self.settings.wordnet_similarity_floor,
                )
                store = QdrantVectorStore(
                    mode=self.settings.vector_store_mode,
                    url=self.settings.qdrant_url,
                    path=self.settings.qdrant_path,
                )
                try:
                    index = MultiRegistryVectorIndex(
                        store, collection_prefix=self.settings.qdrant_collection_prefix
                    )
                    registry_agent = RegistryAgent(
                        settings=self.settings,
                        embedder=embedding_resolution.provider,
                        wordnet=wordnet,
                        store=store,
                        index=index,
                    )
                    await registry_agent.load()
                except Exception:
                    store.close()
                    raise
                matcher = SchemaMatcher(wordnet)
                composer_agent = ComposerAgent(settings=self.settings, matcher=matcher)
            except Exception:
                self._reset()
                raise

            self.embedding_resolution = embedding_resolution
            self.llm_resolution = llm_resolution
            self.wordnet = wordnet
            self.vector_store = store
            self.vector_index = index
            self.registry_agent = registry_agent
            self.matcher = matcher
            self.composer_agent = composer_agent
            self._initialized = True

    async def close(self) -> None:
        """Release the vector store and reset the runtime."""

        if self.vector_store is not None:
            self.vector_store.close()
        self._reset()

    def _require_ready(self) -> None:
        if not self._initialized or self.registry_agent is None or self.composer_agent is None:
            raise RegistryLoadError("orchestrator runtime is not initialized; call startup() first")
        if (
            self.llm_resolution is None
            or self.embedding_resolution is None
            or self.vector_store is None
        ):
            raise RegistryLoadError("orchestrator runtime is partially initialized")

    # ------------------------------------------------------------------
    # Intent planning
    # ------------------------------------------------------------------
    def _llm_prompt(self, query: str) -> str:
        catalog_lines: list[str] = []
        if self.registry_agent is not None:
            for record in self.registry_agent.records():
                summaries = "; ".join(endpoint.summary for endpoint in record.endpoints[:2])
                catalog_lines.append(
                    f"{record.service_id} [{record.registry}]: {record.name} - {summaries}"
                )
        payload = {
            "query": query,
            "available_services": catalog_lines,
            "instructions": (
                "Return one sub-task per distinct capability in execution order. "
                "Prefer descriptions that clearly name the action and object."
            ),
        }
        return json.dumps(payload, indent=2)

    def _plan_with_llm(
        self, query: str, provider: LLMProvider
    ) -> tuple[list[SubTask], AspectConstraints | None]:
        """Call *provider* and validate its JSON plan; raises on any LLM/format error."""

        raw = provider.generate(
            self._llm_prompt(query), system=_LLM_SYSTEM_PROMPT, json_mode=True, temperature=0.0
        )
        parsed = extract_json_object(raw)
        raw_subtasks = parsed.get("subtasks")
        if not isinstance(raw_subtasks, list) or not raw_subtasks:
            raise LLMResponseError("LLM planner response must include a non-empty 'subtasks' list")
        if len(raw_subtasks) > 12:
            raise LLMResponseError(
                f"LLM planner returned {len(raw_subtasks)} sub-tasks (maximum is 12)"
            )
        subtasks: list[SubTask] = []
        for index, item in enumerate(raw_subtasks):
            if isinstance(item, str):
                description = item.strip()
                action = ""
                obj = ""
            elif isinstance(item, Mapping):
                raw_description = item.get("description")
                if not isinstance(raw_description, str) or not raw_description.strip():
                    raise LLMResponseError(
                        f"LLM sub-task at index {index} is missing a non-empty description"
                    )
                description = raw_description.strip()
                raw_action = item.get("action", "")
                action = raw_action.strip().lower() if isinstance(raw_action, str) else ""
                raw_obj = item.get("object", item.get("obj", ""))
                obj = raw_obj.strip() if isinstance(raw_obj, str) else ""
            else:
                raise LLMResponseError(f"LLM sub-task at index {index} must be an object or string")
            if not description:
                raise LLMResponseError(f"LLM sub-task at index {index} is empty")
            if not action:
                words = description.split()
                action = words[0].lower() if words and words[0].isalpha() else "process"
            if not obj:
                obj = " ".join(description.split()[1:])
            subtasks.append(
                SubTask(
                    id=f"st-{index + 1}",
                    description=description,
                    action=action,
                    obj=obj,
                    order=index,
                )
            )

        constraints_out: AspectConstraints | None = None
        raw_constraints = parsed.get("constraints")
        if raw_constraints is not None:
            if not isinstance(raw_constraints, Mapping):
                raise LLMResponseError("LLM planner 'constraints' must be a JSON object")
            try:
                constraints_out = AspectConstraints.model_validate(dict(raw_constraints))
            except ValidationError as exc:
                raise LLMResponseError(f"LLM planner constraints are invalid: {exc}") from exc
        return subtasks, constraints_out

    def _merge_llm_constraints(
        self, parsed: AspectConstraints, llm_constraints: AspectConstraints | None
    ) -> AspectConstraints:
        if llm_constraints is None:
            return parsed
        meaningful = {
            key: value
            for key, value in llm_constraints.model_dump(exclude_unset=True).items()
            if value not in (None, False, [], "")
        }
        if not meaningful:
            return parsed
        return parsed.merged_with(AspectConstraints.model_validate(meaningful))

    async def plan_intent(self, query: str) -> IntentPlan:
        """Decompose *query* into an ordered sub-task list plus parsed constraints."""

        if not query or not query.strip():
            raise ValueError("query must be a non-empty natural-language request")
        parsed_constraints = self.aspect_agent.extract_constraints(query)
        subtasks = deterministic_subtasks(query)
        planner_mode = "deterministic"
        notes: list[str] = []
        llm_constraints: AspectConstraints | None = None

        resolution = self.llm_resolution
        if resolution is not None and resolution.provider is not None:
            try:
                subtasks, llm_constraints = await asyncio.to_thread(
                    self._plan_with_llm, query, resolution.provider
                )
                planner_mode = resolution.mode
            except (
                LLMProviderError,
                LLMResponseError,
                ValidationError,
                ValueError,
                TypeError,
            ) as exc:
                can_fallback = (
                    self.settings.llm_provider != "openai_compatible"
                    and self.settings.allow_deterministic_fallback
                )
                if not can_fallback:
                    if isinstance(exc, LLMProviderError):
                        raise
                    raise LLMResponseError(
                        f"LLM planner ({resolution.mode}) returned an unusable plan: {exc}",
                        details={"provider": resolution.mode},
                    ) from exc
                detail = f"LLM planner ({resolution.mode}) failed: {type(exc).__name__}: {exc}; using deterministic planner."
                logger.warning(detail)
                notes.append(detail)
                subtasks = deterministic_subtasks(query)
                planner_mode = "deterministic"
                llm_constraints = None

        constraints = self._merge_llm_constraints(parsed_constraints, llm_constraints)
        return IntentPlan(
            query=query,
            subtasks=subtasks,
            constraints=constraints,
            planner_mode=planner_mode,
            notes=notes,
        )

    async def extract_business_intent(self, query: str) -> IntentExtractionResult:
        """Extract an auditable BIM draft and stop for clarification or approval."""

        intent_plan = await self.plan_intent(query)
        return extract_business_intent(query, intent_plan=intent_plan)

    # ------------------------------------------------------------------
    # Discovery / composition / execution
    # ------------------------------------------------------------------
    def _validate_top_k(self, top_k: int | None) -> int:
        resolved = self.settings.default_top_k if top_k is None else int(top_k)
        if resolved < 1 or resolved > 20:
            raise ValueError(f"top_k must be within [1, 20] (got {resolved})")
        return resolved

    async def discover(
        self,
        query: str,
        *,
        top_k: int | None = None,
        constraints: AspectConstraints | None = None,
        ranking_policy: str = "weighted",
    ) -> DiscoveryResult:
        """Decompose *query* and retrieve top-k candidates per sub-task across registries."""

        await self.startup()
        self._require_ready()
        assert self.registry_agent is not None
        limit = self._validate_top_k(top_k)
        intent = await self.plan_intent(query)
        effective_constraints = self.aspect_agent.merge_constraints(intent.constraints, constraints)

        async def _search(subtask: SubTask) -> SubtaskCandidates:
            assert self.registry_agent is not None
            candidates, rejections = await self.registry_agent.search(
                subtask.description,
                top_k=limit,
                constraints=effective_constraints,
                matched_subtask_id=subtask.id,
                ranking_policy=ranking_policy,
            )
            return SubtaskCandidates(
                subtask=subtask,
                candidates=candidates,
                rejections=rejections,
                tradeoffs=explain_alternatives(candidates, rejections).model_dump(mode="json"),
            )

        results = list(await asyncio.gather(*(_search(subtask) for subtask in intent.subtasks)))
        return DiscoveryResult(
            query=query,
            planner_mode=intent.planner_mode,
            constraints=effective_constraints,
            subtasks=intent.subtasks,
            results=results,
        )

    async def compose(
        self,
        query: str,
        *,
        top_k: int | None = None,
        constraints: AspectConstraints | None = None,
        caller_inputs: Mapping[str, Any] | None = None,
    ) -> CompositionPlan:
        """Run discovery then synthesize the best feasible composition plan."""

        await self.startup()
        self._require_ready()
        assert self.composer_agent is not None
        discovery = await self.discover(query, top_k=top_k, constraints=constraints)
        candidate_map = {entry.subtask.id: entry.candidates for entry in discovery.results}
        return self.composer_agent.compose(
            query=query,
            subtasks=discovery.subtasks,
            candidates=candidate_map,
            constraints=discovery.constraints,
            caller_inputs=caller_inputs,
            planner_mode=discovery.planner_mode,
        )

    async def execute(
        self,
        plan: CompositionPlan,
        *,
        inputs: Mapping[str, Any] | None = None,
        dry_run: bool = True,
        resume: bool = False,
        approvals: Mapping[str, bool] | None = None,
    ) -> ExecutionResult:
        """Execute *plan* with deterministic dry-run or real HTTP calls."""

        await self.startup()
        self._require_ready()
        assert self.composer_agent is not None
        return await self.composer_agent.execute(
            plan,
            inputs=inputs,
            dry_run=dry_run,
            resume=resume,
            approvals=approvals,
        )

    async def run_workflow(
        self,
        query: str,
        *,
        top_k: int | None = None,
        constraints: AspectConstraints | None = None,
        inputs: Mapping[str, Any] | None = None,
        dry_run: bool = True,
        resume: bool = False,
        approvals: Mapping[str, bool] | None = None,
    ) -> ExecuteResponse:
        """One-shot compose + execute pipeline."""

        plan = await self.compose(query, top_k=top_k, constraints=constraints, caller_inputs=inputs)
        execution = await self.execute(
            plan,
            inputs=inputs,
            dry_run=dry_run,
            resume=resume,
            approvals=approvals,
        )
        return ExecuteResponse(plan=plan, execution=execution)

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    async def health_status(self) -> HealthStatus:
        """Return a secret-free health snapshot (starts the runtime if needed)."""

        await self.startup()
        self._require_ready()
        assert self.registry_agent is not None
        assert self.llm_resolution is not None and self.embedding_resolution is not None
        assert self.vector_store is not None and self.wordnet is not None

        degraded = self.llm_resolution.fallback_used or self.embedding_resolution.fallback_used
        counts = self.registry_agent.collection_counts()
        return HealthStatus(
            status="degraded" if degraded else "ok",
            app=self.settings.app_name,
            version=self.settings.app_version,
            registries=self.registry_agent.registry_infos(),
            llm=self.llm_resolution.info(),
            embedding=self.embedding_resolution.info(),
            vector_store={
                "mode": self.vector_store.mode,
                "collections": counts,
                "services_indexed": self.registry_agent.total_services(),
            },
            wordnet={
                "provider": "nltk-wordnet",
                "metric": self.wordnet.metric,
                "floor": self.wordnet.floor,
                "data_dir": str(self.settings.nltk_data_dir),
                "available": True,
            },
            services_indexed=self.registry_agent.total_services(),
        )

    async def list_registries(self) -> list[RegistryInfo]:
        """List loaded disjoint registries and their service ids."""

        await self.startup()
        self._require_ready()
        assert self.registry_agent is not None
        return self.registry_agent.registry_infos()

    async def system_info(self) -> dict[str, Any]:
        """Extended secret-free runtime info for the MCP ``get_system_info`` tool."""

        health = await self.health_status()
        info = health.model_dump(mode="json")
        info["config"] = self.settings.public_summary()
        return info
