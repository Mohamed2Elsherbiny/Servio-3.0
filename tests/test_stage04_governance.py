import pytest

from servio.composition.executor import PlanExecutor
from servio.core.models import (
    ApprovalGate,
    CompositionPlan,
    ExecutionLevel,
    InputBinding,
)
from servio.core.exceptions import HumanApprovalRequiredError, PolicyProhibitedError
from servio.runtime.policy import evaluate_node_policy, validate_execution_policy


@pytest.fixture
def governed_plan(make_plan_node, records_by_id):
    node = make_plan_node(records_by_id["invoice-ocr"], "n1")
    node = node.model_copy(
        update={
            "bindings": [
                InputBinding(
                    target_path="content_base64",
                    kind="external",
                    required=True,
                ),
                InputBinding(
                    target_path="mime_type",
                    kind="constant",
                    value="application/pdf",
                    required=False,
                ),
            ]
        }
    )
    node = node.model_copy(update={"action_policy": "approval_required"})
    return CompositionPlan(
        plan_id="stage04-governance",
        query="Extract invoice text",
        nodes=[node],
        edges=[],
        execution_order=[ExecutionLevel(level=0, node_ids=["n1"])],
        confidence_score=1.0,
        approval_gates=[
            ApprovalGate(
                gate_id="human-review",
                target_node_id="n1",
                status="pending",
                reason="Human approval required before OCR processing",
            )
        ],
    )


def test_stage04_policy_rejects_pending_and_prohibited_actions(governed_plan):
    decision = evaluate_node_policy(governed_plan, governed_plan.nodes[0])
    assert decision.allowed is False
    assert decision.classification == "approval_required"
    assert decision.approval_gate_id == "human-review"

    with pytest.raises(HumanApprovalRequiredError) as exc:
        validate_execution_policy(governed_plan)
    assert exc.value.code == "human_approval_required"
    assert exc.value.details["approval_gate_id"] == "human-review"

    prohibited = governed_plan.model_copy(deep=True)
    prohibited.nodes[0].action_policy = "policy_prohibited"
    prohibited.approval_gates = []
    with pytest.raises(PolicyProhibitedError) as exc:
        validate_execution_policy(prohibited)
    assert exc.value.code == "policy_prohibited"


@pytest.mark.asyncio
async def test_stage04_explicit_approval_executes_with_trace(governed_plan, settings):
    executor = PlanExecutor(settings)
    with pytest.raises(HumanApprovalRequiredError):
        await executor.execute(governed_plan, dry_run=True)

    result = await executor.execute(
        governed_plan,
        dry_run=True,
        approvals={"human-review": True},
    )
    assert result.status == "completed"
    assert result.node_traces[0].policy_decision["classification"] == "approval_required"
    assert result.node_traces[0].policy_decision["allowed"] is True


@pytest.mark.asyncio
async def test_stage04_rejected_approval_is_fail_closed(governed_plan, settings):
    result_gate = governed_plan.approval_gates[0].model_copy(
        update={"status": "rejected"}
    )
    rejected = governed_plan.model_copy(
        update={"approval_gates": [result_gate]}
    )
    with pytest.raises(HumanApprovalRequiredError) as exc:
        await PlanExecutor(settings).execute(rejected, dry_run=True)
    assert "rejected" in exc.value.message
