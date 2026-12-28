"""Composer sub-agent: turns ranked candidates into an executable plan and runs it.

This is a thin, typed facade over :class:`~servio.composition.graph_builder.CompositionEngine`
and :class:`~servio.composition.executor.PlanExecutor`. Keeping the orchestration layer
behind this agent means the MCP orchestrator and the FastAPI layer share one composition
policy and one execution path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from servio.composition.executor import PlanExecutor
from servio.composition.graph_builder import CompositionEngine

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from servio.composition.schema_matcher import SchemaMatcher
    from servio.core.config import Settings
    from servio.core.models import (
        AspectConstraints,
        CompositionPlan,
        ExecutionResult,
        ScoredCandidate,
        SubTask,
    )


class ComposerAgent:
    """Synthesizes and executes :class:`CompositionPlan` DAGs."""

    def __init__(self, *, settings: Settings, matcher: SchemaMatcher) -> None:
        self.settings = settings
        self.matcher = matcher
        self.engine = CompositionEngine(settings=settings, matcher=matcher)
        self.executor = PlanExecutor(settings=settings)

    def compose(
        self,
        *,
        query: str,
        subtasks: Sequence[SubTask],
        candidates: Mapping[str, Sequence[ScoredCandidate]],
        constraints: AspectConstraints | None = None,
        caller_inputs: Mapping[str, object] | None = None,
        planner_mode: str = "deterministic",
    ) -> CompositionPlan:
        """Search candidate combinations and return the highest-confidence feasible plan.

        Propagates the composition layer's typed errors (``NoFeasiblePlanError``,
        ``CompositionSearchError``) unchanged.
        """

        return self.engine.compose(
            query=query,
            subtasks=subtasks,
            candidates=candidates,
            constraints=constraints,
            caller_inputs=caller_inputs,
            planner_mode=planner_mode,
        )

    async def execute(
        self,
        plan: CompositionPlan,
        *,
        inputs: Mapping[str, object] | None = None,
        dry_run: bool = True,
        resume: bool = False,
        approvals: Mapping[str, bool] | None = None,
    ) -> ExecutionResult:
        """Execute *plan* (deterministic dry-run or real HTTP) and return the trace."""

        return await self.executor.execute(
            plan,
            inputs=inputs,
            dry_run=dry_run,
            resume=resume,
            approvals=approvals,
        )
