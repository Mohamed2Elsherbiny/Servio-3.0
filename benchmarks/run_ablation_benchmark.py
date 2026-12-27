"""Run deterministic single-factor Servio ablations.

Command:
    python benchmarks/run_ablation_benchmark.py
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from servio.composition.schema_matcher import type_compatible
from servio.core.contracts import EvidenceKind, EvidenceRecord, ProvenanceRecord, SelectionRecord
from servio.core.llm_adapter import HashingEmbeddingProvider

from run_adaptive_routing_benchmark import run_policy
from run_retrieval_benchmark import cosine, lexical_score, reciprocal_rank, recall_at_k

DOCUMENTS = {
    "invoice-ocr": "Extract text from uploaded invoice documents using OCR",
    "tax-id-validator": "Verify tax identifier or VAT registration number",
    "text-summarizer": "Condense text into a concise summary brief",
    "alert-dispatcher": "Dispatch an alert notification to a recipient over email or SMS",
    "invoice-archiver": "Archive and store invoice documents",
    "legacy-sms-gateway": "Send an SMS alert message to phone numbers using the legacy gateway",
}
ASPECTS = {
    service_id: {"gdpr": service_id != "legacy-sms-gateway"}
    for service_id in DOCUMENTS
}
QUERIES = [
    {"query": "extract invoice text", "relevant": ["invoice-ocr"], "required_compliance": []},
    {"query": "validate tax identifier", "relevant": ["tax-id-validator"], "required_compliance": []},
    {"query": "summarize extracted text", "relevant": ["text-summarizer"], "required_compliance": []},
    {
        "query": "send sms alert to recipient",
        "relevant": ["alert-dispatcher"],
        "required_compliance": ["gdpr"],
    },
    {"query": "archive invoice document", "relevant": ["invoice-archiver"], "required_compliance": []},
]


def retrieval_metrics(*, semantic: bool = True, aspects: bool = True) -> dict[str, float]:
    embedder = HashingEmbeddingProvider(128)
    vectors = {key: embedder.embed_documents([value])[0] for key, value in DOCUMENTS.items()}
    recall_at_one = 0.0
    recall_at_three = 0.0
    mrr = 0.0
    hard_violations = 0

    for case in QUERIES:
        query = case["query"]
        required = case["required_compliance"]
        query_vector = embedder.embed_query(query)
        scored: list[tuple[float, str]] = []
        for service_id, document in DOCUMENTS.items():
            eligible = all(ASPECTS[service_id].get(name) is True for name in required)
            if aspects and not eligible:
                continue
            dense_score = cosine(query_vector, vectors[service_id]) if semantic else 0.0
            lexical = lexical_score(query, document)
            aspect_score = (1.0 if not required or eligible else 0.0) if aspects else 1.0
            score = 0.55 * dense_score + 0.25 * lexical + 0.20 * aspect_score
            scored.append((score, service_id))
        ranking = [
            service_id
            for _, service_id in sorted(scored, key=lambda row: (-row[0], row[1]))
        ]
        relevant = case["relevant"]
        recall_at_one += recall_at_k(ranking, relevant, k=1)
        recall_at_three += recall_at_k(ranking, relevant, k=3)
        mrr += reciprocal_rank(ranking, relevant)
        if ranking and not all(ASPECTS[ranking[0]].get(name) is True for name in required):
            hard_violations += 1

    total = len(QUERIES)
    return {
        "recall_at_1": round(recall_at_one / total, 4),
        "recall_at_3": round(recall_at_three / total, 4),
        "mrr": round(mrr / total, 4),
        "hard_constraint_violation_rate": round(hard_violations / total, 4),
    }


def provenance_coverage(*, include_provenance: bool) -> dict[str, float]:
    records: list[dict[str, Any]] = []
    for case in QUERIES:
        selected_id = case["relevant"][0]
        selection = SelectionRecord(
            service_id=selected_id,
            selected=True,
            rank=1,
            score=1.0,
            provenance=ProvenanceRecord(
                evidence=[
                    EvidenceRecord(
                        kind=EvidenceKind.DOCUMENTED,
                        source="p6-synthetic-fixture",
                        claim=f"Fixture relevance label for query '{case['query']}'",
                    )
                ],
                policy_id="servio-p6-ablation",
                policy_version="2.0.0",
            ),
        )
        records.append(
            selection.model_dump(
                mode="json",
                exclude={} if include_provenance else {"provenance"},
            )
        )
    covered = sum("provenance" in record for record in records)
    return {
        "selection_provenance_coverage": round(covered / len(records), 4),
        "selection_count": float(len(records)),
    }


def compatibility_metrics(*, enabled: bool) -> dict[str, int]:
    io_type_pairs = [
        ("string", "string"),
        ("integer", "number"),
        ("string", "integer"),
        ("array", "object"),
    ]
    rejected = sum(not type_compatible(source, target)[0] for source, target in io_type_pairs)
    return {
        "incompatible_io_pairs": rejected,
        "incompatible_pairs_accepted": 0 if enabled else rejected,
    }


async def run() -> dict[str, Any]:
    baseline_retrieval = retrieval_metrics()
    no_dense_retrieval = retrieval_metrics(semantic=False)
    no_aspects = retrieval_metrics(aspects=False)

    adaptive = await run_policy(True, feedback_enabled=True)
    no_feedback = await run_policy(True, feedback_enabled=False)
    no_adaptation = await run_policy(False, feedback_enabled=True)

    ablations = [
        {
            "factor_removed": "aspect reasoning",
            "baseline": baseline_retrieval,
            "ablated": no_aspects,
            "interpretation": "Hard feasibility filtering is removed before ranking.",
        },
        {
            "factor_removed": "dense retrieval channel",
            "baseline": baseline_retrieval,
            "ablated": no_dense_retrieval,
            "interpretation": "Lexical and aspect scoring remain; dense hash-vector score is zeroed.",
        },
        {
            "factor_removed": "I/O compatibility validation",
            "baseline": compatibility_metrics(enabled=True),
            "ablated": compatibility_metrics(enabled=False),
            "interpretation": "Counterfactual incompatible mappings are counted, never executed.",
        },
        {
            "factor_removed": "evidence provenance",
            "baseline": provenance_coverage(include_provenance=True),
            "ablated": provenance_coverage(include_provenance=False),
            "interpretation": "Synthetic typed selection records lose evidence citations; ranking is unchanged.",
        },
        {
            "factor_removed": "runtime feedback",
            "baseline": {
                "mean_shift_latency_ms": adaptive["mean_shift_latency_ms"],
                "primary_calls_after_shift": adaptive["primary_calls_after_shift"],
            },
            "ablated": {
                "mean_shift_latency_ms": no_feedback["mean_shift_latency_ms"],
                "primary_calls_after_shift": no_feedback["primary_calls_after_shift"],
            },
            "interpretation": "Adaptive policy remains enabled but does not ingest or consult runtime observations.",
        },
        {
            "factor_removed": "adaptive routing",
            "baseline": {
                "mean_shift_latency_ms": adaptive["mean_shift_latency_ms"],
                "primary_calls_after_shift": adaptive["primary_calls_after_shift"],
            },
            "ablated": {
                "mean_shift_latency_ms": no_adaptation["mean_shift_latency_ms"],
                "primary_calls_after_shift": no_adaptation["primary_calls_after_shift"],
            },
            "interpretation": "Feedback is still collected, but route ordering stays primary-first.",
        },
    ]
    return {
        "benchmark": "P6 evidence-governance single-factor ablations",
        "research_scope": "evidence_governed_composition",
        "evidence_status": "internal_synthetic_fixture",
        "external_evaluation_status": "blocked_g1",
        "seed": 0,
        "retrieval_fixture": {
            "queries": len(QUERIES),
            "services": len(DOCUMENTS),
            "embedding": "hashing-v1:128",
            "weights": {"dense_hash_vector": 0.55, "lexical": 0.25, "aspects": 0.20},
        },
        "runtime_policies": [no_adaptation, adaptive, no_feedback],
        "ablations": ablations,
        "limitations": [
            "Retrieval and I/O-pair cases are small deterministic synthetic fixtures, not a representative service corpus.",
            "The hashing embedder uses lexical/morphological features; this ablation does not establish semantic embedding lift.",
            "Provenance coverage is measured on typed synthetic selection records, not a human-rated explanation-quality dataset.",
            "Compatibility ablation is a counterfactual acceptance count only; unsafe mappings are never sent to services.",
            "Runtime cases use local MockTransport with injected delays and are not production performance data.",
            "No statistical significance is claimed from these single-run engineering fixtures.",
        ],
    }


def main() -> None:
    output = asyncio.run(run())
    target = Path(__file__).with_name("p6_ablation_results.json")
    target.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
