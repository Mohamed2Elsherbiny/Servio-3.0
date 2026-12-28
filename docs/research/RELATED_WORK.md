# Related References and Projects

**Status date:** 2026-12-27  
**Scope:** Positioning map for Servio 3.0. This document accompanies the manuscript
(`paper/main.tex`, `paper/references.bib`) and records verified research references
and related open-source projects. It does not report benchmark results and does not
imply integration, endorsement, or license compatibility.

**Verification method:** bibliographic metadata was cross-checked against Crossref,
OpenAlex, the arXiv API, ACL Anthology, and official standards/project pages.
Repository URLs and license metadata were checked through the GitHub REST API on
2026-12-27. Licenses and venues can change; re-check them before submission or
reuse. Code-repository licenses do not automatically clear associated datasets; see
`docs/benchmarks/dataset_provenance.md` and `docs/research/NEXT_STEPS.md`.

---

## 1. Research clusters mapped to Servio

| Cluster | Representative verified references | Relation to Servio |
|---|---|---|
| Semantic web service discovery and composition | `owls2004`, `sawsdl2007`, `mcilraith2001`, `paolucci2002`, `wsmo2005`, `rao2005`, `sheng2014`, `bpel2007`, `pautasso2008`, `pautasso2009` | Establishes machine-readable service descriptions and automated composition. Servio replaces a shared global ontology with XSD-validated per-service aspect metadata and deterministic admissibility checks, and adds MCP-oriented execution and governance. |
| Tool use, tool retrieval, and tool-use benchmarks | `toolllm2024`, `apibank2023`, `gorilla2024`, `toollearning2024`, `restgpt2023`, `toolret2025`, `toolrerank2024`, `reinvoke2024`, `bfcl2025`, `taubench2024`, `toolsandbox2025`, `stabletoolbench2024`, `taskbench2024` | Evaluates and improves model-side retrieval, planning, and tool calling. These benchmarks do not validate XSD aspect constraints, compatibility filtering, aspect-adapter weaving, or plan-level approval/prohibition gates. |
| MCP, agent interoperability, and MCP benchmarks | `mcp2025`, `a2a2025`, `mcp_survey2026`, `mcp_interop2025`, `mcp_security2025`, `mcp_governance2026`, `mcp_universe2025`, `mcp_bench2026`, `mcpeval2025`, `mcp_agentbench2026` | Defines discovery/invocation protocols and measures agent task success on MCP servers. Servio adopts MCP as the interoperability boundary and adds deterministic evidence validation, composition, provenance, and execution gates around it. Governance-gap analyses document protocol-level gaps rather than implementing plan-execution gates. |
| Workflow orchestration, agent frameworks, and routing | `airflow2015`, `prefect2018`, `langchain2022`, `llamaindex2022`, `react2023`, `autogen2023`, `multiagent_survey2024`, `wang_agents_survey2024`, `routellm2025`, `frugalgpt2024` | Provides scheduling, agent loops, multi-agent patterns, and model/cost routing. Servio's adaptive routing only orders existing safe fallbacks under process-local feedback and does not weaken hard constraints. |
| Aspect-oriented programming | `kiczales1997`, `kiczales2001` | Supplies the weaving metaphor for cross-cutting concerns. Servio's aspects are XSD-validated contract metadata and edge/node adapters, not language-level join points. |
| Retrieval and ranking foundations | `robertson2009`, `karpukhin2020`, `reimers2019`, `formal2021`, `cormack2009`, `thakur2021`, `miller1995`, `wupalmer1994`, `bird2009` | Grounds lexical, dense, sparse-expansion, and rank-fusion retrieval. Servio uses a fixed weighted fusion (Eq. 1) without learned reranking or reciprocal-rank fusion; its deterministic hashing fallback is lexical/morphological, not a semantic encoder. |
| Governance, policy, and provenance | `nist_ai_rmf2023`, `nist_genai2024`, `eu_ai_act2024`, `owasp_llm2025`, `xacml2013`, `opa2015`, `cedar2024`, `policyascode2025`, `provo2013`, `model_cards2019`, `datasheets2021` | Motivates auditable controls and supplies policy/provenance mechanisms. Servio's gates are deterministic plan-level checks, not a compliance certification, general-purpose policy language, or full PROV-O implementation. |

All citation keys above are defined in `paper/references.bib` and cited in
`paper/main.tex`. Verification identifiers include:

- Semantic web: DOI `10.1007/978-3-540-30581-1_4` (`owls2004`), DOI
  `10.1007/978-3-540-30581-1_5` (`rao2005`), DOI `10.1007/3-540-48005-6_26`
  (`paolucci2002`), DOI `10.3233/APO-2005-000008` (`wsmo2005`), DOI
  `10.1016/j.ins.2014.04.054` (`sheng2014`).
- Tool use and retrieval: arXiv `2307.16789` (`toolllm2024`), DOI
  `10.18653/v1/2023.emnlp-main.187` (`apibank2023`), DOI
  `10.1145/3704435` (`toollearning2024`), DOI
  `10.18653/v1/2025.findings-acl.1258` (`toolret2025`), DOI
  `10.18653/v1/2024.findings-emnlp.270` (`reinvoke2024`), DOI
  `10.18653/v1/2025.findings-naacl.65` (`toolsandbox2025`), DOI
  `10.18653/v1/2024.findings-acl.664` (`stabletoolbench2024`).
- MCP and interoperability: arXiv `2505.02279` (`mcp_interop2025`), DOI
  `10.1145/3796519` (`mcp_survey2026`), arXiv `2511.20920`
  (`mcp_security2025`), arXiv `2606.31498` (`mcp_governance2026`), arXiv
  `2508.14704` (`mcp_universe2025`), arXiv `2508.20453` (`mcp_bench2026`), DOI
  `10.18653/v1/2025.emnlp-demos.27` (`mcpeval2025`), DOI
  `10.1609/aaai.v40i37.40347` (`mcp_agentbench2026`).
- Retrieval, governance, and AOP: DOI `10.1561/1500000019` (`robertson2009`),
  DOI `10.18653/v1/2020.emnlp-main.550` (`karpukhin2020`), DOI
  `10.18653/v1/D19-1410` (`reimers2019`), DOI `10.1145/3649835`
  (`cedar2024`), DOI `10.6028/NIST.AI.100-1` (`nist_ai_rmf2023`), DOI
  `10.6028/NIST.AI.600-1` (`nist_genai2024`), DOI `10.1007/BFb0053381`
  (`kiczales1997`).

---

## 2. Related open-source projects

License values below are the SPDX identifiers reported by the GitHub API on
2026-12-27 unless otherwise noted. `NOASSERTION` or "not detected" means the GitHub
API did not identify a standard license; inspect the repository and dataset terms
directly before reuse. These projects are positioning references, not bundled
Servio dependencies, except where noted.

### 2.1 MCP tooling and gateways

| Project | URL | License reported | Relevance / gap relative to Servio |
|---|---|---|---|
| Model Context Protocol specification | https://github.com/modelcontextprotocol/modelcontextprotocol | NOASSERTION | Protocol specification and documentation; Servio uses MCP as its interoperability boundary and cites the 2025-11-25 revision. Repository terms should be reviewed separately. |
| MCP Python SDK | https://github.com/modelcontextprotocol/python-sdk | MIT | Official Python SDK used by Servio for MCP transport and orchestration. |
| MCP reference servers | https://github.com/modelcontextprotocol/servers | NOASSERTION | Reference MCP servers; check per-server terms. Not used by Servio. |
| FastMCP | https://github.com/jlowin/fastmcp | Apache-2.0 | Python framework for building MCP servers and clients; not used by Servio. |
| mcp-agent | https://github.com/lastmile-ai/mcp-agent | Apache-2.0 | Agent/workflow patterns built on MCP; not used by Servio. Useful comparison for workflow orchestration. |
| IBM MCP Context Forge | https://github.com/IBM/mcp-context-forge | Apache-2.0 | AI gateway, registry, and proxy in front of MCP/A2A/REST APIs; not used by Servio. Comparison for registry/gateway functionality. |
| Microsoft MCP Gateway | https://github.com/microsoft/mcp-gateway | MIT | Reverse proxy and management layer for MCP servers; not used by Servio. |
| Docker MCP Gateway | https://github.com/docker/mcp-gateway | MIT | MCP gateway CLI plugin; not used by Servio. |

### 2.2 Agent protocols and frameworks

| Project | URL | License reported | Relevance / gap relative to Servio |
|---|---|---|---|
| Agent2Agent (A2A) | https://github.com/a2aproject/A2A | Apache-2.0 | Open protocol for communication and interoperability between agentic applications; cited as related protocol work. Not used by Servio. |
| Agent Communication Protocol (ACP) | https://github.com/i-am-bee/acp | Apache-2.0 | Open protocol for communication between AI agents, applications, and humans; not used by Servio. |
| Agent Network Protocol (ANP) | https://github.com/agent-network-protocol/AgentNetworkProtocol | Apache-2.0 | Open protocol for agent communication; not used by Servio. |
| OpenAI Agents SDK | https://github.com/openai/openai-agents-python | MIT | Framework for multi-agent workflows; not used by Servio. |
| AutoGen | https://github.com/microsoft/autogen | CC-BY-4.0 | Multi-agent conversation framework; cited as research background. GitHub reports CC-BY-4.0; verify code and documentation terms before reuse. Not used by Servio. |
| LangChain | https://github.com/langchain-ai/langchain | MIT | LLM application/agent framework; cited in manuscript as background. Not used by Servio. |
| LangGraph | https://github.com/langchain-ai/langgraph | MIT | Agent/workflow graph runtime; not used by Servio. |
| LlamaIndex | https://github.com/run-llama/llama_index | MIT | Data/LLM application framework; cited in manuscript as background. Not used by Servio. |
| CrewAI | https://github.com/crewAIInc/crewAI | MIT | Multi-agent orchestration framework; not used by Servio. |
| Semantic Kernel | https://github.com/microsoft/semantic-kernel | MIT | LLM application integration framework; not used by Servio. |

### 2.3 Workflow orchestration engines

| Project | URL | License reported | Relevance / gap relative to Servio |
|---|---|---|---|
| Apache Airflow | https://github.com/apache/airflow | Apache-2.0 | Programmatic workflow authoring, scheduling, and monitoring; cited as a DAG/orchestration baseline. Not used by Servio. |
| Prefect | https://github.com/PrefectHQ/prefect | Apache-2.0 | Workflow orchestration for Python data pipelines; cited as background. Not used by Servio. |
| Temporal | https://github.com/temporalio/temporal | MIT | Durable workflow execution service; not used by Servio. |

### 2.4 Benchmarks and API corpora

| Project | URL | License reported | Relevance / caveat |
|---|---|---|---|
| ToolBench | https://github.com/OpenBMB/ToolBench | Apache-2.0 | Code repository for the ToolLLM/ToolBench work. Dataset licensing and RapidAPI terms remain a separate gate; do not infer dataset clearance from the code license. |
| Gorilla / BFCL | https://github.com/ShishirPatil/gorilla | Apache-2.0 | Code and leaderboard repository for Gorilla and BFCL. Not used for Servio results. |
| MCP-Universe | https://github.com/SalesforceAIResearch/MCP-Universe | Apache-2.0 | MCP benchmark/framework; cited as related evaluation work. Not used for Servio results. |
| MCP-Bench | https://github.com/Accenture/mcp-bench | not detected | MCP benchmark code/data repository; GitHub API detected no standard license, so verify terms before reuse. Not used for Servio results. |
| MCPEval | https://github.com/SalesforceAIResearch/MCPEval | Apache-2.0 | MCP-based agent evaluation framework; cited as related work. Not used for Servio results. |
| MCPWorld | https://github.com/SAAgent/MCPWorld | MIT | API/GUI/hybrid computer-use benchmark testbed with MCP support; not cited in the manuscript, listed here for future review. |
| MCPSecBench | https://github.com/AIS2Lab/MCPSecBench | MIT | MCP security benchmark and playground; not cited in the manuscript, listed for security-review follow-up. |
| APIs.guru OpenAPI Directory | https://github.com/APIs-guru/openapi-directory | CC0-1.0 | Corpus of real OpenAPI definitions; `NEXT_STEPS.md` notes that per-file provenance varies and it is a supplementary corpus, not a labeled benchmark. |
| OpenAPI Specification | https://github.com/OAI/OpenAPI-Specification | Apache-2.0 | OpenAPI specification repository; Servio consumes OpenAPI contracts. |

### 2.5 Policy, authorization, and integration tooling

| Project | URL | License reported | Relevance / gap relative to Servio |
|---|---|---|---|
| Open Policy Agent (OPA) | https://github.com/open-policy-agent/opa | Apache-2.0 | General-purpose policy engine and Rego language; cited as policy-as-code background. Servio does not embed OPA. |
| Cedar | https://github.com/cedar-policy/cedar | Apache-2.0 | Authorization policy language implementation; cited as related authorization work. Servio does not embed Cedar. |
| Composio | https://github.com/ComposioHQ/composio | MIT | Integration layer for agent toolkits, authentication, and tool search; not used by Servio. |

---

## 3. Evidence boundaries and open verification items

- **No external benchmark result is claimed.** Servio's current numbers come from
  synthetic and local fixtures documented in `RESULTS.md` and
  `docs/benchmarks/BENCHMARK_SUMMARY.md`. Related benchmark projects are cited for
  positioning only and were not executed for this manuscript.
- **No integration is implied.** Listing a project does not mean Servio depends on,
  wraps, or is compatible with it. Servio's runtime dependencies are recorded in
  `pyproject.toml` and `requirements-lock.txt`.
- **Licenses are not legal clearance.** Repository license fields are a starting
  point; dataset terms, model weights, API terms, and redistribution rights require
  separate review. The external-evaluation gates in `paper/GATE_STATUS.md` remain
  blocked until that review is completed and recorded in
  `docs/benchmarks/dataset_provenance.md`.
- **Some related papers are preprints.** Entries cited as arXiv preprints are marked
  as such in `paper/references.bib`; venue status should be re-checked before
  submission. OpenAlex/Crossref metadata was used only when the DOI or venue record
  was verifiable.
- **Potential follow-ups:** inspect MCPWorld and MCPSecBench for future security and
  API/GUI evaluation discussion; evaluate whether an MCP gateway/registry project is
  a meaningful integration comparison; and review per-file licenses before using
  APIs.guru specifications as a corpus.

## 4. Maintenance checklist

1. Verify the DOI resolves and matches title, authors, year, venue, volume, and
   pages (Crossref/OpenAlex or publisher page).
2. For arXiv-only entries, verify the arXiv ID, title, author list, and latest
   version date; record acceptance venue only when independently confirmed.
3. Verify repository URL, project status, and license on the day of entry; do not
   copy license claims from memory.
4. Add the BibTeX entry to `paper/references.bib` and cite it in
   `paper/main.tex` where it supports a specific claim.
5. Rebuild the manuscript and check for undefined citations and BibTeX warnings.
6. Keep benchmark and governance claims bounded by repository evidence; do not
   convert related-work citations into performance or compliance claims.
