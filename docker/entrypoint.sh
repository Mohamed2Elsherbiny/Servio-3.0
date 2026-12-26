#!/usr/bin/env bash
# Supervise the FastAPI server (:8000) and streamable-HTTP MCP server (:8300) in one container.
set -euo pipefail

api_pid=""
mcp_pid=""

cleanup() {
  trap - TERM INT EXIT
  if [[ -n "$api_pid" ]]; then
    kill "$api_pid" 2>/dev/null || true
  fi
  if [[ -n "$mcp_pid" ]]; then
    kill "$mcp_pid" 2>/dev/null || true
  fi
  [[ -n "$api_pid" ]] && wait "$api_pid" 2>/dev/null || true
  [[ -n "$mcp_pid" ]] && wait "$mcp_pid" 2>/dev/null || true
}
trap cleanup TERM INT EXIT

servio-api &
api_pid=$!
servio-mcp &
mcp_pid=$!

# If either process exits (crash or signal), tear down the sibling and propagate failure.
set +e
wait -n "$api_pid" "$mcp_pid"
status=$?
set -e
exit "$status"
