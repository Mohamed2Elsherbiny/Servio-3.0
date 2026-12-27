# Stage 05 Platform Studio Evaluation

The Stage 05 implementation provides thin synchronized surfaces over the canonical
`PlatformGraph`:

- Conversational HTTP builder: `POST /studio/conversation`
- Visual/SDK graph round-trip: `POST /studio/graph`
- Comparison view: `POST /studio/graph/compare`
- Developer manifest export: `POST /studio/graph/export`
- MCP graph composition: `compose_platform_graph`

Run:

```bash
python -m pytest -o addopts='' \
  tests/test_stage05_studio.py \
  tests/test_stage03_composition.py \
  tests/test_mcp_orchestration.py -q
```

Round-trip evidence is fixture-based and verifies graph semantics and plan/export
reconstruction. It does not claim browser UI usability or production deployment parity.
