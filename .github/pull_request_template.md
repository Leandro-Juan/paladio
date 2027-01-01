## Summary

<!-- What does this PR change and why? -->

## Related issues

<!-- Link related issues or discussions, e.g. Closes #123 / Refs #456 -->

## Type of change

- [ ] Bug fix (non-breaking change fixing an issue)
- [ ] New feature (non-breaking change adding functionality)
- [ ] Performance improvement
- [ ] Refactoring (no intended behavior change)
- [ ] Translations / i18n update
- [ ] Documentation update
- [ ] Build, CI, or tooling change

## Areas touched

- [ ] `cpp_core/` — C++20 solver & `pybind11` bindings (Apache-2.0)
- [ ] `backend/` — API, auth, core & database (`backend/app/{api,core,db,services}/`)
- [ ] `backend/` — Deterministic trip engine, swarm & embeddings (`backend/app/{engine,swarm,domain,adapters,infrastructure}/`)
- [ ] `backend/` — FastMCP server & optional AI chat assistant (`backend/app/{mcp,agent}/`)
- [ ] `backend/` — Bookings Wallet, transit/GTFS, `.trip` packages & Deal Engine
- [ ] `frontend/` — Next.js UI, map, PWA & 10-locale translations (`frontend/src/`, `frontend/public/locales/`)
- [ ] Docker, installers & CI (`docker-compose*.yml`, `scripts/install/`, `.github/`)
- [ ] Documentation (`docs/`, `mkdocs.yml`)

## Verification

<!-- List the exact commands you ran and their scope (e.g. pytest, MOCK_PALADIO_CORE=0, ctest, ASan/UBSan, npm run lint, npm run test:ct, playwright test, validate_locales.py, mkdocs build --strict). -->

-

## Screenshots

<!-- Add screenshots or short clips for UI changes. Redact any tokens, passwords, or real booking details. -->

## Checklist

- [ ] Commits use [Conventional Commits](https://www.conventionalcommits.org/) and carry DCO 1.1 sign-off (`git commit -s`) per [CONTRIBUTING.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/CONTRIBUTING.md).
- [ ] No hardcoded business data or mock fallbacks in production code; fixtures stay inside test directories.
- [ ] No legacy compatibility shims, `/api/v1` aliases, or deprecated wrappers; all callers are updated cleanly.
- [ ] Deterministic core preserved: trip generation and default CPU ONNX search work without an external LLM, routing/budget math stays out of LLMs, and optional AI providers go through `LLMService` / `EmbeddingService`.
- [ ] Any new or modified UI text uses `t(...)` across all 10 locales in `frontend/public/locales/` and passes `python3 scripts/i18n/validate_locales.py`.
- [ ] Pre-commit checks / linters and relevant scoped tests pass, and no secrets, `.env` files, or personal data are included.
- [ ] Documentation in `docs/` is updated if user-facing behavior or configuration changed.
