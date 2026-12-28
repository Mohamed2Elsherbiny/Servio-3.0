"""Qdrant-backed vector store with disjoint per-registry collections.

Each registry owns its own Qdrant collection (named from the collection prefix,
registry id, embedding provider and dimension), so a ``registry_agent`` can only ever
query its own domain index. The store supports three Qdrant deployment modes:

* ``memory`` - embedded in-process Qdrant (default for tests / local dev),
* ``path``   - embedded on-disk Qdrant (persistent without Docker),
* ``server`` - remote Qdrant server (Docker Compose).

All Qdrant failures are surfaced as typed :class:`IndexingError` exceptions.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from servio.core.exceptions import IndexingError, ServioError
from servio.retrieval.aspect_parser import aspects_summary

if TYPE_CHECKING:
    from collections.abc import Sequence

    from servio.core.llm_adapter import EmbeddingProvider
    from servio.core.models import ServiceRecord

VectorStoreMode = Literal["memory", "path", "server"]

_POINT_NAMESPACE = uuid5(NAMESPACE_URL, "https://servio.dev/qdrant/points")


@dataclass(frozen=True)
class VectorSearchHit:
    """One dense-vector search hit: service id, cosine similarity mapped to [0, 1], payload."""

    service_id: str
    score: float
    payload: dict[str, Any] = field(default_factory=dict)


def clamp_cosine(score: float) -> float:
    """Map a cosine similarity into [0, 1] (negative similarity means unrelated -> 0)."""

    return max(0.0, min(1.0, float(score)))


def point_id_for(registry_id: str, service_id: str) -> str:
    """Deterministic Qdrant point id for a registry service."""

    return str(uuid5(_POINT_NAMESPACE, f"{registry_id}/{service_id}"))


def build_collection_name(
    prefix: str, registry_id: str, embedding_name: str, dimension: int
) -> str:
    """Build a deterministic, Qdrant-safe collection name scoped to registry + embedder."""

    raw = f"{prefix}_{registry_id}_{embedding_name}_{dimension}"
    digest = hashlib.blake2b(raw.encode("utf-8"), digest_size=6).hexdigest()
    sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", raw).strip("_") or "servio"
    if len(sanitized) > 180:
        sanitized = sanitized[:170]
    return f"{sanitized}_{digest}"


def build_service_search_text(record: ServiceRecord) -> str:
    """Build the text that is embedded and lexically scored for a service.

    Combines service metadata, endpoint summaries/descriptions, operation and field
    names (plus their descriptions), and a natural-language rendering of aspects.
    """

    parts: list[str] = [
        record.name,
        record.service_id.replace("-", " "),
        record.description,
        " ".join(record.tags),
    ]
    for endpoint in record.endpoints:
        parts.append(endpoint.searchable_text())
        parts.append(f"{endpoint.method} {endpoint.path}")
        for schema_field in (*endpoint.input_fields, *endpoint.output_fields):
            parts.append(
                f"{schema_field.name.replace('_', ' ')} {schema_field.name} {schema_field.description}"
            )
    aspects = record.aspects
    parts.append(
        f"authentication {aspects.authentication.value} data format {aspects.data_format.value} payload"
    )
    parts.append(
        "idempotency idempotent enabled"
        if aspects.idempotency
        else "idempotency not idempotent disabled"
    )
    parts.append(f"rate limit {aspects.rate_limit} requests per minute quota")
    parts.append(f"{aspects.latency_tier.value} latency tier response time")
    if aspects.compliance:
        parts.append(f"compliance compliant with {' '.join(aspects.compliance)}")
    return " ".join(part for part in parts if part)


class QdrantVectorStore:
    """Thin, thread-safe wrapper around ``QdrantClient`` with typed errors."""

    def __init__(
        self,
        *,
        mode: VectorStoreMode = "memory",
        url: str | None = None,
        path: str | Path | None = None,
    ) -> None:
        self.mode: VectorStoreMode = mode
        self._lock = threading.RLock()
        if mode == "memory":
            self._client = QdrantClient(location=":memory:", timeout=10)
        elif mode == "path":
            if path is None:
                raise IndexingError("qdrant path is required when vector store mode is 'path'")
            target = Path(path)
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise IndexingError(
                    f"Unable to create Qdrant data directory {target}: {exc}"
                ) from exc
            self._client = QdrantClient(path=str(target), timeout=10)
        elif mode == "server":
            if not url:
                raise IndexingError("qdrant_url is required when vector store mode is 'server'")
            self._client = QdrantClient(url=url, timeout=10, prefer_grpc=False)
        else:
            raise IndexingError(f"Unsupported Qdrant store mode: {mode!r}")

    def _call(self, operation: str, func: Any) -> Any:
        try:
            with self._lock:
                return func()
        except ServioError:
            raise
        except Exception as exc:  # external boundary: wrap every Qdrant/transport failure
            raise IndexingError(
                f"Qdrant operation '{operation}' failed: {type(exc).__name__}: {exc}",
                details={"operation": operation, "mode": self.mode},
            ) from exc

    def collection_exists(self, collection: str) -> bool:
        """Return True when *collection* exists in Qdrant."""

        return bool(
            self._call("collection_exists", lambda: self._client.collection_exists(collection))
        )

    def ensure_collection(self, collection: str, dimension: int) -> None:
        """Create *collection* with cosine distance if missing; verify dimension if present."""

        if dimension <= 0:
            raise IndexingError(f"vector dimension must be positive (got {dimension})")

        def _ensure() -> None:
            if self._client.collection_exists(collection):
                info = self._client.get_collection(collection)
                vectors = info.config.params.vectors
                size = getattr(vectors, "size", None)
                if size is not None and int(size) != dimension:
                    raise IndexingError(
                        f"Qdrant collection '{collection}' has dimension {size}, but the configured "
                        f"embedding provider produces dimension {dimension}. Use a new collection prefix "
                        "or remove the stale collection."
                    )
                return
            self._client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=dimension, distance=Distance.COSINE),
            )

        self._call("ensure_collection", _ensure)

    def upsert_services(
        self,
        collection: str,
        records: Sequence[ServiceRecord],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        """Upsert service records and their embedding vectors; returns the number of points written."""

        if len(records) != len(vectors):
            raise IndexingError(
                f"records/vectors length mismatch: {len(records)} records vs {len(vectors)} vectors"
            )
        if not records:
            return 0
        dimensions = {len(vector) for vector in vectors}
        if len(dimensions) != 1:
            raise IndexingError(f"inconsistent embedding dimensions in batch: {sorted(dimensions)}")
        dimension = next(iter(dimensions))
        points: list[PointStruct] = []
        for record, vector in zip(records, vectors, strict=True):
            if record.registry != records[0].registry:
                raise IndexingError(
                    "upsert_services received records from multiple registries "
                    f"({records[0].registry!r}, {record.registry!r}); registries must stay disjoint"
                )
            if len(vector) != dimension:
                raise IndexingError("vector dimension mismatch within batch")
            payload: dict[str, Any] = {
                "service_id": record.service_id,
                "registry": record.registry,
                "name": record.name,
                "description": record.description,
                "operations": [endpoint.operation_id for endpoint in record.endpoints],
                "aspects": aspects_summary(record.aspects),
            }
            points.append(
                PointStruct(
                    id=point_id_for(record.registry, record.service_id),
                    vector=[float(value) for value in vector],
                    payload=payload,
                )
            )

        def _upsert() -> None:
            self._client.upsert(collection_name=collection, points=points, wait=True)

        self._call("upsert", _upsert)
        return len(points)

    def search(
        self, collection: str, query_vector: Sequence[float], top_k: int
    ) -> list[VectorSearchHit]:
        """Return the top-k cosine hits in *collection* sorted by descending similarity."""

        if top_k <= 0:
            raise IndexingError(f"top_k must be positive (got {top_k})")
        if not query_vector:
            raise IndexingError("query_vector must not be empty")

        def _search() -> list[VectorSearchHit]:
            if not self._client.collection_exists(collection):
                raise IndexingError(
                    f"Qdrant collection '{collection}' does not exist; index the registry before searching"
                )
            response = self._client.query_points(
                collection_name=collection,
                query=[float(value) for value in query_vector],
                limit=top_k,
                with_payload=True,
                with_vectors=False,
            )
            hits: list[VectorSearchHit] = []
            for point in response.points:
                payload = dict(point.payload or {})
                service_id = payload.get("service_id")
                if not isinstance(service_id, str):
                    raise IndexingError(
                        f"Qdrant point {point.id} in '{collection}' is missing a string 'service_id' payload"
                    )
                hits.append(
                    VectorSearchHit(
                        service_id=service_id,
                        score=clamp_cosine(point.score),
                        payload=payload,
                    )
                )
            hits.sort(key=lambda hit: (-hit.score, hit.service_id))
            return hits

        return self._call("query_points", _search)

    def count(self, collection: str) -> int:
        """Return the exact number of indexed points in *collection*."""

        def _count() -> int:
            if not self._client.collection_exists(collection):
                raise IndexingError(f"Qdrant collection '{collection}' does not exist")
            result = self._client.count(collection_name=collection, exact=True)
            return int(result.count)

        return int(self._call("count", _count))

    def delete_collection(self, collection: str) -> None:
        """Delete *collection* if it exists."""

        def _delete() -> None:
            if self._client.collection_exists(collection):
                self._client.delete_collection(collection)

        self._call("delete_collection", _delete)

    def close(self) -> None:
        """Close the underlying Qdrant client."""

        with self._lock:
            try:
                self._client.close()
            except Exception:  # pragma: no cover - best effort on shutdown
                pass


class MultiRegistryVectorIndex:
    """Owns one Qdrant collection per registry and embeds/indexes their services."""

    def __init__(
        self, store: QdrantVectorStore, *, collection_prefix: str = "servio_services"
    ) -> None:
        self.store = store
        self.collection_prefix = collection_prefix

    def collection_for(
        self, registry_id: str, embedding_provider: EmbeddingProvider, dimension: int | None = None
    ) -> str:
        """Return the collection name for a registry under the given embedding provider."""

        resolved_dimension = dimension if dimension is not None else embedding_provider.dimension
        return build_collection_name(
            self.collection_prefix, registry_id, embedding_provider.name, resolved_dimension
        )

    def index_registry(
        self,
        registry_id: str,
        records: Sequence[ServiceRecord],
        embedding_provider: EmbeddingProvider,
    ) -> str:
        """Embed and upsert all services of one registry into its dedicated collection."""

        for record in records:
            if record.registry != registry_id:
                raise IndexingError(
                    f"record '{record.service_id}' belongs to registry '{record.registry}', "
                    f"not '{registry_id}'; registries must stay disjoint"
                )
        dimension = embedding_provider.dimension
        collection = self.collection_for(registry_id, embedding_provider, dimension)
        self.store.ensure_collection(collection, dimension)
        if not records:
            return collection
        texts = [record.search_text or build_service_search_text(record) for record in records]
        vectors = embedding_provider.embed_documents(texts)
        if not vectors or len(vectors) != len(records):
            raise IndexingError(
                f"embedding provider '{embedding_provider.name}' returned {len(vectors)} vectors "
                f"for {len(records)} services in registry '{registry_id}'"
            )
        actual_dimensions = {len(vector) for vector in vectors}
        if actual_dimensions != {dimension}:
            raise IndexingError(
                f"embedding provider '{embedding_provider.name}' produced dimensions {sorted(actual_dimensions)}, "
                f"but declared dimension {dimension}"
            )
        self.store.upsert_services(collection, records, vectors)
        return collection

    def search(
        self, collection: str, query_vector: Sequence[float], top_k: int
    ) -> list[VectorSearchHit]:
        """Search a single registry collection."""

        return self.store.search(collection, query_vector, top_k)

    def count(self, collection: str) -> int:
        """Count indexed services in a registry collection."""

        return self.store.count(collection)
