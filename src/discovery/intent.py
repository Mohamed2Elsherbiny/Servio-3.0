"""Deterministic BIM extraction and clarification/approval workflow."""

from __future__ import annotations

import re
import uuid
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field
from servio.platform.models import (
    BusinessIntent,
    IntentConstraint,
    IntentObjective,
)

if TYPE_CHECKING:
    from servio.core.models import IntentPlan


class ClarificationAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=1)
    answer: str = Field(min_length=1)


class IntentExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: BusinessIntent
    unresolved: list[str] = Field(default_factory=list)
    approval_status: Literal["pending", "approved", "rejected"] = "pending"

    def approved(self) -> IntentExtractionResult:
        intent = self.intent.model_copy(deep=True)
        intent.clarification_status = "approved"
        intent.approval_required = True
        return IntentExtractionResult(intent=intent, unresolved=[], approval_status="approved")


_ACTION_RE = re.compile(
    r"\b(classify|classif(?:y|ication)|retrieve|retrieval|generate|escalate|"
    r"extract|validate|summarize|summarise|send|dispatch|archive|store|process|search)\b",
    re.IGNORECASE,
)
_RESIDENCY_RE = re.compile(
    r"\b(?:data\s+)?(?:must\s+)?remain\s+(?:in|within)\s+([A-Z]{2}|[A-Za-z][A-Za-z -]+)\b",
    re.IGNORECASE,
)
_EU_RE = re.compile(r"\b(?:EU|Europe|European Union)\b", re.IGNORECASE)
_LOCAL_RE = re.compile(
    r"\b(?:local(?:ly)?|on[- ]prem(?:ises)?|self[- ]hosted)(?:\s+(?:only|processing))?\b",
    re.IGNORECASE,
)
_EXTERNAL_RE = re.compile(r"\b(?:cloud|external|third[- ]party)\b", re.IGNORECASE)
_GDPR_RE = re.compile(r"\bgdpr\b", re.IGNORECASE)


def extract_business_intent(
    query: str, intent_plan: IntentPlan | None = None
) -> IntentExtractionResult:
    """Convert a natural-language query to an auditable BIM draft."""

    text = (query or "").strip()
    if not text:
        raise ValueError("intent query must not be empty")

    objectives: list[IntentObjective] = []
    if intent_plan is not None:
        for subtask in intent_plan.subtasks:
            objectives.append(
                IntentObjective(
                    id=subtask.id,
                    description=subtask.description,
                    outcome=subtask.obj or subtask.description,
                    priority="required",
                )
            )
    else:
        clauses = [
            part.strip(" ,.;")
            for part in re.split(r"\b(?:then|and)\b|[,;]", text, flags=re.IGNORECASE)
        ]
        actions = [clause for clause in clauses if _ACTION_RE.search(clause)]
        if not actions:
            actions = [text]
        objectives = [
            IntentObjective(
                id=f"objective-{index + 1}",
                description=clause,
                outcome=clause,
                priority="required",
            )
            for index, clause in enumerate(actions)
        ]

    constraints: list[IntentConstraint] = []
    if intent_plan is not None:
        if intent_plan.constraints.required_compliance:
            constraints.append(
                IntentConstraint(
                    key="required_compliance",
                    value=intent_plan.constraints.required_compliance,
                    type="privacy",
                    hard=True,
                    rationale="Compliance requirement extracted from the intent plan.",
                )
            )
        if intent_plan.constraints.allowed_data_residency is not None:
            constraints.append(
                IntentConstraint(
                    key="allowed_data_residency",
                    value=intent_plan.constraints.allowed_data_residency,
                    type="residency",
                    hard=True,
                    rationale="Residency requirement extracted from the intent plan.",
                )
            )
    if _GDPR_RE.search(text):
        constraints.append(
            IntentConstraint(
                key="required_compliance",
                value=["gdpr"],
                type="privacy",
                hard=True,
                rationale="GDPR was explicitly required in the business intent.",
            )
        )
    residency_match = _RESIDENCY_RE.search(text)
    if residency_match:
        residency = residency_match.group(1).strip()
        constraints.append(
            IntentConstraint(
                key="allowed_data_residency",
                value=[residency.upper() if len(residency) == 2 else residency],
                type="residency",
                hard=True,
            )
        )
    elif _EU_RE.search(text):
        constraints.append(
            IntentConstraint(
                key="allowed_data_residency",
                value=["EU"],
                type="residency",
                hard=True,
            )
        )
    if _LOCAL_RE.search(text):
        constraints.append(
            IntentConstraint(
                key="privacy_mode",
                value="local",
                type="privacy",
                hard=True,
                rationale="Local processing was explicitly requested.",
            )
        )

    unresolved: list[str] = []
    if len(text.split()) < 4:
        unresolved.append(
            "What business outcome and expected response should this platform produce?"
        )
    if not objectives:
        unresolved.append("Which capabilities must be included?")
    if _LOCAL_RE.search(text) and _EXTERNAL_RE.search(text):
        unresolved.append(
            "Local-only processing conflicts with external/cloud processing. Which should take precedence?"
        )

    intent = BusinessIntent(
        intent_id=f"intent_{uuid.uuid4().hex[:12]}",
        natural_language=text,
        objectives=objectives,
        constraints=constraints,
        expected_outputs=[],
        clarification_status="needs_clarification" if unresolved else "complete",
        clarification_questions=unresolved,
        approval_required=bool(constraints),
    )
    return IntentExtractionResult(
        intent=intent,
        unresolved=unresolved,
        approval_status="pending",
    )
