# ADR 0003: Hard Constraints Precede Semantic Ranking

## Status

Accepted.

## Decision

For a request `q` and candidate set `S`, select only `S_valid = {s in S | H_i(s,q)=1 for all i}`
before applying any rank policy.

## Rationale

Semantic or performance score must not compensate for privacy, residency, authorization,
latency, or other hard operational requirements.
