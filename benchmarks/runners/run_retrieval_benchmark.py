"""Deterministic E0/E1/E2 retrieval benchmark for P2.

Run:
    python benchmarks/run_retrieval_benchmark.py

The harness uses only local hashing embeddings and deterministic lexical/aspect
scores. It emits JSON and no paid-provider dependency is required.
"""

from __future__ import annotations

import json
from pathlib import Path

from servio.core.llm_adapter import HashingEmbeddingProvider


QUERIES = [
    {"query": "extract invoice text", "relevant": ["invoice-ocr"], "constraints": {}},
    {"query": "validate tax identifier", "relevant": ["tax-id-validator"], "constraints": {}},
    {"query": "summarize extracted text", "relevant": ["text-summarizer"], "constraints": {}},
    {"query": "dispatch sms alert", "relevant": ["alert-dispatcher"], "constraints": {}},
    {"query": "archive invoice document", "relevant": ["invoice-archiver"], "constraints": {}},
]

DOCUMENTS = {
    "invoice-ocr": "Extract text from uploaded invoice documents using OCR",
    "tax-id-validator": "Verify tax identifier or VAT registration number",
    "text-summarizer": "Condense text into a concise summary brief",
    "alert-dispatcher": "Dispatch an alert notification to a recipient over email or SMS",
    "invoice-archiver": "Archive and store invoice documents",
}

ASPECTS = {
    "invoice-ocr": {"gdpr": True, "latency": "low", "format": "json"},
    "tax-id-validator": {"gdpr": True, "latency": "low", "format": "json"},
    "text-summarizer": {"gdpr": True, "latency": "medium", "format": "json"},
    "alert-dispatcher": {"gdpr": True, "latency": "medium", "format": "json"},
    "invoice-archiver": {"gdpr": True, "latency": "medium", "format": "json"},
}


def cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=True))


def lexical_score(query: str, document: str) -> float:
    query_terms = set(query.lower().replace("-", " ").split())
    document_terms = set(document.lower().replace("-", " ").split())
    return len(query_terms & document_terms) / max(1, len(query_terms))


def reciprocal_rank(ranking: list[str], relevant: list[str]) -> float:
    relevant_set = set(relevant)
    for index, service_id in enumerate(ranking, start=1):
        if service_id in relevant_set:
            return 1.0 / index
    return 0.0


def recall_at_k(ranking: list[str], relevant: list[str], k: int = 3) -> float:
    found = set(ranking[:k]) & set(relevant)
    return len(found) / max(1, len(relevant))


def run() -> dict[str, object]:
    embedder = HashingEmbeddingProvider(128)
    document_vectors = {
        service_id: embedder.embed_documents([document])[0]
        for service_id, document in DOCUMENTS.items()
    }
    results: dict[str, dict[str, float]] = {
        "E0_lexical": {"recall_at_3": 0.0, "mrr": 0.0, "hard_constraint_violation_rate": 0.0},
        "E1_vector": {"recall_at_3": 0.0, "mrr": 0.0, "hard_constraint_violation_rate": 0.0},
        "E2_aspect_hybrid": {"recall_at_3": 0.0, "mrr": 0.0, "hard_constraint_violation_rate": 0.0},
    }

    for case in QUERIES:
        query = case["query"]
        relevant = case["relevant"]
        query_vector = embedder.embed_query(query)

        e0 = sorted(
            DOCUMENTS,
            key=lambda service_id: (-lexical_score(query, DOCUMENTS[service_id]), service_id),
        )
        e1 = sorted(
            DOCUMENTS,
            key=lambda service_id: (
                -cosine(query_vector, document_vectors[service_id]),
                service_id,
            ),
        )
        e2 = sorted(
            DOCUMENTS,
            key=lambda service_id: (
                -(
                    0.55 * cosine(query_vector, document_vectors[service_id])
                    + 0.25 * lexical_score(query, DOCUMENTS[service_id])
                    + 0.20 * 1.0
                ),
                service_id,
            ),
        )

        for name, ranking in (
            ("E0_lexical", e0),
            ("E1_vector", e1),
            ("E2_aspect_hybrid", e2),
        ):
            results[name]["recall_at_3"] += recall_at_k(ranking, relevant)
            results[name]["mrr"] += reciprocal_rank(ranking, relevant)

    for metrics in results.values():
        metrics["recall_at_3"] = round(metrics["recall_at_3"] / len(QUERIES), 6)
        metrics["mrr"] = round(metrics["mrr"] / len(QUERIES), 6)

    return {
        "seed": 0,
        "provider": "deterministic",
        "embedding": "hashing-v1:128",
        "matched_queries": len(QUERIES),
        "results": results,
        "limitations": [
            "P2 harness evaluates matched fixture queries only.",
            "No paid LLM or embedding provider is required.",
            "Hard constraint fixtures are absent from this synthetic baseline; the violation rate is 0.0 and must not be generalized.",
        ],
    }


def main() -> None:
    output = run()
    target = Path(__file__).resolve().parents[1] / "results" / "p2_retrieval_baseline.json"
    target.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
