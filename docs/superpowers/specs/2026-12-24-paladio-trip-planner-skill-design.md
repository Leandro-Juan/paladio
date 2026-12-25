# Paladio Trip Planner Skill — Design Spec

**Date:** 2026-12-24
**Issue:** #195 (`feat: add standalone Paladio Trip Planner agent skill for Agensi.io and GitHub Releases`)
**Status:** Approved

## 1. Goal & Positioning

Package Paladio's core trip-planning workflow into a standalone, zero-dependency, Apache-2.0 agent skill under `skills/paladio-trip-planner/` for:
- **Agensi.io** (free listing utilizing Agensi's Google Maps, AccuWeather, and Google Trip Destination MCP tools on Agensi's keys so users need no API keys of their own).
- **GitHub Releases** (automatically attached as `paladio-trip-planner.zip` via `release-please.yml` for Claude Code, Cursor, Codex, and compatible agents).

The skill serves as an authentic, high-craft showcase of Paladio's deterministic engineering and funnels interested travelers to self-hosted Paladio (`https://github.com/Leandro-Juan/paladio`) via native `.trip` archive import.

## 2. Package Layout

```text
skills/paladio-trip-planner/
├── LICENSE                         # Apache-2.0
├── SKILL.md                        # agentskills.io / Agensi frontmatter + 6-phase workflow
├── references/
│   ├── agensi-tools.md             # Agensi MCP tool-calling & fallback guide
│   ├── schema.json                 # Formal JSON Schema for candidates.json & itinerary.json
│   └── scoring-rubric.md           # 0–10 Universal Itinerary Realism Rubric
└── scripts/
    ├── optimize_trip.py            # Pure-Python deterministic clustering, knapsack, 2-opt & meals
    ├── validate_itinerary.py       # Self-contained 0–10 Realism Validator
    ├── render_pdf.py               # Pure-Python vector A4 PDF Expedition Dossier
    └── render_dossier.py           # Interactive HTML Workspace + PDF + .ics + native .trip archive

scripts/
└── package_skill.py                # Frontmatter/stdlib/size validator & deterministic zip builder
```

## 3. Core Constraints

- **Zero external runtime dependencies:** Every script under `skills/paladio-trip-planner/scripts/` imports only Python 3.10+ standard library modules (plus sibling scripts). Zero `pip install`, zero compiled binaries.
- **No hardcoded business data or mock fallbacks:** Works dynamically for any city, region, or trip duration on Earth. Scripts fail fast with clear stderr errors on missing required fields (`destination`, `days`, numeric `lat`/`lon`, `name`).
- **Authentic Paladio aesthetic:**
  - HTML Trip Workspace replicates Paladio's `TripWorkspaceHeader` (sticky header with sliding pill tab switcher and `#E2B33C` gold underline), `MinimalistPoiCard` timeline cards, split-pane Leaflet map (with theme-synced Carto tiles + inline SVG fallback when offline), Sandstone & Petrol light theme (`#F5EFEB` / `#FAF6F0` / `#0F4C5C`), Night Flight dark theme (`#081C24` / `#0D2631` / `#14788D`), Costs ledger, 0–10 Audit view, and Editorial Dossier print preview.
  - A4 PDF Expedition Dossier (`render_pdf.py`) mirrors `TripPrintDossier.tsx` using pure PDF 1.4 vector primitives in Sandstone & Petrol colors: cover page with Petrol banner + Gold rule, Mission ID, 4-column Corridor bar, weather strip, 3 financial KPI cards, Realism stamp, barcode stripe, multi-page day-by-day stop cards, transit leg strips, category spend table, and audit diagnostics.
- **Native `.trip` interoperability:** Generated `.trip` files match `backend/app/trip_package/schemas.py` and pass `TripUnpacker.unpack()` and `verify_integrity()` verbatim.

## 4. Dual-Mode Tool Strategy

1. **Agensi MCP (Primary):** Call attached Agensi tools (Google Maps Places/Details/Reviews, AccuWeather forecasts, Google Trip/Destination data) with cost-conscious batching.
2. **Standalone Web Search (Fallback):** When Agensi MCP tools are absent, fall back to the agent's built-in web search/fetch tools to populate the exact same grounded `candidates.json`.

## 5. Release & Packaging Automation

- `scripts/package_skill.py` validates `SKILL.md` frontmatter, scans all script imports via `ast` to guarantee stdlib-only purity, stamps `--version` in memory inside the zipped `SKILL.md`, excludes `__pycache__`/dotfiles, enforces archive size `< 50 MB`, and puts `SKILL.md` at the archive root.
- `.github/workflows/release-please.yml` conditionally builds and uploads `dist/paladio-trip-planner.zip` as a GitHub Release asset whenever `steps.release.outputs.release_created` is true.
- The `.zip` binary is never committed to git.
