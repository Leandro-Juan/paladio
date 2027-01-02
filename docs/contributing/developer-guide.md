# Developer guide and contributing conventions

This guide covers Paladio's codebase layout, non-negotiable engineering and security invariants, scoped test commands, extension recipes, and docs build workflow. For licensing, DCO 1.1 sign-off, and pull request rules, see [CONTRIBUTING.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/CONTRIBUTING.md), [SECURITY.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/SECURITY.md), [ACCESSIBILITY.md](https://github.com/Leandro-Juan/paladio/blob/main/.github/ACCESSIBILITY.md), and the [Code of Conduct](https://github.com/Leandro-Juan/paladio/blob/main/.github/CODE_OF_CONDUCT.md). For local toolchain setup, see [Local development](../getting-started/local-development.md).

## Repository map

| Path | Role & key notes |
| :--- | :--- |
| `cpp_core/` | C++20 TCOPTW/TSPTW & knapsack solver + `pybind11` bindings (**Apache-2.0**, mirrored to [`Leandro-Juan/paladio-core`](https://github.com/Leandro-Juan/paladio-core) by `.github/workflows/sync_core.yml`; keep free of AGPL-only code and `backend/app/` coupling) |
| `backend/app/domain/`, `adapters/`, `infrastructure/`, `application/` | Clean Architecture ports, SQL/in-memory repositories, fare/POI/embedding providers, and taste services |
| `backend/app/swarm/`, `engine/` | 9-node LLM-free LangGraph swarm, 8-stage Itinerary v2 pipeline, deterministic NLP, and Deal Engine |
| `backend/app/mcp/`, `agent/` | FastMCP server (82 tools, `/mcp` HTTP & `stdio`), Tier C confirmation proposals, and optional `TripAgentRunner` (`LLMService`, 13 providers) |
| `backend/app/api/`, `core/`, `db/`, `services/`, `wallet/`, `trip_package/` | FastAPI routes, auth/RBAC/Fernet crypto, Alembic + TimescaleDB/`pgvector` models, `EmbeddingService`, Bookings Wallet, `.trip` packages |
| `frontend/src/`, `tests/`, `public/locales/` | Next.js 16 + React 19 UI, Leaflet map, PWA, Playwright CT & E2E suites, and 11 locale dictionaries |
| `scripts/`, `docs/` | 11-locale i18n validators, installers, demo branch guard, MkDocs portal, and GitHub Wiki sync |

## Non-negotiable engineering and security invariants

Every PR across `backend/`, `cpp_core/`, and `frontend/` is reviewed against these rules:

- **Dynamic data everywhere**: Never add mock fallbacks, hardcoded POI fixtures, or static business tables in production code (`backend/app/`, `frontend/src/`, `cpp_core/src/`). Fail fast when data sources are unavailable; keep fixtures strictly inside `backend/tests/`, `frontend/tests/`, and `cpp_core/tests/`.
- **Zero-legacy architecture**: Do not keep `/api/v1` route aliases, schema synonyms, or compatibility wrappers. Refactor callers across frontend, backend, MCP tools, and tests directly into one contract.
- **Deterministic core vs. optional AI**: Routing, budgeting, arithmetic, and booking OCR/barcode parsing never require an LLM. Semantic search defaults to local CPU ONNX (`fastembed`) via `EmbeddingService` (with 7 optional embedding providers), while only the optional chat assistant uses `LLMService` (13 providers).
- **Mandatory 11-locale i18n**: Wrap every new or edited user-facing string in `useTranslation()` (`t(...)`) and update all 11 files in `frontend/public/locales/` (`ar.json`, `de.json`, `en.json`, `es.json`, `fr.json`, `it.json`, `ja.json`, `ko.json`, `pl.json`, `pt.json`, `zh-CN.json`).
- **Security at every boundary**:
  - Validate payloads with Pydantic before passing data into `paladio_core`.
  - Enforce per-trip RBAC with `assert_trip_access` (`backend/app/core/access.py`) on every trip-scoped API, WebSocket, and MCP endpoint.
  - Validate outbound user/relay URLs against SSRF (blocking loopback, link-local, metadata, and private IPs), guard archive extraction (GTFS, `.pkpass`, `.trip`) against Zip-Slip/path traversal, encrypt sensitive wallet fields via `backend/app/core/wallet_encryption.py`, and render user/external images in the UI through `SanitizedImage` (`frontend/src/components/common/SanitizedImage.tsx`) with `sanitizeHttpImageUrl` / `dataImageToObjectUrl`.
  - Keep `/mcp` HTTP protected by `verify_origin_and_host` (see [Agent & MCP safety](../architecture/agent-and-mcp-safety.md) and [Reverse proxy and security](../self-hosting/reverse-proxy-and-security.md)), and never commit `.env` files, tokens, or real booking data.
- **DCO 1.1, Conventional Commits & branch protection**: Sign every commit (`git commit -s`) and follow Conventional Commits (`release-please` tracks version bumps across 8 extra files via `.github/release-please-config.json`). Pre-commit hooks run `ruff-check`, `ruff-format`, `eslint`, `clang-format`, `validate-locales`, standard hygiene hooks, and `scripts/guard_demo_branch.sh`, which blocks accidental direct commits to `demo` (`.github/workflows/sync-demo.yml` syncs `main` into `demo` automatically).

## Verification, pre-commit, and scoped checks

CI (`.github/workflows/ci.yml`) runs the pinned `ruff` (configured in `ruff.toml`), `clang-format`, `eslint`, `validate_locales.py`, and `mkdocs build --strict` checks alongside C++ CTest (plus ASan/UBSan), backend pytest (against TimescaleDB + `pgvector` and Redis, plus compiled `paladio_core` binding tests), and frontend build + Playwright (`test:ct` and `test:e2e`); locally, these linters and formatters also run through `pre-commit` (`ruff` is not installed by `backend[dev]`). Run scoped checks matching the areas you changed:

```bash
# 1. Pre-commit formatting, lint, and branch guard
pre-commit run --all-files

# 2. C++20 unit tests
cmake -S cpp_core -B cpp_core/build -DPALADIO_BUILD_TESTS=ON
cmake --build cpp_core/build -j"$(nproc)" && ctest --test-dir cpp_core/build --output-on-failure

# 3. C++20 ASan + UBSan check (disable Python bindings so CPython pools don't clash with ASan)
cmake -S cpp_core -B cpp_core/build-asan -DCMAKE_BUILD_TYPE=Debug \
  -DPALADIO_BUILD_TESTS=ON -DPALADIO_ENABLE_SANITIZERS=ON -DPALADIO_BUILD_PYTHON=OFF
cmake --build cpp_core/build-asan --target paladio_tests -j"$(nproc)"
ctest --test-dir cpp_core/build-asan --output-on-failure

# 4. Scoped backend pytest (conftest.py sets MOCK_PALADIO_CORE=1 by default)
(cd backend && pytest tests/test_bridge.py -k test_bridge_64_pois -q)
(cd backend && MOCK_PALADIO_CORE=0 pytest tests/test_bridge.py -k test_bridge_64_pois -q)

# 5. Frontend lint, Playwright component tests, and scoped E2E
(cd frontend && npm run lint && npm run test:ct && npx playwright test tests/e2e/engine.spec.ts)

# 6. 11-locale translation parity & untranslated UI string scan
python3 scripts/i18n/validate_locales.py && python3 scripts/i18n/find_untranslated.py
```

## Common extension recipes

Each subsystem isolates extension points so new capabilities inherit authentication, revision snapshots, and strict validation.

### Adding a new MCP tool and agent toolset entry

1. Implement the async tool inside the matching module under `backend/app/mcp/tools/`, validating trip access with `get_user_context` and `assert_trip_access`, and returning `create_proposal(...)` when Tier C confirmation is required.
2. Export the function in `backend/app/mcp/tools/__init__.py`.
3. Register it in `backend/app/mcp/server.py` with `mcp.tool(name=…, description=…, annotations=make_annotations(read_only=…, idempotent=…, destructive=…))`.
4. Add the tool name to `CORE_TOOLS` or a bucket in `DOMAIN_TOOLSETS` inside `backend/app/agent/toolsets.py` so `TripAgentRunner` loads it dynamically.

### Adding a city transit fare adapter

1. Subclass `BaseFareAdapter` (`backend/app/adapters/fares/base_fare_adapter.py`) following `odpt.py` or `tfl.py`.
2. Return normalized fare quotes with `source_url` provenance and `evidence_hash` digests for `FareResolver` (`backend/app/services/fare_resolver.py`) to persist in `transit_fare_quotes`.

### Adding an embedding or chat LLM provider

1. For semantic search providers, extend `EmbeddingService` (`backend/app/services/embedding_service.py`) and `backend/app/infrastructure/providers/remote_embedding_provider.py`, ensuring outputs stay L2-normalized at 768 dimensions for `pgvector`.
2. For chat assistant providers, extend `LLMService` (`backend/app/services/llm_service.py`).
3. Expose the provider in Settings (`/config` under `frontend/src/components/config/`) and add translated labels across all 11 files in `frontend/public/locales/`.

### Extending `paladio_core` C++20 constraints

1. Add fields to `POI` or `OptimizationConfig` in `cpp_core/include/paladio/engine.hpp` with explicit default values.
2. Enforce the constraint in `cpp_core/src/engine.cpp` without introducing dynamic heap allocations in `SearchState`.
3. Expose matching read/write properties and constructor arguments in `cpp_core/src/bindings.cpp`, update both `cpp_core/src/paladio_core.pyi` and `backend/paladio_core.pyi`, add GoogleTest coverage in `cpp_core/tests/cpp/engine_test.cpp`, and verify with ASan/UBSan plus `MOCK_PALADIO_CORE=0`.

## Building docs locally and syncing the GitHub Wiki

`mkdocs.yml` is the single source of truth for both the GitHub Pages portal and the GitHub Wiki. Pushes to `main` touching `docs/` or `mkdocs.yml` deploy GitHub Pages and run `scripts/sync_wiki.py` automatically via `.github/workflows/docs.yml`.

1. Validate the MkDocs site with `--strict` before committing documentation changes (building into `/tmp` avoids cluttering the workspace):

```bash
.venv/bin/mkdocs build --strict -d /tmp/paladio_mkdocs_verify && rm -rf /tmp/paladio_mkdocs_verify
```

2. To regenerate and push the GitHub Wiki out of band:

```bash
git clone git@github.com:Leandro-Juan/paladio.wiki.git /tmp/paladio_wiki_sync
.venv/bin/python scripts/sync_wiki.py --docs-dir docs --wiki-dir /tmp/paladio_wiki_sync --push
rm -rf /tmp/paladio_wiki_sync
```
