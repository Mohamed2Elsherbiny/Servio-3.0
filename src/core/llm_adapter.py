"""Provider-agnostic LLM and embedding adapters.

Providers are selected behind small ABCs so the rest of Servio never talks to a vendor
SDK directly:

* Local Ollama endpoints are the default (LLM + embeddings).
* A deterministic hashing embedder and rule-based planner allow fully offline operation.
  When a **local** Ollama endpoint is unreachable and ``allow_deterministic_fallback`` is
  true, Servio falls back to these deterministic components and *reports* it in the
  returned resolution metadata (never silently).
* OpenAI-compatible endpoints are explicitly opt-in via environment variables. They are
  never auto-selected and never receive an implicit fallback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from servio.core.exceptions import (
    EmbeddingError,
    LLMProviderError,
    LLMResponseError,
    ProviderConfigurationError,
    ProviderError,
    ProviderUnavailableError,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from servio.core.config import Settings

logger = logging.getLogger("servio.llm")

_WORD_RE = re.compile(r"[a-z0-9]+")


def _l2_normalize(vector: Sequence[float]) -> list[float]:
    """Return a unit-norm copy of *vector* (raises ``ValueError`` for a zero vector)."""

    norm = math.sqrt(sum(float(component) * float(component) for component in vector))
    if norm <= 0.0:
        raise ValueError("cannot normalize a zero vector")
    return [float(component) / norm for component in vector]


def _zero_safe_normalize(vector: Sequence[float], seed: str) -> list[float]:
    """Normalize *vector*; if it is the zero vector, return a deterministic unit vector from *seed*."""

    try:
        return _l2_normalize(vector)
    except ValueError:
        fallback = [0.0] * len(vector)
        digest = hashlib.blake2b(seed.encode("utf-8"), digest_size=8).digest()
        fallback[int.from_bytes(digest[:4], "big") % len(vector)] = 1.0
        return fallback


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------
class EmbeddingProvider(ABC):
    """Abstract dense embedding provider."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Stable provider identifier recorded in health output and index metadata."""

    @property
    @abstractmethod
    def dimension(self) -> int:
        """Vector dimension produced by this provider."""

    @abstractmethod
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed zero or more documents (unit-normalized vectors)."""

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query string (unit-normalized vector)."""

        return self.embed_documents([text])[0]

    def probe(self) -> int:
        """Perform a real embedding call and return its dimension."""

        return len(self.embed_query("servio embedding dimension probe"))


class HashingEmbeddingProvider(EmbeddingProvider):
    """Deterministic offline embedder using signed feature hashing of word n-grams.

    It requires no model download and no network. Text is tokenized into words, word
    bigrams and character 4-grams; features are hashed (blake2b, not Python's salted
    ``hash``) into a fixed-size signed vector and L2-normalized. This captures lexical
    and morphological overlap; semantic synonymy is supplied by the WordNet signal in
    the hybrid ranker.
    """

    _UNIGRAM_WEIGHT = 1.0
    _BIGRAM_WEIGHT = 0.7
    _CHARGRAM_WEIGHT = 0.3

    def __init__(self, dimension: int = 384) -> None:
        if dimension < 8:
            raise ValueError("hashing embedding dimension must be at least 8")
        self._dimension = dimension

    @property
    def name(self) -> str:
        return f"hashing-v1:{self._dimension}"

    @property
    def dimension(self) -> int:
        return self._dimension

    def _features(self, text: str) -> list[tuple[str, float]]:
        tokens = _WORD_RE.findall(text.lower())
        features: list[tuple[str, float]] = [
            (f"w:{token}", self._UNIGRAM_WEIGHT) for token in tokens
        ]
        features.extend(
            (f"b:{left}_{right}", self._BIGRAM_WEIGHT)
            for left, right in zip(tokens, tokens[1:], strict=False)
        )
        for token in tokens:
            if len(token) >= 4:
                features.extend(
                    (f"c:{token[i : i + 4]}", self._CHARGRAM_WEIGHT) for i in range(len(token) - 3)
                )
        return features

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self._dimension
        for feature, weight in self._features(text):
            digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self._dimension
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * weight
        return _zero_safe_normalize(vector, seed=f"{self.name}:{text}")

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(str(text)) for text in texts]


def _validate_embedding_payload(
    payload: Any, expected_count: int, *, provider: str
) -> list[list[float]]:
    """Validate an embedding response body and return ``list[list[float]]``."""

    if not isinstance(payload, dict) or not isinstance(payload.get("embeddings"), list):
        raise EmbeddingError(f"{provider} returned a malformed response: missing 'embeddings' list")
    raw_embeddings = payload["embeddings"]
    if len(raw_embeddings) != expected_count:
        raise EmbeddingError(
            f"{provider} returned {len(raw_embeddings)} embeddings for {expected_count} inputs"
        )
    vectors: list[list[float]] = []
    for position, raw in enumerate(raw_embeddings):
        if (
            not isinstance(raw, list)
            or not raw
            or not all(isinstance(value, (int, float)) for value in raw)
        ):
            raise EmbeddingError(f"{provider} returned a malformed embedding at index {position}")
        vectors.append(
            _zero_safe_normalize([float(value) for value in raw], seed=f"{provider}:{position}")
        )
    return vectors


class OllamaEmbeddingProvider(EmbeddingProvider):
    """Embedding provider backed by a local Ollama ``/api/embed`` endpoint."""

    def __init__(self, base_url: str, model: str, timeout: float = 30.0) -> None:
        if not model.strip():
            raise ProviderConfigurationError("Ollama embedding model must not be empty")
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
        self._dimension: int | None = None
        self._client = httpx.Client(timeout=timeout, trust_env=False)

    @property
    def name(self) -> str:
        return f"ollama:{self._model}"

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            self.probe()
        assert self._dimension is not None
        return self._dimension

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        text_list = [str(text) for text in texts]
        if not text_list:
            return []
        url = f"{self._base_url}/api/embed"
        try:
            response = self._client.post(url, json={"model": self._model, "input": text_list})
        except httpx.HTTPError as exc:
            raise EmbeddingError(
                f"Ollama embedding request to {url} failed: {type(exc).__name__}: {exc}"
            ) from exc
        if response.status_code >= 400:
            raise EmbeddingError(
                f"Ollama embedding request to {url} returned HTTP {response.status_code}: {response.text[:300]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise EmbeddingError(
                f"Ollama embedding endpoint {url} returned non-JSON content"
            ) from exc
        vectors = _validate_embedding_payload(
            payload, len(text_list), provider=f"Ollama ({self._model})"
        )
        self._dimension = len(vectors[0])
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class OpenAICompatibleEmbeddingProvider(EmbeddingProvider):
    """Explicit opt-in embedding provider for OpenAI-compatible ``/embeddings`` endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        expected_dimension: int,
        timeout: float = 30.0,
    ) -> None:
        if not base_url or not api_key or not model:
            raise ProviderConfigurationError(
                "OpenAI-compatible embeddings require base_url, api_key and model to be configured explicitly"
            )
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._expected_dimension = expected_dimension
        self._dimension: int | None = None
        self._client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )

    @property
    def name(self) -> str:
        return f"openai_compatible:{self._model}"

    @property
    def dimension(self) -> int:
        if self._dimension is None:
            return self._expected_dimension
        return self._dimension

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        text_list = [str(text) for text in texts]
        if not text_list:
            return []
        url = f"{self._base_url}/embeddings"
        try:
            response = self._client.post(url, json={"model": self._model, "input": text_list})
        except httpx.HTTPError as exc:
            raise EmbeddingError(
                f"OpenAI-compatible embedding request to {url} failed: {type(exc).__name__}: {exc}"
            ) from exc
        if response.status_code >= 400:
            raise EmbeddingError(
                f"OpenAI-compatible embedding request to {url} returned HTTP {response.status_code}: {response.text[:300]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise EmbeddingError(
                f"OpenAI-compatible embedding endpoint {url} returned non-JSON content"
            ) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise EmbeddingError("OpenAI-compatible embedding response is missing the 'data' list")
        ordered = sorted(
            payload["data"], key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0
        )
        vectors = _validate_embedding_payload(
            {"embeddings": [item.get("embedding") for item in ordered if isinstance(item, dict)]},
            len(text_list),
            provider=f"OpenAI-compatible ({self._model})",
        )
        actual_dimension = len(vectors[0])
        if actual_dimension != self._expected_dimension:
            raise ProviderConfigurationError(
                f"OpenAI-compatible embedding model '{self._model}' returned dimension {actual_dimension}, "
                f"but SERVIO_OPENAI_COMPATIBLE_EMBEDDING_DIMENSION={self._expected_dimension}"
            )
        self._dimension = actual_dimension
        return vectors


class SentenceTransformerEmbeddingProvider(EmbeddingProvider):
    """Local sentence-transformers embedder (requires the optional ``servio[local-models]`` extra)."""

    def __init__(self, model_name: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ProviderUnavailableError(
                "sentence-transformers is not installed; install the optional extra with "
                "`pip install 'servio[local-models]'` or choose SERVIO_EMBEDDING_PROVIDER=hashing/ollama"
            ) from exc
        try:
            self._model = SentenceTransformer(model_name)
        except Exception as exc:  # pragma: no cover - depends on local model cache/network
            raise ProviderUnavailableError(
                f"failed to load sentence-transformers model '{model_name}': {type(exc).__name__}: {exc}"
            ) from exc
        self._model_name = model_name
        self._dimension = int(self._model.get_sentence_embedding_dimension())

    @property
    def name(self) -> str:
        return f"sentence_transformers:{self._model_name}"

    @property
    def dimension(self) -> int:
        return self._dimension

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        text_list = [str(text) for text in texts]
        if not text_list:
            return []
        try:
            raw = self._model.encode(text_list, normalize_embeddings=True)
        except Exception as exc:  # pragma: no cover - depends on local model runtime
            raise EmbeddingError(
                f"sentence-transformers encoding failed: {type(exc).__name__}: {exc}"
            ) from exc
        return [[float(value) for value in vector] for vector in raw.tolist()]


# ---------------------------------------------------------------------------
# LLMs
# ---------------------------------------------------------------------------
class LLMProvider(ABC):
    """Abstract text-generation provider used by the orchestrator's intent planner."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Stable provider identifier recorded as the planner mode."""

    @abstractmethod
    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
    ) -> str:
        """Generate a completion for *prompt*."""

    def availability(self) -> tuple[bool, str]:
        """Return ``(available, detail)`` without raising for transport problems."""

        return True, "configured"

    def is_available(self) -> bool:
        """Boolean convenience wrapper around :meth:`availability`."""

        return self.availability()[0]


class OllamaLLMProvider(LLMProvider):
    """LLM provider backed by a local Ollama ``/api/chat`` endpoint."""

    def __init__(self, base_url: str, model: str, timeout: float = 30.0) -> None:
        if not model.strip():
            raise ProviderConfigurationError("Ollama LLM model must not be empty")
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
        self._client = httpx.Client(timeout=timeout, trust_env=False)

    @property
    def name(self) -> str:
        return f"ollama:{self._model}"

    def availability(self) -> tuple[bool, str]:
        url = f"{self._base_url}/api/tags"
        try:
            response = self._client.get(url, timeout=min(self._timeout, 2.0))
        except httpx.HTTPError as exc:
            return False, f"Ollama unreachable at {self._base_url}: {type(exc).__name__}: {exc}"
        if response.status_code >= 400:
            return False, f"Ollama /api/tags returned HTTP {response.status_code}"
        try:
            payload = response.json()
        except ValueError:
            return False, "Ollama /api/tags returned non-JSON content"
        raw_models = payload.get("models", []) if isinstance(payload, dict) else []
        available: list[str] = []
        for item in raw_models:
            if isinstance(item, dict):
                candidate = item.get("name") or item.get("model")
                if isinstance(candidate, str):
                    available.append(candidate)
        if self._model in available:
            return True, f"Ollama model '{self._model}' is ready."
        # Only an untagged model name may resolve to its implicit ':latest' tag.
        if ":" not in self._model and f"{self._model}:latest" in available:
            return True, f"Ollama model '{self._model}:latest' is ready."
        return (
            False,
            f"Ollama model '{self._model}' is not pulled (available: {available[:8] or 'none'})",
        )

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
    ) -> str:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature},
        }
        if json_mode:
            payload["format"] = "json"
        url = f"{self._base_url}/api/chat"
        try:
            response = self._client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"Ollama chat request to {url} failed: {type(exc).__name__}: {exc}"
            ) from exc
        if response.status_code >= 400:
            raise LLMProviderError(
                f"Ollama chat request to {url} returned HTTP {response.status_code}: {response.text[:300]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMProviderError(f"Ollama chat endpoint {url} returned non-JSON content") from exc
        content = data.get("message", {}).get("content") if isinstance(data, dict) else None
        if not isinstance(content, str):
            raise LLMProviderError("Ollama chat response is missing 'message.content'")
        return content


class OpenAICompatibleLLMProvider(LLMProvider):
    """Explicit opt-in LLM provider for OpenAI-compatible ``/chat/completions`` endpoints."""

    def __init__(self, *, base_url: str, api_key: str, model: str, timeout: float = 30.0) -> None:
        if not base_url or not api_key or not model:
            raise ProviderConfigurationError(
                "OpenAI-compatible LLM requires base_url, api_key and model to be configured explicitly"
            )
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._client = httpx.Client(
            timeout=timeout,
            trust_env=False,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )

    @property
    def name(self) -> str:
        return f"openai_compatible:{self._model}"

    def generate(
        self,
        prompt: str,
        *,
        system: str | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
    ) -> str:
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        url = f"{self._base_url}/chat/completions"
        try:
            response = self._client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise LLMProviderError(
                f"OpenAI-compatible chat request to {url} failed: {type(exc).__name__}: {exc}"
            ) from exc
        if response.status_code >= 400:
            raise LLMProviderError(
                f"OpenAI-compatible chat request to {url} returned HTTP {response.status_code}: {response.text[:300]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMProviderError(
                f"OpenAI-compatible chat endpoint {url} returned non-JSON content"
            ) from exc
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError(
                "OpenAI-compatible chat response is missing 'choices[0].message.content'"
            ) from exc
        if not isinstance(content, str):
            raise LLMProviderError("OpenAI-compatible chat response content is not a string")
        return content


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from an LLM response or raise ``LLMResponseError``."""

    if not isinstance(text, str) or not text.strip():
        raise LLMResponseError("LLM response was empty; expected a JSON object")
    stripped = text.strip()
    if stripped.startswith("```"):
        # Drop an opening fence (``` or ```json) and the trailing fence if present.
        stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise LLMResponseError(f"LLM response did not contain a JSON object: {text[:200]!r}")
    candidate = stripped[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise LLMResponseError(
            f"LLM response was not valid JSON ({exc.msg} at position {exc.pos})"
        ) from exc
    if not isinstance(parsed, dict):
        raise LLMResponseError("LLM response JSON must be an object at the top level")
    return parsed


# ---------------------------------------------------------------------------
# Resolution (selection + explicit, reported fallback)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ResolvedEmbeddingProvider:
    """Outcome of embedding provider selection."""

    provider: EmbeddingProvider
    requested: str
    fallback_used: bool = False
    detail: str = ""

    def info(self) -> dict[str, Any]:
        """Secret-free metadata for health output."""

        return {
            "name": self.provider.name,
            "dimension": self.provider.dimension,
            "requested": self.requested,
            "fallback_used": self.fallback_used,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ResolvedLLMProvider:
    """Outcome of LLM provider selection. ``provider is None`` means deterministic planning."""

    provider: LLMProvider | None
    requested: str
    fallback_used: bool = False
    detail: str = ""

    @property
    def mode(self) -> str:
        """Planner mode string recorded on plans and intent plans."""

        return self.provider.name if self.provider is not None else "deterministic"

    def info(self) -> dict[str, Any]:
        """Secret-free metadata for health output."""

        return {
            "name": self.mode,
            "requested": self.requested,
            "fallback_used": self.fallback_used,
            "detail": self.detail,
        }


def _build_ollama_embedding(settings: Settings) -> OllamaEmbeddingProvider:
    return OllamaEmbeddingProvider(
        base_url=settings.ollama_base_url,
        model=settings.ollama_embedding_model,
        timeout=settings.ollama_timeout_seconds,
    )


def resolve_embedding_provider(settings: Settings) -> ResolvedEmbeddingProvider:
    """Select and probe the configured embedding provider.

    A local Ollama (or sentence-transformers) failure falls back to the deterministic
    hashing embedder only when ``allow_deterministic_fallback`` is true; the fallback is
    logged and recorded in the returned metadata. OpenAI-compatible providers never fall
    back: misconfiguration or an unreachable endpoint raises a typed error.
    """

    requested = settings.embedding_provider
    hashing = HashingEmbeddingProvider(settings.hashing_dimension)
    provider: EmbeddingProvider

    if requested == "hashing":
        return ResolvedEmbeddingProvider(
            provider=hashing,
            requested=requested,
            fallback_used=False,
            detail=f"Deterministic hashing embedder selected explicitly ({hashing.name}).",
        )

    if requested == "openai_compatible":
        provider = OpenAICompatibleEmbeddingProvider(
            base_url=settings.openai_compatible_base_url or "",
            api_key=settings.openai_compatible_api_key.get_secret_value()
            if settings.openai_compatible_api_key
            else "",
            model=settings.openai_compatible_embedding_model or "",
            expected_dimension=settings.openai_compatible_embedding_dimension,
            timeout=settings.ollama_timeout_seconds,
        )
        dimension = provider.probe()
        return ResolvedEmbeddingProvider(
            provider=provider,
            requested=requested,
            fallback_used=False,
            detail=f"{provider.name} reachable (dim={dimension}).",
        )

    if requested == "ollama":
        provider = _build_ollama_embedding(settings)
        try:
            dimension = provider.probe()
        except ProviderError as exc:
            if not settings.allow_deterministic_fallback:
                raise ProviderUnavailableError(
                    f"Ollama embedding endpoint is unavailable and deterministic fallback is disabled: {exc.message}",
                    details={
                        "base_url": settings.ollama_base_url,
                        "model": settings.ollama_embedding_model,
                    },
                ) from exc
            detail = (
                f"Ollama embeddings unavailable ({exc.message}); fell back to deterministic {hashing.name}. "
                "Start Ollama and pull the model, or set SERVIO_EMBEDDING_PROVIDER=hashing to make this explicit."
            )
            logger.warning("embedding provider fallback: %s", detail)
            return ResolvedEmbeddingProvider(
                provider=hashing, requested=requested, fallback_used=True, detail=detail
            )
        return ResolvedEmbeddingProvider(
            provider=provider,
            requested=requested,
            fallback_used=False,
            detail=f"{provider.name} reachable (dim={dimension}).",
        )

    if requested == "sentence_transformers":
        try:
            provider = SentenceTransformerEmbeddingProvider(settings.sentence_transformer_model)
            dimension = provider.probe()
        except ProviderError as exc:
            if not settings.allow_deterministic_fallback:
                raise ProviderUnavailableError(
                    f"sentence-transformers embeddings are unavailable and deterministic fallback is disabled: {exc.message}"
                ) from exc
            detail = f"sentence-transformers unavailable ({exc.message}); fell back to deterministic {hashing.name}."
            logger.warning("embedding provider fallback: %s", detail)
            return ResolvedEmbeddingProvider(
                provider=hashing, requested=requested, fallback_used=True, detail=detail
            )
        return ResolvedEmbeddingProvider(
            provider=provider,
            requested=requested,
            fallback_used=False,
            detail=f"{provider.name} reachable (dim={dimension}).",
        )

    # requested == "auto": local Ollama first, deterministic hashing otherwise.
    assert requested == "auto"
    provider = _build_ollama_embedding(settings)
    try:
        dimension = provider.probe()
    except ProviderError as exc:
        detail = f"auto mode: Ollama embeddings unavailable ({exc.message}); using deterministic {hashing.name}."
        logger.warning("embedding provider fallback: %s", detail)
        return ResolvedEmbeddingProvider(
            provider=hashing, requested=requested, fallback_used=True, detail=detail
        )
    return ResolvedEmbeddingProvider(
        provider=provider,
        requested=requested,
        fallback_used=False,
        detail=f"auto mode: {provider.name} reachable (dim={dimension}).",
    )


def resolve_llm_provider(settings: Settings) -> ResolvedLLMProvider:
    """Select the LLM planner provider, checking local Ollama availability.

    Returns ``provider=None`` (deterministic planning) when configured explicitly or when
    a local Ollama endpoint is unavailable and fallback is allowed. OpenAI-compatible
    providers are never silently replaced.
    """

    requested = settings.llm_provider

    if requested == "deterministic":
        return ResolvedLLMProvider(
            provider=None,
            requested=requested,
            fallback_used=False,
            detail="Deterministic rule-based planner selected explicitly.",
        )

    if requested == "openai_compatible":
        provider: LLMProvider = OpenAICompatibleLLMProvider(
            base_url=settings.openai_compatible_base_url or "",
            api_key=settings.openai_compatible_api_key.get_secret_value()
            if settings.openai_compatible_api_key
            else "",
            model=settings.openai_compatible_llm_model or "",
            timeout=settings.ollama_timeout_seconds,
        )
        return ResolvedLLMProvider(
            provider=provider,
            requested=requested,
            fallback_used=False,
            detail=f"{provider.name} configured explicitly (no implicit fallback).",
        )

    assert requested == "ollama"
    provider = OllamaLLMProvider(
        base_url=settings.ollama_base_url,
        model=settings.ollama_llm_model,
        timeout=settings.ollama_timeout_seconds,
    )
    available, detail = provider.availability()
    if available:
        return ResolvedLLMProvider(
            provider=provider, requested=requested, fallback_used=False, detail=detail
        )
    if not settings.allow_deterministic_fallback:
        raise ProviderUnavailableError(
            f"Ollama LLM is unavailable and deterministic fallback is disabled: {detail}",
            details={"base_url": settings.ollama_base_url, "model": settings.ollama_llm_model},
        )
    fallback_detail = (
        f"Ollama LLM unavailable ({detail}); using deterministic rule-based planner. "
        "Start Ollama and pull the model, or set SERVIO_LLM_PROVIDER=deterministic to make this explicit."
    )
    logger.warning("llm provider fallback: %s", fallback_detail)
    return ResolvedLLMProvider(
        provider=None, requested=requested, fallback_used=True, detail=fallback_detail
    )
