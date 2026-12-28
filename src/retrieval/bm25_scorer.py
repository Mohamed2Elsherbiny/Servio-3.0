"""BM25 scorer for hybrid retrieval.

Implements the BM25 ranking function (Robertson & Zaragoza, 2009) as an
additional lexical channel alongside the existing deterministic hashing embedder
and WordNet scorer. Servio's hybrid ranker can fuse BM25 scores with the vector
and aspect channels for a more principled lexical signal than raw term overlap.

    BM25(q, d) = sum_{t in q} idf(t) * f(t, d) * (k1 + 1) /
                 (f(t, d) + k1 * (1 - b + b * |d| / avgdl))

where:
    f(t, d)     = term frequency of t in document d
    |d|         = document length (number of terms)
    avgdl       = average document length across the corpus
    idf(t)      = log((N - n(t) + 0.5) / (n(t) + 0.5) + 1)
    N           = number of documents
    n(t)        = number of documents containing term t
    k1, b       = free parameters (k1=1.2, b=0.75 by default)

Scores are normalized to [0, 1] by dividing by the maximum possible BM25
score for a query over the corpus, so they can be fused with other channels.
"""

from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class BM25Scorer:
    """BM25 term-weighting scorer over a static corpus of documents."""

    def __init__(
        self,
        documents: dict[str, str],
        *,
        k1: float = 1.2,
        b: float = 0.75,
    ) -> None:
        self.k1 = k1
        self.b = b
        self.documents = documents
        self.doc_tokens: dict[str, list[str]] = {
            doc_id: _tokenize(text) for doc_id, text in documents.items()
        }
        self.doc_lengths: dict[str, int] = {
            doc_id: len(tokens) for doc_id, tokens in self.doc_tokens.items()
        }
        self.N = len(documents)
        self.avgdl = sum(self.doc_lengths.values()) / self.N if self.N > 0 else 0.0
        self._df: dict[str, int] = {}
        self._idf: dict[str, float] = {}
        self._compute_idf()

    def _compute_idf(self) -> None:
        """Precompute inverse document frequency for every term in the corpus."""

        df: dict[str, int] = {}
        for tokens in self.doc_tokens.values():
            for term in set(tokens):
                df[term] = df.get(term, 0) + 1
        self._df = df
        for term, n_t in df.items():
            # Robertson-Sparck Jones idf with smoothing
            self._idf[term] = math.log((self.N - n_t + 0.5) / (n_t + 0.5) + 1.0)

    def idf(self, term: str) -> float:
        return self._idf.get(term, 0.0)

    def score(self, query: str, doc_id: str) -> float:
        """Return BM25 score of *query* against document *doc_id*, normalized to [0, 1]."""

        if doc_id not in self.documents:
            return 0.0

        query_terms = _tokenize(query)
        doc_tokens = self.doc_tokens[doc_id]
        doc_len = self.doc_lengths[doc_id]
        term_freqs = Counter(doc_tokens)

        score = 0.0
        for term in query_terms:
            f_td = term_freqs.get(term, 0)
            if f_td == 0:
                continue
            idf = self.idf(term)
            numerator = idf * f_td * (self.k1 + 1)
            denominator = f_td + self.k1 * (
                1.0 - self.b + self.b * (doc_len / self.avgdl if self.avgdl > 0 else 1.0)
            )
            score += numerator / denominator

        # Normalize by the maximum possible score (query matches every term
        # with max frequency in the shortest document) to keep [0, 1].
        max_possible = sum(
            self.idf(t) * (self.k1 + 1) / (1.0 + self.k1 * (1.0 - self.b + self.b * 1.0))
            for t in set(query_terms)
            if self.idf(t) > 0
        )
        if max_possible > 0:
            return score / max_possible
        return 0.0

    def score_all(self, query: str) -> dict[str, float]:
        """Return BM25 scores for every document in the corpus."""

        return {doc_id: self.score(query, doc_id) for doc_id in self.documents}
