# Security Policy

Paladio is self-hosted software: each operator runs their own instance and holds their own data, including trip details, wallet entries (booking codes, Wi-Fi keys) and any LLM or API keys they configure. We take vulnerabilities seriously and appreciate responsible reports.

## Supported versions

Security fixes are released for the latest release only. Please reproduce on the latest release or on `main` before reporting.

| Version | Supported |
| ------- | --------- |
| 3.2.0   | ✅        | <!-- x-release-please-version -->
| < 3.2.0 | ❌        | <!-- x-release-please-version -->

## Reporting a vulnerability

**Do not open a public issue, discussion or PR for a security problem.**

1. **Preferred:** [report privately through GitHub Security Advisories](https://github.com/Leandro-Juan/paladio/security/advisories/new).
2. **Fallback:** email [l.juanalba@proton.me](mailto:l.juanalba@proton.me) with the subject `[SECURITY] Paladio`.

Please include:

- The affected component (backend API, auth, MCP server, Bookings Wallet, C++ core, swarm/agent, frontend, Docker/Compose or installer) and version or commit.
- A description of the issue and its impact.
- Steps to reproduce or a minimal proof of concept.
- Any suggested fix.

Don't include real personal data or live credentials in the report.

## What to expect

Paladio is maintained by one person, so these are best-effort targets:

| Step                                   | Target                                                   |
| -------------------------------------- | -------------------------------------------------------- |
| Acknowledgement                        | within 48 hours                                          |
| Initial assessment and severity        | within 5 days                                            |
| Fix or mitigation for confirmed issues | critical/high: as fast as possible; others: next release |

We will keep you updated, develop the fix privately, publish a GitHub Security Advisory (with a CVE where warranted) alongside a patched release, and credit you if you wish. We ask for coordinated disclosure: please allow up to **7 days** from your report before publishing details, or until a fix ships, whichever is sooner.

## Scope

**In scope:**

- Authentication and authorization flaws (JWT handling, admin-only endpoints, MCP/API token handling, registration bypass).
- Injection, SSRF, path traversal or archive extraction (GTFS, `.trip`, `.pkpass`), unsafe file upload or attachment handling, ReDoS, XSS/CSRF.
- Exposure or weak protection of stored secrets (Fernet-encrypted wallet codes, provider API keys, backups, and sanitized Shareable `.trip` exports).
- Memory-safety bugs in the C++ core or its pybind11 bindings.
- Insecure defaults in the shipped `docker-compose.yml` and installer.
- Vulnerable dependencies with a demonstrable impact on Paladio.

**Out of scope:**

- Issues that require an already-compromised host, admin account or container.
- Misconfiguration of your own deployment (exposing the instance without TLS or a reverse proxy, binding internal ports with `docker-compose.dev.yml` in production, exposing `/mcp` to the public internet, weak `.env` values, enabling `ALLOW_PUBLIC_REGISTRATION` on the open internet).
- Vulnerabilities in third-party services you connect (LLM or embedding providers, Immich, Synology, transit/price APIs), unless Paladio's use of them is the cause.
- The public demo site (static, sandboxed showcase).
- Denial of service through volumetric traffic, spam, social engineering, physical attacks, and automated scanner output without a demonstrated impact.
- Missing best-practice headers or findings with no practical exploit path.

## Safe harbor

If you act in good faith, test only against your own instance (never against other people's), avoid accessing or destroying other users' data, and give us reasonable time to fix the issue, we will not pursue legal action and will treat your research as authorized.

## Hardening your deployment

- Run behind HTTPS (reverse proxy), don't expose PostgreSQL (`5432`), Redis (`6379`), or Valhalla (`8002`) ports, and keep `/mcp` local.
- Keep `ENVIRONMENT=production`, and back up and protect `.jwt_secret` and `.wallet_key`; losing the wallet key makes stored secrets unrecoverable.
- Leave `ALLOW_PUBLIC_REGISTRATION=false` unless you need it.
- Update regularly; GitHub Security Alerts monitor dependencies, and security fixes ship in versioned releases and container images.

See [Reverse proxy and security](https://github.com/Leandro-Juan/paladio/blob/main/docs/self-hosting/reverse-proxy-and-security.md) and [Self-Hosting configuration](https://github.com/Leandro-Juan/paladio/blob/main/docs/self-hosting/configuration.md) for details.
