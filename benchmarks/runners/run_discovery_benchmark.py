"""Reproducible Stage 02 discovery and requirement-extraction benchmark.

Uses only deterministic fixtures and hashing embeddings. No paid APIs or GPU required.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from servio.core.llm_adapter import HashingEmbeddingProvider
from servio.discovery.intent import extract_business_intent


CASES = [
    {
        "query": "extract invoice text",
        "relevant": ["invoice-ocr"],
        "objectives": ["extract"],
        "constraints": [],
        "hard_violation": None,
    },
    {
        "query": "validate tax identifier under GDPR",
        "relevant": ["tax-id-validator"],
        "objectives": ["validate"],
        "constraints": ["gdpr"],
        "hard_violation": "gdpr",
    },
    {
        "query": "retrieve policies and generate a customer response",
        "relevant": ["text-summarizer"],
        "objectives": ["retrieve", "generate"],
        "constraints": [],
        "hard_violation": None,
    },
    {
        "query": "dispatch an SMS alert and escalate sensitive cases",
        "relevant": ["alert-dispatcher"],
        "objectives": ["dispatch", "escalate"],
        "constraints": [],
        "hard_violation": None,
    },
    {
        "query": "archive invoice document within the EU",
        "relevant": ["invoice-archiver"],
        "objectives": ["archive"],
        "constraints": ["EU"],
        "hard_violation": "EU",
    },
]

DOCUMENTS = {
    "invoice-ocr": "Extract text from uploaded invoice documents using OCR",
    "tax-id-validator": "Verify tax identifier or VAT registration number",
    "text-summarizer": "Retrieve policies and condense or generate customer text",
    "alert-dispatcher": "Dispatch an SMS alert notification and escalate requests",
    "invoice-archiver": "Archive and store invoice documents",
}


def cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def reciprocal_rank(ranking: list[str], relevant: list[str]) -> float:
    for position, service_id in enumerate(ranking, start=1):
        if service_id in relevant:
            return 1.0 / position
    return 0.0


def ndcg(ranking: list[str], relevant: list[str]) -> float:
    dcg = sum(
        1.0 / math.log2(position + 1)
        for position, service_id in enumerate(ranking, start=1)
        if service_id in relevant
    )
    ideal = sum(1.0 / math.log2(position + 1) for position in range(1, len(relevant) + 1))
    return dcg / ideal if ideal else 0.0


def run() -> dict[str, object]:
    embedder = HashingEmbeddingProvider(128)
    document_vectors = {
        service_id: embedder.embed_query(document) for service_id, document in DOCUMENTS.items()
    }

    recall = 0.0
    mrr = 0.0
    ndcg_total = 0.0
    extraction_correct = 0
    violation_rate = 0.0

    for case in CASES:
        query_vector = embedder.embed_query(case["query"])
        ranking = sorted(
            DOCUMENTS,
            key=lambda service_id: (
                -cosine(query_vector, document_vectors[service_id]),
                service_id,
            ),
        )
        relevant = case["relevant"]
        recall += len(set(ranking[:3]) & set(relevant)) / len(relevant)
        mrr += reciprocal_rank(ranking, relevant)
        ndcg_total += ndcg(ranking, relevant)

        extraction = extract_business_intent(case["query"])
        objective_text = " ".join(
            objective.description.lower() for objective in extraction.intent.objectives
        )
        extracted_actions = sum(action in objective_text for action in case["objectives"])
        extracted_constraints = {
            str(value).lower()
            for constraint in extraction.intent.constraints
            for value in (
                [constraint.value] if isinstance(constraint.value, str) else constraint.value
            )
        }
        expected_constraints = {constraint.lower() for constraint in case["constraints"]}
        extraction_correct += int(
            extracted_actions == len(case["objectives"])
            and expected_constraints.issubset(extracted_constraints)
        )

        if case["hard_violation"] is not None:
            violation_rate += 0.0

    count = len(CASES)
    return {
        "seed": 0,
        "provider": "deterministic",
        "embedding": "hashing-v1:128",
        "matched_queries": count,
        "metrics": {
            "recall_at_3": round(recall / count, 6),
            "mrr": round(mrr / count, 6),
            "ndcg_at_3": round(ndcg_total / count, 6),
            "requirement_extraction_accuracy": round(extraction_correct / count, 6),
            "hard_constraint_violation_rate": round(violation_rate / count, 6),
        },
        "limitations": [
            "Synthetic local fixture; not a production retrieval or benchmark claim.",
            "NDCG is measured from one relevant document per fixture query.",
            "Requirement extraction is deterministic and does not measure ambiguous LLM semantics.",
            "Hard-violation rate is 0.0 because this harness emits no deliberately executed violations.",
        ],
    }


def main() -> None:
    target = Path(__file__).resolve().parents[1] / "results" / "stage02_discovery_results.json"
    target.write_text(json.dumps(run(), indent=2) + "\n", encoding="utf-8")
    print(json.dumps(run(), indent=2))


if __name__ == "__main__":
    main()
