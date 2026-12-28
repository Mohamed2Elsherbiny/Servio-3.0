"""Deterministic execution policy classification and approval gates."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict
from servio.core.exceptions import HumanApprovalRequiredError, PolicyProhibitedError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from servio.core.models import CompositionPlan, PlanNode

ActionPolicy = Literal[
    "automatic",
    "approval_required",
    "policy_prohibited",
    "human_escalation",
    "retry_fallback",
]


class PolicyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classification: ActionPolicy
    allowed: bool
    reason: str
    approval_gate_id: str | None = None


def evaluate_node_policy(
    plan: CompositionPlan,
    node: PlanNode,
    *,
    approvals: Mapping[str, bool] | None = None,
) -> PolicyDecision:
    """Evaluate one node without consulting LLM or network state."""

    classification = node.action_policy
    for gate in plan.approval_gates:
        if gate.target_node_id == node.id:
            status = (
                "approved"
                if approvals is not None and approvals.get(gate.gate_id) is True
                else gate.status
            )
            if gate.status == "rejected" or status == "rejected":
                return PolicyDecision(
                    classification="approval_required",
                    allowed=False,
                    reason=f"approval gate '{gate.gate_id}' was rejected",
                    approval_gate_id=gate.gate_id,
                )
            if status != "approved":
                return PolicyDecision(
                    classification="approval_required",
                    allowed=False,
                    reason=f"approval gate '{gate.gate_id}' is pending",
                    approval_gate_id=gate.gate_id,
                )

    if classification == "policy_prohibited":
        return PolicyDecision(
            classification=classification,
            allowed=False,
            reason=f"node '{node.id}' is classified as policy-prohibited",
        )
    if classification in {"approval_required", "human_escalation"}:
        gate = next(
            (candidate for candidate in plan.approval_gates if candidate.target_node_id == node.id),
            None,
        )
        approved = gate is not None and (
            gate.status == "approved"
            or (approvals is not None and approvals.get(gate.gate_id) is True)
        )
        if not approved:
            return PolicyDecision(
                classification=classification,
                allowed=False,
                reason=(
                    f"node '{node.id}' requires human approval"
                    if classification == "approval_required"
                    else f"node '{node.id}' requires human escalation"
                ),
                approval_gate_id=gate.gate_id if gate is not None else None,
            )
    return PolicyDecision(
        classification=classification,
        allowed=True,
        reason="policy classification permits execution",
    )


def validate_execution_policy(
    plan: CompositionPlan,
    *,
    approvals: Mapping[str, bool] | None = None,
) -> dict[str, PolicyDecision]:
    decisions: dict[str, PolicyDecision] = {}
    for node in plan.nodes:
        decision = evaluate_node_policy(plan, node, approvals=approvals)
        if not decision.allowed:
            if decision.classification == "policy_prohibited":
                raise PolicyProhibitedError(
                    decision.reason,
                    details={
                        "node_id": node.id,
                        "classification": decision.classification,
                    },
                )
            raise HumanApprovalRequiredError(
                decision.reason,
                details={
                    "node_id": node.id,
                    "approval_gate_id": decision.approval_gate_id,
                    "classification": decision.classification,
                },
            )
        decisions[node.id] = decision
    return decisions
