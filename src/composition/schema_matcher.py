"""I/O schema matching: JSON Schema flattening, field matching and mapping generation.

Deterministic order of preference for mapping an upstream output field to a target
input field (only type-compatible pairs are considered):

1. ``exact_name``        - leaf names are identical (confidence 1.0)
2. ``name_token_overlap`` - tokens of the two names overlap (e.g. ``valid`` -> ``tax_valid``)
3. ``lexical_synonym``   - symmetric WordNet similarity of humanized leaf names >= threshold
4. ``type_fallback``     - required target field still unmatched: bind the best unused,
   type-compatible source field (confidence 0.5, flagged ``semantic_fallback``) so the
   plan records that the data linkage is best-effort rather than name-based.

All JSON Schemas are checked against JSON Schema Draft 2020-12 before use; unsupported
constructs raise typed errors instead of being silently ignored.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from servio.core.exceptions import (
    SchemaUnsupportedError,
    SchemaValidationError,
    UnsupportedTransformError,
)
from servio.core.models import FieldMapping, FieldSpec, JsonType

if TYPE_CHECKING:
    from collections.abc import Sequence, Set

    from servio.retrieval.wordnet_scorer import WordNetScorer

MappingRule = Literal["exact_name", "name_token_overlap", "lexical_synonym", "type_fallback"]
MappingTransform = Literal["identity", "rename", "cast", "cast_and_rename", "semantic_fallback"]

_JSON_TYPES = frozenset({"string", "number", "integer", "boolean", "object", "array", "null"})
_UNSUPPORTED_KEYWORDS = (
    "oneOf",
    "anyOf",
    "allOf",
    "not",
    "patternProperties",
    "if",
    "then",
    "else",
    "dependentSchemas",
    "$dynamicRef",
    "$dynamicAnchor",
    "unevaluatedProperties",
)
_MAX_REF_DEPTH = 16
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NAME_TOKEN_RE = re.compile(r"[a-z0-9]+")

_RULE_PRIORITY: dict[str, int] = {
    "exact_name": 0,
    "name_token_overlap": 1,
    "lexical_synonym": 2,
    "type_fallback": 3,
}


# ---------------------------------------------------------------------------
# JSON Schema validation / flattening
# ---------------------------------------------------------------------------
def validate_json_schema(schema: Any, *, context: str = "schema") -> None:
    """Validate that *schema* is a legal JSON Schema Draft 2020-12 document."""

    if not isinstance(schema, dict):
        raise SchemaValidationError(
            f"{context} must be a JSON object (got {type(schema).__name__})"
        )
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        location = "/".join(str(part) for part in exc.absolute_path) or "<root>"
        raise SchemaValidationError(
            f"{context} is not a valid JSON Schema (Draft 2020-12): {exc.message} at {location}",
            details={"context": context, "path": location},
        ) from exc


def _resolve_local_ref(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise SchemaUnsupportedError(
            f"only local JSON Pointer $ref values ('#/...') are supported (got {ref!r})"
        )
    node: Any = root
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise SchemaUnsupportedError(f"unresolvable local $ref {ref!r}")
    if not isinstance(node, dict):
        raise SchemaUnsupportedError(f"$ref {ref!r} does not point to a JSON Schema object")
    return node


def _resolve_ref_chain(
    schema: dict[str, Any], root: dict[str, Any], seen: Set[str]
) -> tuple[dict[str, Any], set[str]]:
    """Resolve a chain of local ``$ref`` pointers with cycle detection.

    Returns the resolved schema and the set of refs traversed so far (used to detect
    recursive references in nested properties).
    """

    current = schema
    local_seen = set(seen)
    while "$ref" in current:
        ref = current["$ref"]
        if not isinstance(ref, str):
            raise SchemaUnsupportedError("$ref must be a string")
        if ref in local_seen:
            raise SchemaUnsupportedError(
                f"recursive $ref {ref!r} is not supported by the deterministic schema matcher"
            )
        if len(local_seen) >= _MAX_REF_DEPTH:
            raise SchemaUnsupportedError(f"$ref chain exceeds depth {_MAX_REF_DEPTH} near {ref!r}")
        local_seen.add(ref)
        resolved = dict(_resolve_local_ref(ref, root))
        siblings = {key: value for key, value in current.items() if key != "$ref"}
        unsupported_siblings = [
            key
            for key in siblings
            if key not in {"description", "title", "default", "examples", "$comment"}
        ]
        if unsupported_siblings:
            raise SchemaUnsupportedError(
                f"$ref with sibling keywords {unsupported_siblings} is not supported (ref {ref!r})"
            )
        for key, value in siblings.items():
            resolved.setdefault(key, value)
        current = resolved
    return current, local_seen


def _deref(schema: dict[str, Any], root: dict[str, Any], seen: Set[str]) -> dict[str, Any]:
    return _resolve_ref_chain(schema, root, seen)[0]


def _raise_for_unsupported_keywords(node: dict[str, Any], path: str) -> None:
    for keyword in _UNSUPPORTED_KEYWORDS:
        if keyword in node:
            raise SchemaUnsupportedError(
                f"JSON Schema keyword '{keyword}' at '{path}' is not supported by the deterministic schema matcher"
            )


def flatten_schema_fields(schema: dict[str, Any], *, context: str = "schema") -> list[FieldSpec]:
    """Validate *schema* and flatten its properties into leaf :class:`FieldSpec` objects.

    * nested object properties become dotted paths (``extracted_fields.tax_id``)
    * arrays and free-form objects are kept as single leaf fields
    * a field is required only when it and every ancestor object are required
    """

    validate_json_schema(schema, context=context)
    root, root_seen = _resolve_ref_chain(schema, schema, set())
    if (
        root.get("type") != "object"
        or not isinstance(root.get("properties"), dict)
        or not root["properties"]
    ):
        raise SchemaUnsupportedError(
            f"{context}: root schema must be an object with declared properties "
            f"(got type={root.get('type')!r})"
        )

    fields: list[FieldSpec] = []

    def _emit(
        node: dict[str, Any],
        path_parts: list[str],
        required: bool,
        declared_type: str,
        items_type: str | None,
    ) -> None:
        path = ".".join(path_parts)
        enum_raw = node.get("enum")
        enum_values = list(enum_raw) if isinstance(enum_raw, list) else None
        has_default = "default" in node
        default = copy.deepcopy(node["default"]) if has_default else None
        description = node.get("description", "")
        format_value = node.get("format")
        fields.append(
            FieldSpec(
                path=path,
                name=path_parts[-1],
                type=declared_type,  # type: ignore[arg-type]
                required=required,
                description=description if isinstance(description, str) else "",
                format=format_value if isinstance(format_value, str) else None,
                enum=enum_values,
                default=default,
                has_default=has_default,
                items_type=items_type,
            )
        )

    def _walk(
        node: dict[str, Any], path_parts: list[str], required: bool, seen_refs: Set[str]
    ) -> None:
        resolved, seen_after = _resolve_ref_chain(node, root, seen_refs)
        path = ".".join(path_parts)
        _raise_for_unsupported_keywords(resolved, path)
        declared_type = resolved.get("type")
        if declared_type is None and "properties" in resolved:
            declared_type = "object"
        if declared_type is None:
            raise SchemaUnsupportedError(
                f"{context}: field '{path}' does not declare a JSON Schema 'type'"
            )
        if isinstance(declared_type, list) or declared_type not in _JSON_TYPES:
            raise SchemaUnsupportedError(
                f"{context}: field '{path}' has unsupported type {declared_type!r} "
                "(union/nullable types are not supported)"
            )
        if declared_type == "object":
            properties = resolved.get("properties")
            if isinstance(properties, dict) and properties:
                required_names = set(resolved.get("required") or [])
                for prop_name, prop_schema in properties.items():
                    if not isinstance(prop_schema, dict):
                        raise SchemaUnsupportedError(
                            f"{context}: property '{path}.{prop_name}' must be a JSON Schema object"
                        )
                    _walk(
                        prop_schema,
                        [*path_parts, prop_name],
                        required and prop_name in required_names,
                        set(seen_after),
                    )
                return
            _emit(resolved, path_parts, required, "object", None)
            return
        if declared_type == "array":
            items = resolved.get("items")
            items_type: str | None = None
            if isinstance(items, dict):
                resolved_items, _items_seen = _resolve_ref_chain(items, root, set(seen_after))
                _raise_for_unsupported_keywords(resolved_items, f"{path}[]")
                raw_items_type = resolved_items.get("type")
                if raw_items_type is not None and not isinstance(raw_items_type, str):
                    raise SchemaUnsupportedError(
                        f"{context}: array '{path}' uses unsupported items type {raw_items_type!r}"
                    )
                items_type = raw_items_type
            elif items is not None:
                raise SchemaUnsupportedError(
                    f"{context}: array '{path}' must declare 'items' as a schema object"
                )
            _emit(resolved, path_parts, required, "array", items_type)
            return
        _emit(resolved, path_parts, required, declared_type, None)

    required_fields = set(root.get("required") or [])
    for prop_name, prop_schema in root["properties"].items():
        if not isinstance(prop_schema, dict):
            raise SchemaUnsupportedError(
                f"{context}: property '{prop_name}' must be a JSON Schema object"
            )
        _walk(prop_schema, [prop_name], prop_name in required_fields, set(root_seen))
    return fields


# ---------------------------------------------------------------------------
# Name / type matching primitives
# ---------------------------------------------------------------------------
def name_tokens(name: str) -> list[str]:
    """Split a field name into lowercase tokens (handles snake_case and camelCase)."""

    spaced = _CAMEL_BOUNDARY_RE.sub(" ", name)
    return _NAME_TOKEN_RE.findall(spaced.lower())


def name_token_overlap(source_name: str, target_name: str) -> float:
    """Token-set overlap between two field names in [0, 1].

    Exact token-set equality yields 1.0. Otherwise a containment-heavy blend is used so
    that ``valid`` -> ``tax_valid`` (0.875) outranks ``tax_id`` -> ``tax_valid`` (0.458).
    """

    source_tokens = set(name_tokens(source_name))
    target_tokens = set(name_tokens(target_name))
    if not source_tokens or not target_tokens:
        return 0.0
    if source_tokens == target_tokens:
        return 1.0
    intersection = len(source_tokens & target_tokens)
    if intersection == 0:
        return 0.0
    containment = intersection / min(len(source_tokens), len(target_tokens))
    jaccard = intersection / len(source_tokens | target_tokens)
    return 0.75 * containment + 0.25 * jaccard


def humanize_field_name(name: str) -> str:
    """Turn a field name into space-separated words for WordNet scoring."""

    return " ".join(name_tokens(name))


def type_compatible(source_type: JsonType, target_type: JsonType) -> tuple[bool, bool]:
    """Return ``(compatible, needs_cast)`` for wiring source_type -> target_type."""

    if source_type == target_type:
        return True, False
    if source_type == "integer" and target_type == "number":
        return True, False
    if source_type in {"integer", "number", "boolean"} and target_type == "string":
        return True, True
    return False, False


def cast_value(value: Any, source_type: JsonType, target_type: JsonType) -> Any:
    """Cast a runtime value according to a validated type transition."""

    if source_type == target_type or (source_type == "integer" and target_type == "number"):
        return value
    if target_type == "string":
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return str(value)
        raise UnsupportedTransformError(
            f"cannot cast runtime value of type {type(value).__name__} to string"
        )
    raise UnsupportedTransformError(
        f"no runtime cast is implemented for {source_type} -> {target_type}"
    )


def read_path(payload: dict[str, Any], path: str) -> Any:
    """Read a dotted *path* from a nested payload or raise ``KeyError(path)``."""

    current: Any = payload
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise KeyError(path)
        current = current[part]
    return current


def has_path(payload: dict[str, Any], path: str) -> bool:
    """Return True when the dotted *path* exists in *payload*."""

    try:
        read_path(payload, path)
    except KeyError:
        return False
    return True


def write_path(payload: dict[str, Any], path: str, value: Any) -> None:
    """Write *value* at a dotted *path*, creating intermediate objects.

    Raises ``ValueError`` if an intermediate segment exists but is not an object.
    """

    parts = path.split(".")
    current = payload
    for part in parts[:-1]:
        if part not in current:
            current[part] = {}
        elif not isinstance(current[part], dict):
            raise ValueError(
                f"cannot write nested path '{path}': segment '{part}' is not an object"
            )
        current = current[part]
    current[parts[-1]] = value


# ---------------------------------------------------------------------------
# Matcher
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FieldMatchCandidate:
    """A possible mapping from one source field to a target field."""

    source: FieldSpec
    rule: MappingRule
    confidence: float


@dataclass
class FieldMappingResult:
    """Result of mapping one source schema's fields onto one target schema's fields."""

    mappings: list[FieldMapping] = field(default_factory=list)
    unresolved_required: list[FieldSpec] = field(default_factory=list)


class SchemaMatcher:
    """Deterministic, WordNet-assisted JSON Schema field matcher."""

    def __init__(
        self,
        wordnet: WordNetScorer,
        *,
        name_overlap_threshold: float = 0.75,
        synonym_threshold: float = 0.75,
        optional_confidence_floor: float = 0.70,
        type_fallback_confidence: float = 0.5,
    ) -> None:
        self.wordnet = wordnet
        self.name_overlap_threshold = name_overlap_threshold
        self.synonym_threshold = synonym_threshold
        self.optional_confidence_floor = optional_confidence_floor
        self.type_fallback_confidence = type_fallback_confidence

    def flatten(self, schema: dict[str, Any], *, context: str = "schema") -> list[FieldSpec]:
        """Validate and flatten a JSON Schema into field specs."""

        return flatten_schema_fields(schema, context=context)

    def _lexical_synonym_score(self, source_name: str, target_name: str) -> float:
        source_text = humanize_field_name(source_name)
        target_text = humanize_field_name(target_name)
        forward = self.wordnet.score(source_text, target_text)
        backward = self.wordnet.score(target_text, source_text)
        return min(forward, backward)

    def match_candidates(
        self,
        target: FieldSpec,
        source_fields: Sequence[FieldSpec],
        *,
        include_type_fallback: bool = False,
        exclude_paths: Set[str] = frozenset(),
    ) -> list[FieldMatchCandidate]:
        """Return all viable candidates for *target*, best first.

        Semantic matches (exact name, token overlap, lexical synonym) come first. When
        *include_type_fallback* is true, every other type-compatible, non-excluded source
        field is appended as a ``type_fallback`` candidate (same-type sources first,
        preserving schema declaration order) with confidence 0.5.
        """

        ranked: list[tuple[tuple[Any, ...], FieldMatchCandidate]] = []
        for index, source in enumerate(source_fields):
            if source.path in exclude_paths:
                continue
            compatible, _needs_cast = type_compatible(source.type, target.type)
            if not compatible:
                continue
            best: tuple[MappingRule, float] | None = None
            if source.name.lower() == target.name.lower():
                best = ("exact_name", 1.0)
            else:
                overlap = name_token_overlap(source.name, target.name)
                if overlap >= self.name_overlap_threshold:
                    best = ("name_token_overlap", round(overlap, 4))
                else:
                    synonym = self._lexical_synonym_score(source.name, target.name)
                    if synonym >= self.synonym_threshold:
                        best = ("lexical_synonym", round(0.9 * synonym, 4))
            if best is not None:
                rule, confidence = best
                sort_key = (0, -confidence, _RULE_PRIORITY[rule], index)
                ranked.append(
                    (sort_key, FieldMatchCandidate(source=source, rule=rule, confidence=confidence))
                )
            elif include_type_fallback:
                same_type_rank = 0 if source.type == target.type else 1
                sort_key = (1, same_type_rank, _RULE_PRIORITY["type_fallback"], index)
                ranked.append(
                    (
                        sort_key,
                        FieldMatchCandidate(
                            source=source,
                            rule="type_fallback",
                            confidence=self.type_fallback_confidence,
                        ),
                    )
                )
        ranked.sort(key=lambda item: item[0])
        return [candidate for _, candidate in ranked]

    def make_mapping(
        self,
        source_node_id: str,
        target_node_id: str,
        candidate: FieldMatchCandidate,
        target: FieldSpec,
    ) -> FieldMapping:
        """Build an explicit :class:`FieldMapping` from a chosen candidate."""

        source = candidate.source
        compatible, needs_cast = type_compatible(source.type, target.type)
        if not compatible:  # pragma: no cover - guarded by match_candidates
            raise SchemaUnsupportedError(
                f"cannot map '{source.path}' ({source.type}) to '{target.path}' ({target.type}): incompatible types"
            )
        same_leaf = source.name.lower() == target.name.lower()
        if candidate.rule == "type_fallback":
            if needs_cast:
                transform: MappingTransform = "cast" if same_leaf else "cast_and_rename"
            else:
                transform = "semantic_fallback"
        elif needs_cast:
            transform = "cast" if same_leaf else "cast_and_rename"
        elif source.path == target.path:
            transform = "identity"
        else:
            transform = "rename"
        return FieldMapping(
            source_node_id=source_node_id,
            source_path=source.path,
            source_type=source.type,
            target_node_id=target_node_id,
            target_path=target.path,
            target_type=target.type,
            transform=transform,
            rule=candidate.rule,
            confidence=round(candidate.confidence, 4),
        )

    def build_mappings(
        self,
        *,
        source_node_id: str,
        target_node_id: str,
        source_fields: Sequence[FieldSpec],
        target_fields: Sequence[FieldSpec],
        allow_type_fallback: bool = True,
    ) -> FieldMappingResult:
        """Map all target fields from a single source node's output fields.

        Required fields are processed first and may use a type fallback; optional
        fields are mapped only when a semantic candidate reaches
        ``optional_confidence_floor``. Required fields left without any candidate are
        returned in ``unresolved_required``.
        """

        result = FieldMappingResult()
        fallback_used_sources: set[str] = set()
        ordered_targets = sorted(target_fields, key=lambda spec: (not spec.required,))
        for target in ordered_targets:
            candidates = self.match_candidates(target, source_fields, include_type_fallback=False)
            if not target.required:
                candidates = [
                    c for c in candidates if c.confidence >= self.optional_confidence_floor
                ]
            if candidates:
                result.mappings.append(
                    self.make_mapping(source_node_id, target_node_id, candidates[0], target)
                )
                continue
            if not target.required or not allow_type_fallback:
                if target.required:
                    result.unresolved_required.append(target)
                continue
            fallback_candidates = [
                candidate
                for candidate in self.match_candidates(
                    target,
                    source_fields,
                    include_type_fallback=True,
                    exclude_paths=fallback_used_sources,
                )
                if candidate.rule == "type_fallback"
            ]
            if not fallback_candidates:
                result.unresolved_required.append(target)
                continue
            chosen = fallback_candidates[0]
            fallback_used_sources.add(chosen.source.path)
            result.mappings.append(
                self.make_mapping(source_node_id, target_node_id, chosen, target)
            )
        return result
