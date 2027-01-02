# Contributing to Paladio

Thanks for your interest in Paladio, a self-hosted travel planner with a deterministic C++20 route solver. Bug reports, fixes, docs, translations and features are all welcome.

By participating you agree to follow the [Code of Conduct](https://github.com/Leandro-Juan/paladio/blob/main/.github/CODE_OF_CONDUCT.md). See [ACCESSIBILITY.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/ACCESSIBILITY.md) for accessibility standards and reporting, and report security problems privately following [SECURITY.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/SECURITY.md), never in a public issue or PR.

## Before you start

- **Bugs:** search [existing issues](https://github.com/Leandro-Juan/paladio/issues), then open one using the bug template.
- **Questions and ideas:** use [Discussions](https://github.com/Leandro-Juan/paladio/discussions).
- **Larger changes** (new features, new subsystems, contract changes): open an issue or discussion first so we can agree on the approach before you invest time. Unannounced large PRs may be declined.
- Small fixes, typos and translation improvements can go straight to a PR.

This is a small, privately hosted project with one maintainer. Reviews are best effort; please be patient and don't ping repeatedly.

## Licensing and the DCO

Paladio is licensed under the **AGPL-3.0** (see [LICENSE](https://github.com/Leandro-Juan/paladio/blob/main/LICENSE)). The one exception is `cpp_core/`, which is **Apache-2.0** and mirrored to [`paladio-core`](https://github.com/Leandro-Juan/paladio-core). Your contribution is licensed under the license of the files you change. You keep your copyright; there is no CLA.

Every commit must carry a `Signed-off-by` line, certifying the [Developer Certificate of Origin 1.1](https://developercertificate.org/):

```bash
git commit -s -m "fix(solver): handle empty time windows"
```

Forgot? Fix with `git commit --amend -s` (last commit) or `git rebase --signoff main` (a branch). Only submit code you wrote or have the right to submit under these licenses. This includes AI-generated code: you are responsible for it, must understand it, and must be able to explain it in review.

Please keep existing copyright and attribution notices intact, as the AGPL requires.

## Project principles

PRs are reviewed against these rules. The full details are in the [developer guide](https://github.com/Leandro-Juan/paladio/blob/main/docs/contributing/developer-guide.md).

1. **No hardcoded data.** Production code loads data from PostgreSQL, external APIs, user input or runtime calculation. No mock fallbacks or placeholder business data. Fail fast when data is missing. Fixtures belong only in test directories.
2. **No legacy or compatibility shims.** Don't add API aliases, synonym fields or deprecated wrappers. Change the contract and update every caller.
3. **Deterministic core.** Routing, budgeting, arithmetic, and booking OCR/barcode parsing live in the C++ core or deterministic Python, never in an LLM. Semantic search defaults to local CPU ONNX embeddings via `EmbeddingService` (with optional 7-provider remote engines). Trip generation must work without any LLM; only the optional chat agent uses `LLMService`.
4. **i18n for every UI string.** Use `t(...)` and add the key to all 11 files in `frontend/public/locales/` (`ar`, `de`, `en`, `es`, `fr`, `it`, `ja`, `ko`, `pl`, `pt`, `zh-CN`), verified with `python3 scripts/i18n/validate_locales.py`. Machine translation is acceptable; missing keys are not.
5. **Validate at the boundary.** Run Pydantic validation before data reaches the C++ binary, and enforce trip RBAC (`assert_trip_access`) plus SSRF, path-traversal, and XSS safeguards at API/UI boundaries.
6. **Self-hosted first.** Don't add mandatory third-party services, telemetry, or anything that sends user data off the instance without explicit opt-in.

## Development setup

See [Local Development](https://github.com/Leandro-Juan/paladio/blob/main/docs/getting-started/local-development.md). The quickest route:

```bash
git clone https://github.com/<you>/paladio.git && cd paladio
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build
pip install pre-commit && pre-commit install
```

Pre-commit runs `ruff-check`, `ruff-format`, `eslint`, `clang-format`, `validate-locales`, standard YAML/JSON/TOML/conflict/private-key checks, and `scripts/guard_demo_branch.sh`. Python 3.12 and Node 22 are used in CI and Docker; Node and a C++20 toolchain are needed only for frontend or `cpp_core/` work. Don't commit directly to the `demo` branch; `.github/workflows/sync-demo.yml` syncs it from `main`.

## Testing

Run the checks relevant to what you changed, and add or update tests for new behavior:

```bash
# Pre-commit formatting and lint (ruff is not in backend[dev]; run via pre-commit or install ruff separately)
pre-commit run --all-files

# Backend (MOCK_PALADIO_CORE=1 by default in tests/conftest.py; pass MOCK_PALADIO_CORE=0 to test compiled C++ bindings)
(cd backend && pytest tests/<file>.py -k <name> -q)

# C++ core
cmake -S cpp_core -B cpp_core/build -DPALADIO_BUILD_TESTS=ON
cmake --build cpp_core/build -j"$(nproc)" && ctest --test-dir cpp_core/build --output-on-failure

# Frontend & 11-locale i18n parity
(cd frontend && npm run lint && npm run test:ct && npx playwright test tests/e2e/<spec>.spec.ts)
python3 scripts/i18n/validate_locales.py
```

For C++ memory/UB checks, build with `-DPALADIO_ENABLE_SANITIZERS=ON -DPALADIO_BUILD_PYTHON=OFF` (see the [developer guide](https://github.com/Leandro-Juan/paladio/blob/main/docs/contributing/developer-guide.md)). CI (`.github/workflows/ci.yml`) runs lint (`ruff`, `clang-format`, `eslint`), 11-locale i18n parity, `mkdocs build --strict`, C++ CTest (plus ASan/UBSan), backend pytest (plus compiled `paladio_core` binding tests), and frontend build + Playwright (`test:ct` and `test:e2e`) suites on every PR; locally, formatting and linting also run via `pre-commit`. `npm run test:live` hits real external services and is optional.

## Pull requests

1. Fork and branch from `main` (`feat/…`, `fix/…`, `docs/…`).
2. Keep PRs focused: one logical change, no unrelated reformatting.
3. Use [Conventional Commits](https://www.conventionalcommits.org/) (`feat`, `fix`, `docs`, `perf`, `refactor`, `test`, `build`, `ci`). Releases and the changelog are generated from them by release-please.
4. Fill in the PR template, including how you verified the change; add screenshots for UI changes.
5. Make sure CI is green and every commit is signed off.
6. Respond to review comments; stale PRs may be closed after a few weeks without activity.

Never include secrets, personal data, real booking details or `.env` files in commits, issues, logs or screenshots.

## Documentation and translations

Docs live in `docs/` (MkDocs). Update them when behavior changes and verify with `mkdocs build --strict` (pushes to `main` deploy GitHub Pages and sync the GitHub Wiki automatically via `.github/workflows/docs.yml`). Translation fixes to the locale files are very welcome as plain PRs.
