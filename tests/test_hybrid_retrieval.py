"""Tests for the hybrid retrieval pipeline: aspect parsing, WordNet, Qdrant index and fusion."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from servio.core.exceptions import (
    AspectParseError,
    AspectSpecMismatchError,
    AspectValidationError,
    IndexingError,
)
from servio.core.llm_adapter import HashingEmbeddingProvider
from servio.core.models import (
    AspectConstraints,
    AuthenticationType,
    DataFormat,
    FusionWeights,
    LatencyTier,
)
from servio.retrieval.aspect_parser import (
    evaluate_constraints,
    load_aspect_schema,
    load_aspect_spec,
    parse_aspect_xml,
)
from servio.retrieval.hybrid_ranker import HybridRanker, fuse_scores
from servio.retrieval.vector_store import MultiRegistryVectorIndex, QdrantVectorStore
from servio.retrieval.wordnet_scorer import WordNetScorer

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(scope="module")
def wordnet() -> WordNetScorer:
    """Shared Wu-Palmer WordNet scorer using the configured default corpus."""

    return WordNetScorer(metric="wup", floor=0.45)


# ---------------------------------------------------------------------------
# Aspect XML parsing & XSD validation
# ---------------------------------------------------------------------------
def test_all_sample_aspect_specs_validate(settings, repo_root: Path) -> None:
    files = sorted((repo_root / "specs" / "sample_services").glob("*/*/aspects.xml"))
    assert len(files) == 8, "expected 8 sample services across the two registries"
    specs = {}
    for path in files:
        service_id = path.parent.name
        aspect = load_aspect_spec(
            path, xsd_path=settings.aspect_schema_path, expected_service_id=service_id
        )
        specs[service_id] = aspect

    ocr = specs["invoice-ocr"]
    assert ocr.service_id == "invoice-ocr"
    assert ocr.schema_version == "2.0"
    assert ocr.authentication == AuthenticationType.OAUTH2
    assert ocr.data_format == DataFormat.JSON
    assert ocr.idempotency is False
    assert ocr.rate_limit == 120
    assert ocr.rate_limit_burst == 20
    assert ocr.latency_tier == LatencyTier.LOW
    assert ocr.p95_latency_ms == 400
    assert ocr.compliance == ["gdpr"]

    legacy = specs["legacy-erp-bridge"]
    assert legacy.authentication == AuthenticationType.JWT
    assert legacy.data_format == DataFormat.XML
    assert legacy.rate_limit == 30
    assert legacy.latency_tier == LatencyTier.HIGH
    assert legacy.compliance == ["pci_dss", "soc2"]

    sms = specs["legacy-sms-gateway"]
    assert sms.compliance == ["soc2"]


def test_aspect_xml_malformed_raises_parse_error(settings) -> None:
    with pytest.raises(AspectParseError) as excinfo:
        parse_aspect_xml("<aspects serviceId='x'", xsd_path=settings.aspect_schema_path)
    assert excinfo.value.code == "aspect_parse_error"
    assert "not well-formed" in str(excinfo.value)

    with pytest.raises(AspectParseError):
        parse_aspect_xml("   ", xsd_path=settings.aspect_schema_path)


def test_aspect_xml_xsd_violations_raise_validation_error(settings, repo_root: Path) -> None:
    valid = (
        repo_root / "specs" / "sample_services" / "finance" / "invoice-ocr" / "aspects.xml"
    ).read_text()
    xsd = settings.aspect_schema_path

    # Invalid enum value.
    with pytest.raises(AspectValidationError) as excinfo:
        parse_aspect_xml(valid.replace('type="oauth2"', 'type="magic"'), xsd_path=xsd)
    assert "failed XSD validation" in str(excinfo.value)
    assert excinfo.value.details["errors"]

    # Wrong element order (XSD sequence is strict).
    reordered = valid.replace('  <authentication type="oauth2"/>\n', "").replace(
        '  <dataFormat primary="json"/>',
        '  <dataFormat primary="json"/>\n  <authentication type="oauth2"/>',
    )
    with pytest.raises(AspectValidationError):
        parse_aspect_xml(reordered, xsd_path=xsd)

    # Unknown extension element.
    with pytest.raises(AspectValidationError):
        parse_aspect_xml(
            valid.replace("</aspects>", "  <custom>nope</custom>\n</aspects>"), xsd_path=xsd
        )

    # Missing required element.
    with pytest.raises(AspectValidationError):
        parse_aspect_xml(
            valid.replace('  <rateLimit requestsPerMinute="120" burst="20"/>\n', ""), xsd_path=xsd
        )

    # Invalid attribute value.
    with pytest.raises(AspectValidationError):
        parse_aspect_xml(
            valid.replace('requestsPerMinute="120"', 'requestsPerMinute="zero"'), xsd_path=xsd
        )


def test_aspect_xml_service_id_mismatch_raises(settings, repo_root: Path) -> None:
    path = repo_root / "specs" / "sample_services" / "finance" / "invoice-ocr" / "aspects.xml"
    with pytest.raises(AspectSpecMismatchError) as excinfo:
        load_aspect_spec(
            path, xsd_path=settings.aspect_schema_path, expected_service_id="tax-id-validator"
        )
    assert excinfo.value.details["actual_service_id"] == "invoice-ocr"


def test_missing_schema_file_raises_validation_error(tmp_path: Path) -> None:
    with pytest.raises(AspectValidationError) as excinfo:
        load_aspect_schema(tmp_path / "missing.xsd")
    assert "not found" in str(excinfo.value)


# ---------------------------------------------------------------------------
# WordNet lexical scorer
# ---------------------------------------------------------------------------
def test_wordnet_synonyms_beat_unrelated_text(wordnet: WordNetScorer) -> None:
    synonym_score = wordnet.score("validate tax ID", "Verify a tax ID or VAT registration number")
    unrelated_score = wordnet.score(
        "validate tax ID", "Send an SMS alert through the telecom gateway using XML payloads"
    )
    assert synonym_score > 0.8
    assert unrelated_score < 0.2
    assert 0.0 <= synonym_score <= 1.0

    dispatch_score = wordnet.score("send an alert", "Dispatch a notification to a recipient")
    assert dispatch_score > 0.75


def test_wordnet_score_is_query_coverage(wordnet: WordNetScorer) -> None:
    assert wordnet.score("validate tax id", "validate tax id") == 1.0
    partial = wordnet.score("validate zzzz qqqq", "validate tax id")
    # "validate" matches exactly (1.0); the nonce tokens have no lexical link to the document.
    assert 0.3 <= partial < 0.4


def test_wordnet_detailed_matches_expose_methods(wordnet: WordNetScorer) -> None:
    detail = wordnet.score_detailed(
        "validate tax ID", "Verify the VAT registration number and tax identifier"
    )
    by_term = {match.query_term: match for match in detail.matches}
    assert by_term["validate"].matched_term == "verify"
    assert by_term["validate"].method == "wordnet_wup"
    assert by_term["validate"].similarity == pytest.approx(0.6667, abs=0.01)
    assert by_term["tax"].similarity == 1.0
    assert by_term["tax"].method in {"exact", "lemmatized"}
    assert by_term["id"].matched_term == "number"
    assert by_term["id"].method == "wordnet_wup"
    assert detail.score == pytest.approx((0.6667 + 1.0 + 0.875) / 3, abs=0.002)

    # Derivational variant: WordNet does not link summary (noun) to summarize (verb);
    # the Porter-stem fallback does (summar / summari).
    morph = wordnet.score_detailed(
        "summarize invoice", "Condense the invoice into a concise summary"
    )
    morph_terms = {match.query_term: match for match in morph.matches}
    assert morph_terms["summarize"].matched_term == "summary"
    assert morph_terms["summarize"].method == "morphological"
    assert 0.0 < morph_terms["summarize"].similarity <= 0.6
    assert morph_terms["invoice"].similarity == 1.0
    assert morph.score > 0.7


def test_wordnet_low_similarity_noise_is_filtered(wordnet: WordNetScorer) -> None:
    # Wu-Palmer between "validate" and "condense" is ~0.33, below the 0.45 floor, and the
    # words are not morphologically similar, so this must contribute zero.
    detail = wordnet.score_detailed("validate", "condense text into a brief")
    assert detail.score == 0.0
    assert detail.matches[0].method == "none"


def test_wordnet_path_metric_supported() -> None:
    path_scorer = WordNetScorer(metric="path", floor=0.2)
    assert 0.0 < path_scorer.score("send an alert", "dispatch a notification") <= 1.0
    with pytest.raises(ValueError):
        WordNetScorer(metric="jaccard")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Hashing embedder & Qdrant vector store
# ---------------------------------------------------------------------------
def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_hashing_embedder_is_deterministic_normalised_and_lexical() -> None:
    provider = HashingEmbeddingProvider(256)
    assert provider.name == "hashing-v1:256"
    assert provider.dimension == 256
    vector = provider.embed_query("validate tax id")
    assert len(vector) == 256
    assert sum(value * value for value in vector) == pytest.approx(1.0)
    assert vector == provider.embed_query("validate tax id")
    assert provider.embed_query("validate tax id") != provider.embed_query("send sms alert")
    assert provider.embed_documents([]) == []

    related = _cosine(vector, provider.embed_query("validate tax id number"))
    unrelated = _cosine(vector, provider.embed_query("send sms alert via gateway"))
    assert related > 0.5
    assert related > unrelated
    # Non-empty embedding even for empty input (zero vectors break cosine collections).
    empty = provider.embed_query("")
    assert len(empty) == 256
    assert sum(value * value for value in empty) == pytest.approx(1.0)


def test_vector_index_is_disjoint_per_registry(settings, make_record) -> None:
    store = QdrantVectorStore(mode="memory")
    embedder = HashingEmbeddingProvider(128)
    index = MultiRegistryVectorIndex(store, collection_prefix="test_services")

    finance_records = [
        make_record(
            service_id="invoice-ocr",
            registry="finance",
            search_text="Extract text from an uploaded invoice document using optical character recognition",
        ),
        make_record(
            service_id="tax-id-validator",
            registry="finance",
            search_text="Verify a tax identifier or VAT registration number",
        ),
    ]
    engagement_records = [
        make_record(
            service_id="text-summarizer",
            registry="engagement",
            search_text="Condense text into a concise summary brief",
        ),
        make_record(
            service_id="alert-dispatcher",
            registry="engagement",
            search_text="Dispatch an alert notification to a recipient over email or SMS",
        ),
    ]

    finance_collection = index.index_registry("finance", finance_records, embedder)
    engagement_collection = index.index_registry("engagement", engagement_records, embedder)
    assert finance_collection != engagement_collection
    assert "finance" in finance_collection and "engagement" in engagement_collection
    assert index.count(finance_collection) == 2
    assert index.count(engagement_collection) == 2

    hits = index.search(
        finance_collection, embedder.embed_query("verify vat registration number"), top_k=5
    )
    assert [hit.service_id for hit in hits][0] == "tax-id-validator"
    assert {hit.service_id for hit in hits} == {"invoice-ocr", "tax-id-validator"}
    assert all(0.0 <= hit.score <= 1.0 for hit in hits)
    assert hits == sorted(hits, key=lambda hit: (-hit.score, hit.service_id))

    hits = index.search(
        finance_collection, embedder.embed_query("uploaded invoice OCR text"), top_k=1
    )
    assert hits[0].service_id == "invoice-ocr"

    # Wrong registry for a record is rejected before touching Qdrant.
    with pytest.raises(IndexingError):
        index.index_registry("finance", engagement_records, embedder)
    with pytest.raises(IndexingError):
        store.upsert_services(
            finance_collection, [finance_records[0], engagement_records[0]], [[0.0] * 128] * 2
        )
    with pytest.raises(IndexingError):
        store.search("does_not_exist", [0.0] * 128, 3)
    store.close()


def test_vector_store_dimension_and_configuration_validation() -> None:
    store = QdrantVectorStore(mode="memory")
    store.ensure_collection("dim_test", 8)
    store.ensure_collection("dim_test", 8)  # idempotent
    with pytest.raises(IndexingError) as excinfo:
        store.ensure_collection("dim_test", 16)
    assert "dimension" in str(excinfo.value)
    assert store.count("dim_test") == 0
    store.delete_collection("dim_test")
    store.delete_collection("dim_test")  # deleting a missing collection is a no-op
    with pytest.raises(IndexingError):
        store.count("dim_test")
    store.close()

    with pytest.raises(IndexingError):
        QdrantVectorStore(mode="server", url=None)
    with pytest.raises(IndexingError):
        QdrantVectorStore(mode="path", path=None)
    with pytest.raises(IndexingError):
        QdrantVectorStore(mode="bogus")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Hybrid ranker
# ---------------------------------------------------------------------------
def test_fusion_formula_and_weights_validation() -> None:
    weights = FusionWeights(alpha=0.55, beta=0.25, gamma=0.20)
    assert fuse_scores(1.0, 1.0, 1.0, weights) == 1.0
    assert fuse_scores(0.0, 0.0, 0.0, weights) == 0.0
    assert fuse_scores(0.8, 0.4, 1.0, weights) == pytest.approx(
        0.55 * 0.8 + 0.25 * 0.4 + 0.20 * 1.0
    )
    assert fuse_scores(2.0, -1.0, 5.0, weights) == pytest.approx(0.55 + 0.0 + 0.20)
    with pytest.raises(ValueError):
        FusionWeights(alpha=0.5, beta=0.2, gamma=0.2)
    with pytest.raises(ValueError):
        FusionWeights(alpha=-0.5, beta=1.0, gamma=0.5)


def test_score_candidate_breakdown_is_consistent(
    settings, make_record, wordnet: WordNetScorer
) -> None:
    weights = FusionWeights(alpha=0.5, beta=0.3, gamma=0.2)
    ranker = HybridRanker(wordnet=wordnet, weights=weights)
    record = make_record(
        service_id="tax-id-validator",
        search_text="Verify a tax identifier or VAT registration number",
        compliance=("gdpr",),
    )
    constraints = AspectConstraints(required_compliance=["gdpr"])
    candidate = ranker.score_candidate(
        "validate tax ID",
        record,
        vector_score=0.8,
        constraints=constraints,
        matched_subtask_id="st-2",
    )
    breakdown = candidate.score
    assert candidate.matched_subtask_id == "st-2"
    assert breakdown.vector_score == 0.8
    assert breakdown.wordnet_score == pytest.approx(0.8472, abs=0.001)
    assert breakdown.aspect_score == 1.0
    assert breakdown.weights == weights
    assert breakdown.eligible is True
    assert breakdown.hard_failures == []
    expected = 0.5 * 0.8 + 0.3 * breakdown.wordnet_score + 0.2 * 1.0
    assert breakdown.final_score == pytest.approx(expected, abs=1e-6)
    assert "vector=0.800*0.50" in breakdown.justification
    assert "vector=" in breakdown.justification


def test_hard_constraint_makes_candidate_rejected_before_ranking(
    settings, make_record, wordnet
) -> None:
    weights = FusionWeights(alpha=0.55, beta=0.25, gamma=0.20)
    ranker = HybridRanker(wordnet=wordnet, weights=weights)
    legacy = make_record(
        service_id="legacy-sms-gateway",
        search_text="Send an SMS alert message through the legacy SMS gateway",
        auth="jwt",
        data_format="xml",
        compliance=("soc2",),
        rate_limit=20,
        latency_tier="high",
    )
    modern = make_record(
        service_id="alert-dispatcher",
        search_text="Dispatch an alert notification over email or SMS",
        compliance=("gdpr",),
    )
    constraints = AspectConstraints(required_compliance=["gdpr"])

    ranked, rejections = ranker.rank_with_rejections(
        "send an SMS alert",
        [legacy, modern],
        {"legacy-sms-gateway": 0.95, "alert-dispatcher": 0.40},
        constraints,
        top_k=2,
        matched_subtask_id="st-3",
    )
    # Despite a much higher vector score, the ineligible service is never ranked.
    assert [candidate.service_id for candidate in ranked] == ["alert-dispatcher"]
    top = ranked[0]
    assert top.score.eligible is True
    assert len(rejections) == 1
    assert rejections[0].service_id == "legacy-sms-gateway"
    assert rejections[0].provenance.policy_id == "servio-p2-aspect-hybrid"

    # top_k=1 returns only eligible candidates when at least one exists.
    only_top = ranker.rank(
        "send an SMS alert",
        [legacy, modern],
        {"legacy-sms-gateway": 0.95, "alert-dispatcher": 0.40},
        constraints,
        top_k=1,
    )
    assert [candidate.service_id for candidate in only_top] == ["alert-dispatcher"]


def test_soft_constraints_reduce_score_but_keep_eligibility(settings, make_record, wordnet) -> None:
    weights = FusionWeights(alpha=0.55, beta=0.25, gamma=0.20)
    ranker = HybridRanker(wordnet=wordnet, weights=weights)
    record = make_record(
        service_id="json-service",
        data_format="json",
        idempotency=False,
        auth="oauth2",
        compliance=("gdpr",),
    )
    constraints = AspectConstraints(
        preferred_data_format=DataFormat.JSON,
        require_idempotency=True,
        allowed_authentication=[AuthenticationType.OAUTH2],
    )
    candidate = ranker.score_candidate(
        "json service", record, vector_score=1.0, constraints=constraints
    )
    # 3 active constraints: format satisfied, idempotency unmet, authentication satisfied.
    assert candidate.score.aspect_score == pytest.approx(2 / 3, abs=1e-6)
    assert candidate.score.eligible is True
    assert "not idempotent" in candidate.score.justification


def test_evaluate_constraints_hard_and_soft_rules(make_record) -> None:
    record = make_record(
        service_id="legacy",
        auth="jwt",
        data_format="xml",
        idempotency=False,
        rate_limit=30,
        latency_tier="high",
        compliance=("soc2",),
    )
    empty = evaluate_constraints(AspectConstraints(), record.aspects)
    assert empty.score == 1.0 and empty.eligible is True

    everything = evaluate_constraints(
        AspectConstraints(
            required_compliance=["gdpr"],
            allowed_authentication=[AuthenticationType.OAUTH2, AuthenticationType.API_KEY],
            preferred_data_format=DataFormat.JSON,
            require_idempotency=True,
            min_rate_limit=60,
            max_latency_tier=LatencyTier.MEDIUM,
        ),
        record.aspects,
    )
    assert everything.eligible is False
    assert everything.score == 0.0
    assert len(everything.hard_failures) == 4  # compliance, auth, rate limit, latency
    assert len(everything.unmet) == 2  # data format, idempotency
    assert everything.satisfied == []

    # Latency tier ordering: low <= medium <= high.
    low_record = make_record(service_id="fast", latency_tier="low")
    assert (
        evaluate_constraints(
            AspectConstraints(max_latency_tier=LatencyTier.MEDIUM), low_record.aspects
        ).eligible
        is True
    )
    assert (
        evaluate_constraints(
            AspectConstraints(max_latency_tier=LatencyTier.LOW), record.aspects
        ).eligible
        is False
    )


def test_p2_weighted_and_pareto_policies_rank_only_feasible_candidates(
    settings, make_record, wordnet
) -> None:
    weights = FusionWeights(alpha=0.55, beta=0.25, gamma=0.20)
    ranker = HybridRanker(wordnet=wordnet, weights=weights)
    gdpr = make_record(
        service_id="gdpr-service",
        search_text="Translate and process local documents",
        compliance=("gdpr",),
        data_format="json",
    )
    external = make_record(
        service_id="external-service",
        search_text="Translate documents using cloud processing",
        compliance=("soc2",),
        data_format="json",
    )
    constraints = AspectConstraints(required_compliance=["gdpr"])
    vector_scores = {"gdpr-service": 0.40, "external-service": 0.95}

    for policy in ("weighted", "pareto"):
        ranked, rejections = ranker.rank_with_rejections(
            "translate documents",
            [gdpr, external],
            vector_scores,
            constraints,
            top_k=3,
            policy=policy,
        )
        assert [candidate.service_id for candidate in ranked] == ["gdpr-service"]
        assert [rejection.service_id for rejection in rejections] == ["external-service"]
        assert ranked[0].provenance is not None
        assert ranked[0].provenance.policy_id == "servio-p2-aspect-hybrid"


def test_p2_candidate_provenance_is_structured(make_record, wordnet) -> None:
    ranker = HybridRanker(
        wordnet=wordnet,
        weights=FusionWeights(alpha=0.5, beta=0.3, gamma=0.2),
    )
    record = make_record(
        service_id="documented-service",
        search_text="Summarize a document",
    )
    candidate = ranker.score_candidate(
        "summarize document",
        record,
        vector_score=0.75,
        constraints=AspectConstraints(),
    )
    assert candidate.provenance is not None
    assert candidate.provenance.policy_id == "servio-p2-aspect-hybrid"
    assert candidate.provenance.evidence
