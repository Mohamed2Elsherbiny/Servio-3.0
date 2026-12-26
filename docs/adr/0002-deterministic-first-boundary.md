# ADR 0002: Deterministic Infrastructure Boundary

## Status

Accepted.

## Decision

LLMs may interpret intent, resolve ambiguity, propose candidates/plans, and generate
explanations. Deterministic code owns retrieval ordering, hard constraint filtering,
schema validation, compatibility checks, plan validation, checkpointing, circuit-breaking,
and telemetry.

## Rationale

This reduces nondeterminism in correctness-critical decisions and preserves reproducible
engineering validation.
