# Security Policy

## Supported Versions

| Version | Supported | Notes |
|---------|-----------|-------|
| 3.0.x   | ✅        | Current stable release line |
| < 3.0   | ❌        | Unsupported; no security patches |

## Reporting a Vulnerability

Security vulnerabilities should be reported privately to the project maintainer
before any public disclosure. This gives us time to assess, patch, and release
a fix.

**Contact:** Mohamed Ibrahim Abdelaziz
**Email:** melsherbiny0924@gmail.com

### What to Include

Please include as much of the following as possible:

- A clear description of the vulnerability and its impact
- Steps to reproduce (including commands, inputs, and configuration)
- The affected component(s) and version(s)
- Any proof-of-concept code or payloads (optional but helpful)
- Suggested remediation, if you have one

### What to Expect

1. **Acknowledgment** within 5 business days.
2. **Initial assessment** within 10 business days.
3. **Status updates** at least every 7 days until resolution.
4. **Public disclosure** only after a fix is released or with your agreement.

We will not ask you to pay a fee or sign an NDA to receive a fix.

## Scope

In scope for security reports:

- Authentication bypass or credential leakage in `src/runtime/policy.py`,
  `src/core/llm_adapter.py`, and `src/composition/executor.py`
- Arbitrary code execution or command injection in any `src/` module
- Path traversal or file disclosure via MCP tools or REST API endpoints
- Denial of service via crafted inputs to `src/retrieval/` or `src/composition/`
- Data leakage between disjoint registries in `src/mcp/sub_agents/registry_agent.py`

Out of scope:

- Issues in third-party dependencies (report directly to the upstream project)
- Issues in the manuscript (`paper/`) or benchmark fixtures
- Social engineering or physical access attacks
- Issues requiring modification of the Servio source code by the reporter

## Secure Development Practices

- All secrets are injected via environment variables (`SERVIO_AUTH_*`).
- No secrets are committed to version control.
- CI runs on Python 3.11 and 3.14 with deterministic providers only
  (no paid APIs, no external network calls).
- Docker images run as a non-root user (UID 10001).
- Optional nginx ingress provides TLS termination and basic authentication
  (`docker/nginx/servio.conf`).

## Disclosure Timeline

We aim to follow a 90-day coordinated disclosure timeline:

| Milestone | Target |
|-----------|--------|
| Initial triage | 5 business days |
| Patch developed and tested | 30 days |
| Fix released (patch version bump) | 60 days |
| CVE assigned and public advisory | 90 days |

Timelines may be extended for complex vulnerabilities with your agreement.

## Acknowledgments

Security researchers who responsibly disclose vulnerabilities will be
acknowledged in the release notes and `CHANGELOG.md` (when published), unless
they prefer to remain anonymous.