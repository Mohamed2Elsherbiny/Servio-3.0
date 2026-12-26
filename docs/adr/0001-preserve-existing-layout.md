# ADR 0001: Preserve the Existing Package Layout

## Status

Accepted for P0-P3.

## Decision

Keep the `src/` implementation and its `servio` package mapping. Extract or add focused
components only when empirical phases require them. Do not perform a directory-wide move.

## Rationale

A big-bang rewrite would duplicate working FastAPI, MCP, registry, retrieval, composition,
and execution code before validating gaps. Incremental extraction preserves behavior and
allows tests to guard each transformation.
