"""WordNet lexical similarity scoring for endpoint/query matching.

The scorer bridges API naming mismatches (e.g. "validate" vs "verify", "alert" vs
"notification", "send" vs "dispatch") using NLTK WordNet. For each content token of a
query it finds the best matching token in a service document:

1. exact token match -> 1.0
2. same WordNet lemma -> 1.0
3. Wu-Palmer (default) or shortest-path similarity between same-POS synsets, accepted
   only when it reaches ``floor`` (low Wu-Palmer values between verbs are noise)
4. a conservative morphological fallback (Porter stems, SequenceMatcher ratio >= 0.9,
   capped at 0.6) for derivational variants WordNet does not link across parts of
   speech (e.g. "summary" vs "summarize").

The final score is the mean per-query-token best match, i.e. query coverage in [0, 1].
"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Literal

import nltk
from nltk.corpus import wordnet as wn
from nltk.stem import PorterStemmer
from servio.core.exceptions import WordNetUnavailableError

logger = logging.getLogger("servio.wordnet")

_STEMMER = PorterStemmer()

SimilarityMetric = Literal["wup", "path"]

_WORDNET_LOCK = threading.RLock()

_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_RE = re.compile(r"[a-z0-9]+")

_STOPWORDS: frozenset[str] = frozenset(
    """
    a an the and or but if then than so of to in on at by for with from into onto over under
    about after before between through during without within as is are was were be been being
    am do does did done have has had having will would shall should can could may might must
    this that these those it its they them their there here we our you your i me my he she his
    her who whom which what when where why how not no yes all any both each few more most other
    some such only own same too very just also via per etc
    """.split()
)


# ---------------------------------------------------------------------------
# Corpus provisioning
# ---------------------------------------------------------------------------
def _safe_data_dir(path: Path) -> None:
    """Create the corpus directory if needed and make it owner-only (NLTK >= 3.10 requirement)."""

    path.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_mode & 0o077:
            os.chmod(path, 0o700)
    except OSError as exc:  # pragma: no cover - platform dependent
        raise WordNetUnavailableError(
            f"Unable to secure NLTK data directory {path}: {exc}"
        ) from exc


def ensure_wordnet(nltk_data_dir: str | Path, *, allow_download: bool = True) -> None:
    """Make sure the WordNet corpus can be loaded from *nltk_data_dir*.

    If the corpus is missing and *allow_download* is true, it is downloaded once into the
    directory (which is created/chmodded to 0700 so NLTK trusts it). Raises
    :class:`WordNetUnavailableError` with actionable instructions on failure.
    """

    path = Path(nltk_data_dir).expanduser()
    with _WORDNET_LOCK:
        path_str = str(path)
        if path_str in nltk.data.path:
            # Keep the configured directory first so a stale global corpus is not picked first.
            nltk.data.path.remove(path_str)
        nltk.data.path.insert(0, path_str)
        try:
            wn.synsets("test")
            return
        except LookupError:
            pass
        if not allow_download:
            raise WordNetUnavailableError(
                f"WordNet corpus not found in {path} and automatic downloads are disabled; "
                "run `python -c \"import nltk; nltk.download('wordnet', download_dir='<dir>')\"` "
                "or start the API once with network access."
            )
        try:
            _safe_data_dir(path)
        except WordNetUnavailableError:
            raise
        except OSError as exc:
            raise WordNetUnavailableError(
                f"Unable to create NLTK data directory {path}: {exc}. Check SERVIO_NLTK_DATA_DIR permissions."
            ) from exc
        try:
            downloaded = nltk.download("wordnet", download_dir=path_str, quiet=True)
        except Exception as exc:  # nltk downloader raises various transport errors
            raise WordNetUnavailableError(
                f"Failed to download WordNet into {path}: {type(exc).__name__}: {exc}"
            ) from exc
        # nltk.download may not leave our directory first in nltk.data.path.
        if path_str in nltk.data.path:
            nltk.data.path.remove(path_str)
        nltk.data.path.insert(0, path_str)
        try:
            wn.synsets("test")
        except LookupError as exc:
            raise WordNetUnavailableError(
                f"WordNet corpus is unavailable in {path} after download attempt "
                f"(download returned {downloaded!r}). Ensure the directory is private (chmod 700) "
                "and that the process has network access for the initial download."
            ) from exc
        logger.info("WordNet corpus provisioned in %s", path)


# ---------------------------------------------------------------------------
# Tokenization, lemmatization, similarity primitives
# ---------------------------------------------------------------------------
def tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase alphanumeric tokens, splitting camelCase boundaries."""

    spaced = _CAMEL_BOUNDARY_RE.sub(" ", text)
    return _TOKEN_RE.findall(spaced.lower())


def content_tokens(text: str) -> list[str]:
    """Return unique non-stopword tokens in first-seen order."""

    seen: set[str] = set()
    ordered: list[str] = []
    for token in tokenize(text):
        if token in _STOPWORDS or len(token) < 2 or token in seen:
            continue
        seen.add(token)
        ordered.append(token)
    return ordered


@lru_cache(maxsize=131072)
def lemmatize(token: str) -> str:
    """Return the WordNet lemma for *token* (noun, verb, adjective, adverb; else itself)."""

    for pos in (wn.NOUN, wn.VERB, wn.ADJ, wn.ADV):
        lemma = wn.morphy(token, pos)
        if lemma:
            return lemma.lower()
    return token


@lru_cache(maxsize=131072)
def _wordnet_similarity(word_a: str, word_b: str, metric: SimilarityMetric) -> float:
    if word_a == word_b:
        return 1.0
    synsets_a = wn.synsets(word_a)
    synsets_b = wn.synsets(word_b)
    if not synsets_a or not synsets_b:
        return 0.0
    best = 0.0
    for synset_a in synsets_a:
        for synset_b in synsets_b:
            if synset_a.pos() != synset_b.pos():
                continue
            if synset_a == synset_b:
                return 1.0
            try:
                similarity = (
                    synset_a.wup_similarity(synset_b)
                    if metric == "wup"
                    else synset_a.path_similarity(synset_b)
                )
            except Exception:  # pragma: no cover - defensive against rare WordNet taxonomy gaps
                similarity = None
            if similarity is not None and similarity > best:
                best = float(similarity)
                if best >= 1.0:
                    return 1.0
    return best


@lru_cache(maxsize=131072)
def stem(token: str) -> str:
    """Return the Porter stem of *token* (corpus-free, deterministic)."""

    return _STEMMER.stem(token)


def _morphological_similarity(word_a: str, word_b: str) -> float:
    """Conservative derivational fallback for pairs WordNet does not link (capped at 0.6).

    Comparing Porter stems (rather than raw words) links pairs such as
    ``summarize``/``summary`` -> ``summar``/``summari`` (ratio 0.923) while rejecting
    mere look-alikes such as ``content``/``context`` (ratio 0.857) via the 0.9 threshold.
    """

    stem_a, stem_b = stem(word_a), stem(word_b)
    if stem_a == stem_b:
        return 0.6
    ratio = SequenceMatcher(None, stem_a, stem_b).ratio()
    if ratio >= 0.9:
        return 0.6 * ratio
    return 0.0


@lru_cache(maxsize=131072)
def _term_similarity(
    query_term: str, doc_term: str, metric: SimilarityMetric, floor: float
) -> tuple[float, str]:
    if query_term == doc_term:
        return 1.0, "exact"
    lemma_q = lemmatize(query_term)
    lemma_d = lemmatize(doc_term)
    if lemma_q == lemma_d:
        return 1.0, "lemmatized"
    semantic = _wordnet_similarity(lemma_q, lemma_d, metric)
    if semantic >= floor:
        return round(min(1.0, semantic), 4), f"wordnet_{metric}"
    morphological = _morphological_similarity(lemma_q, lemma_d)
    if morphological > 0.0:
        return round(min(0.6, morphological), 4), "morphological"
    return 0.0, "none"


@dataclass(frozen=True)
class TermMatch:
    """Best document-token match for one query token."""

    query_term: str
    matched_term: str | None
    similarity: float
    method: str


@dataclass(frozen=True)
class WordNetScore:
    """Detailed lexical score: overall coverage plus per-term match evidence."""

    score: float
    matches: tuple[TermMatch, ...]


class WordNetScorer:
    """Computes normalised WordNet lexical similarity between a query and a document."""

    def __init__(
        self,
        *,
        nltk_data_dir: str | Path | None = None,
        metric: SimilarityMetric = "wup",
        floor: float = 0.45,
        allow_download: bool = True,
    ) -> None:
        if metric not in ("wup", "path"):
            raise ValueError(
                f"unsupported WordNet similarity metric '{metric}' (expected 'wup' or 'path')"
            )
        if not 0.0 <= floor <= 1.0:
            raise ValueError("WordNet similarity floor must be within [0, 1]")
        self.nltk_data_dir = (
            Path(nltk_data_dir).expanduser()
            if nltk_data_dir
            else Path.home() / ".local" / "share" / "servio" / "nltk_data"
        )
        ensure_wordnet(self.nltk_data_dir, allow_download=allow_download)
        self.metric: SimilarityMetric = metric
        self.floor = floor

    def score_detailed(self, query: str, document: str) -> WordNetScore:
        """Score *query* against *document* and return per-term evidence.

        The NLTK WordNet corpus reader lazily opens shared data files and is not safe for
        concurrent first use across threads, so scoring is serialized through a re-entrant
        lock (the inner caches make repeated lemma lookups cheap).
        """

        with _WORDNET_LOCK:
            query_terms = content_tokens(query)
            doc_terms = content_tokens(document)
            if not query_terms or not doc_terms:
                return WordNetScore(
                    score=0.0, matches=tuple(TermMatch(t, None, 0.0, "none") for t in query_terms)
                )

            doc_lemmas = [(term, lemmatize(term)) for term in doc_terms]
            query_lemmas = [(term, lemmatize(term)) for term in query_terms]
            matches: list[TermMatch] = []
            total = 0.0
            for query_term, query_lemma in query_lemmas:
                best_similarity = 0.0
                best_term: str | None = None
                best_method = "none"
                for doc_term, doc_lemma in doc_lemmas:
                    similarity, method = _term_similarity(
                        query_lemma, doc_lemma, self.metric, self.floor
                    )
                    if similarity > best_similarity:
                        best_similarity = similarity
                        best_term = doc_term
                        best_method = method
                        if best_similarity >= 1.0:
                            break
                total += best_similarity
                matches.append(
                    TermMatch(
                        query_term=query_term,
                        matched_term=best_term if best_similarity > 0.0 else None,
                        similarity=round(best_similarity, 4),
                        method=best_method if best_similarity > 0.0 else "none",
                    )
                )
            score = max(0.0, min(1.0, total / len(query_terms)))
            return WordNetScore(score=round(score, 6), matches=tuple(matches))

    def score(self, query: str, document: str) -> float:
        """Return the normalised lexical similarity in [0, 1]."""

        return self.score_detailed(query, document).score


def clear_wordnet_caches() -> None:
    """Clear in-process similarity/lemmatization caches (used by tests)."""

    lemmatize.cache_clear()
    stem.cache_clear()
    _wordnet_similarity.cache_clear()
    _term_similarity.cache_clear()
