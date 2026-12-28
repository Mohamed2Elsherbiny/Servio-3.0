import httpx
from servio.core.models import AspectConstraints, FusionWeights
from servio.discovery.intent import extract_business_intent
from servio.discovery.tradeoffs import explain_alternatives
from servio.retrieval.hybrid_ranker import HybridRanker
from servio.retrieval.wordnet_scorer import WordNetScorer


def test_bim_extraction_produces_objectives_constraints_and_clarifications():
    result = extract_business_intent(
        "Build a GDPR customer-support platform that must remain in the EU "
        "and escalate sensitive cases to a human"
    )
    intent = result.intent
    assert intent.schema_version == "3.0"
    assert intent.natural_language.startswith("Build")
    assert intent.objectives
    assert {constraint.type for constraint in intent.constraints} >= {"privacy", "residency"}
    assert result.approval_status == "pending"
    assert intent.clarification_status in {"needs_clarification", "complete"}


def test_bim_extraction_detects_local_cloud_conflict_for_clarification():
    result = extract_business_intent(
        "Process this customer request locally while using an external cloud translation service"
    )
    assert result.unresolved
    assert any("precedence" in question for question in result.unresolved)
    assert result.approved().approval_status == "approved"


def test_bim_approval_is_explicit_and_round_trips():
    draft = extract_business_intent("Retrieve policies and generate a customer response")
    approved = draft.approved()
    assert approved.intent.clarification_status == "approved"
    assert approved.intent.approval_required is True
    assert approved.approved().approval_status == "approved"


def test_hard_rejections_are_excluded_and_tradeoffs_are_side_by_side(make_record):
    wordnet = WordNetScorer(metric="wup", floor=0.45)
    ranker = HybridRanker(wordnet=wordnet, weights=FusionWeights(alpha=0.55, beta=0.25, gamma=0.20))
    gdpr = make_record(
        service_id="gdpr-classifier",
        search_text="Classify customer support requests",
        compliance=("gdpr",),
    )
    external = make_record(
        service_id="external-classifier",
        search_text="Classify customer support requests in the cloud",
        compliance=("soc2",),
    )
    ranked, rejected = ranker.rank_with_rejections(
        "classify support requests",
        [external, gdpr],
        {"external-classifier": 0.99, "gdpr-classifier": 0.40},
        AspectConstraints(required_compliance=["gdpr"]),
        top_k=3,
    )
    tradeoffs = explain_alternatives(ranked, rejected)
    assert [item.service_id for item in ranked] == ["gdpr-classifier"]
    assert tradeoffs.rejected_explanation
    assert tradeoffs.rejected[0].service_id == "external-classifier"
    assert tradeoffs.alternatives[0].service_id == "gdpr-classifier"


def test_weighted_and_pareto_policies_remain_hard_filtered(make_record):
    wordnet = WordNetScorer(metric="wup", floor=0.45)
    ranker = HybridRanker(wordnet=wordnet, weights=FusionWeights(alpha=0.5, beta=0.3, gamma=0.2))
    eligible = make_record(
        service_id="eligible", search_text="retrieve policies", compliance=("gdpr",)
    )
    ineligible = make_record(
        service_id="ineligible", search_text="retrieve policies", compliance=("soc2",)
    )
    constraints = AspectConstraints(required_compliance=["gdpr"])
    for policy in ("weighted", "pareto"):
        ranked, rejected = ranker.rank_with_rejections(
            "retrieve policies",
            [ineligible, eligible],
            {"ineligible": 1.0, "eligible": 0.5},
            constraints,
            top_k=2,
            policy=policy,
        )
        assert [candidate.service_id for candidate in ranked] == ["eligible"]
        assert [item.service_id for item in rejected] == ["ineligible"]


async def test_stage02_intent_endpoints_extract_and_approve(settings):
    from servio.api.main import create_app

    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://servio.test") as client:
            extracted = await client.post(
                "/v1/intent/extract",
                json={"query": "Retrieve policies under GDPR and generate a response", "top_k": 3},
            )
            assert extracted.status_code == 200
            draft = extracted.json()
            assert draft["intent"]["schema_version"] == "3.0"
            assert draft["intent"]["clarification_status"] in {"needs_clarification", "complete"}

            approved = await client.post("/v1/intent/approve", json=draft["intent"])
            assert approved.status_code == 200
            assert approved.json()["approval_status"] == "approved"
            assert approved.json()["intent"]["clarification_status"] == "approved"
    finally:
        await app.state.runtime.close()
