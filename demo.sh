#!/usr/bin/env bash
# Servio 3.0 end-to-end demo:
#   natural-language request
#     -> POST /discover  (hybrid semantic + WordNet + aspect ranking with score breakdowns)
#     -> POST /compose   (woven executable DAG plan with field mappings and adapters)
#     -> POST /execute   (deterministic dry_run trace, level by level)
#
# Usage:
#   ./demo.sh [query]
# Environment:
#   SERVIO_API_URL   API base URL (default http://localhost:8000)
#   SERVIO_DEMO_TOP_K  candidates per sub-task (default 3)
#   PYTHON_BIN       python interpreter used for JSON formatting (default python3)

set -euo pipefail

BASE_URL="${SERVIO_API_URL:-http://localhost:8000}"
BASE_URL="${BASE_URL%/}"
QUERY="${1:-Extract text from an uploaded invoice, validate tax ID, and send a summary alert}"
TOP_K="${SERVIO_DEMO_TOP_K:-3}"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  if command -v python >/dev/null 2>&1; then
    PYTHON_BIN="python"
  else
    echo "demo.sh: python3 (or python) is required for JSON formatting" >&2
    exit 1
  fi
fi
if ! command -v curl >/dev/null 2>&1; then
  echo "demo.sh: curl is required" >&2
  exit 1
fi

WORKDIR="$(mktemp -d)"
cleanup() { rm -rf "$WORKDIR"; }
trap cleanup EXIT

print_json() {
  "$PYTHON_BIN" - "$1" <<'PY'
import json, sys
print(json.dumps(json.load(open(sys.argv[1])), indent=2))
PY
}

# Prepare inputs once so compose bindings and execute payloads stay consistent.
"$PYTHON_BIN" - "$QUERY" "$TOP_K" >"$WORKDIR/compose_request.json" <<'PY'
import json, sys
query, top_k = sys.argv[1], int(sys.argv[2])
print(json.dumps({
    "query": query,
    "top_k": top_k,
    "inputs": {
        "content_base64": "ZGVtby1pbnZvaWNlLXBkZg==",
        "recipient": "recipient@example.test",
    },
}))
PY

echo "=============================================================================="
echo " Servio 3.0 demo  |  API: $BASE_URL"
echo " Query: $QUERY"
echo "=============================================================================="

echo
echo "== 1/4 Health =="
curl -fsS "$BASE_URL/health" -o "$WORKDIR/health.json"
print_json "$WORKDIR/health.json"

echo
echo "== 2/4 Hybrid discovery (top_k=$TOP_K per sub-task) =="
curl -fsS -X POST "$BASE_URL/discover" \
  -H "Content-Type: application/json" \
  --data-binary @"$WORKDIR/compose_request.json" \
  -o "$WORKDIR/discover.json"
print_json "$WORKDIR/discover.json"

echo
echo "== 3/4 Woven composition plan (DAG + field mappings + adapters) =="
curl -fsS -X POST "$BASE_URL/compose" \
  -H "Content-Type: application/json" \
  --data-binary @"$WORKDIR/compose_request.json" \
  -o "$WORKDIR/plan.json"
print_json "$WORKDIR/plan.json"

echo
echo "== 4/4 Dry-run execution trace (deterministic mock payloads) =="
"$PYTHON_BIN" - "$WORKDIR/plan.json" >"$WORKDIR/execute_request.json" <<'PY'
import json, sys
plan = json.load(open(sys.argv[1]))
print(json.dumps({
    "plan": plan,
    "dry_run": True,
    "inputs": {
        "content_base64": "ZGVtby1pbnZvaWNlLXBkZg==",
        "recipient": "recipient@example.test",
    },
}))
PY
curl -fsS -X POST "$BASE_URL/execute" \
  -H "Content-Type: application/json" \
  --data-binary @"$WORKDIR/execute_request.json" \
  -o "$WORKDIR/execution.json"
print_json "$WORKDIR/execution.json"

echo
echo "== Summary =="
"$PYTHON_BIN" - "$WORKDIR/plan.json" "$WORKDIR/execution.json" <<'PY'
import json, sys
plan = json.load(open(sys.argv[1]))
execution = json.load(open(sys.argv[2]))["execution"]
print(f"plan {plan['plan_id']}: {len(plan['nodes'])} nodes, {len(plan['edges'])} edges, "
      f"{len(plan['woven_aspects'])} woven aspects, confidence {plan['confidence_score']:.4f}")
print("execution chain: " + " -> ".join(f"{n['id']}:{n['service_id']}" for n in plan["nodes"]))
print(f"execution {execution['execution_id']}: status={execution['status']} "
      f"(dry_run={execution['dry_run']}), nodes="
      + ", ".join(f"{t['node_id']}:{t['status']}" for t in execution["node_traces"]))
PY
