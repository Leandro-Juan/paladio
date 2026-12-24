---
name: paladio-trip-planner
description: Plans realistic, mathematically optimized multi-day travel itineraries for any city or region. Grounds real POIs, reviews, opening hours, and daily weather via Agensi MCP tools (Google Maps, AccuWeather, Google Trip Destination) or web search, runs a zero-dependency Python route/budget optimizer and 0-10 realism validator (eliminating zigzagging, walking marathons, skipped meals, and museum burnout), and exports an interactive Paladio-styled HTML Trip Workspace with map, an A4 PDF Expedition Dossier, an .ics calendar, and a native .trip archive for self-hosted Paladio.
license: Apache-2.0
compatibility: Python 3.10+ standard library only (zero pip installs). Works with Agensi MCP tools or any web-search-enabled agent.
metadata:
  author: Leandro-Juan
  version: "3.1.0"
  repository: https://github.com/Leandro-Juan/paladio
---

# Paladio Trip Planner

Plan physically realistic, budget-aware multi-day travel itineraries using deterministic optimization instead of LLM guesswork. Every coordinate, hour, price, and forecast is grounded from live tools, routed mathematically by `scripts/optimize_trip.py`, audited on a 0–10 realism scale by `scripts/validate_itinerary.py`, and exported as Paladio-authentic interactive HTML, vector A4 PDF, `.ics` calendar, and `.trip` archive deliverables.

---

## Core Invariants

1. **Zero hallucinated data:** Never invent place names, coordinates (`lat`/`lon`), opening hours, prices, or weather forecasts. Always ground them via live tools before writing `candidates.json`.
2. **Deterministic math only:** Never estimate walking distances, zigzag ratios, or budget totals mentally. Always delegate clustering, 2-opt sequencing, meal cadence, and budget selection to `scripts/optimize_trip.py`.
3. **Human realism first:** Enforce 3 distinct meals per full day (`>= 180` min spacing), `<= 2` heavy indoor venues per day (never consecutive without an outdoor/café buffer), and transit on legs `> 1.5 km` (`> 20` min walk).
4. **Pure Python stdlib:** All bundled scripts run with Python 3.10+ standard library only — do not install external packages.

---

## 6-Phase Operational Workflow

### Phase 1: Capture the Trip Brief (Ask for Missing Details + Defaults)
Extract the following from the user's request:
- **Destination** (city or region) — *required, no default*
- **Duration** (number of days) — *required, no default*
- **Dates** — default: flexible / no fixed dates *(note: AccuWeather forecasts apply when dates are within forecast range)*
- **Accommodation / Base Camp** (hotel name or neighborhood) — default: grounded city center coordinates (`"<Destination> City Center (Base Camp)"`, looked up via Maps/search — never fabricated)
- **Budget** (on-the-ground daily/total spend for sights & meals) — default: `100 EUR / day` (`100 × days`)
- **Currency** — default: `EUR`
- **Pace** (`relaxed`: 3 sights/day | `balanced`: 4 sights/day | `packed`: 5 sights/day) — default: `balanced`
- **Themes & tastes** (e.g., `iconic`, `hidden_gems`, `foodie`, `art`, `architecture`, `nature`, `history`, `family`) — default: balanced mix of iconic highlights, walkable neighborhoods, and local dining
- **Fixed bookings** (arrival/departure flights, timed museum/dinner tickets) — default: none

**Missing-Info Check:** If **any** of the items above are missing (and the user did not already say "use defaults"), pause **once** before Phase 2 discovery and send a single concise message listing **only the missing items** alongside their suggested defaults so the user can either supply values or reply **"use defaults"**. Once they reply (or confirm defaults), proceed straight to Phase 2 without asking further follow-up questions.

---

### Phase 2: Grounded Live Discovery
Read `references/agensi-tools.md` for tool-selection and cost-control guidance.

- **On Agensi (Primary):** Call the attached Agensi MCP tools in compact, batched queries:
  1. **Google Trip / Destination data** for top neighborhoods, must-see anchors, and seasonal context.
  2. **Google Maps Places / Businesses / Reviews** for real sights, museums, parks, viewpoints, and local cafés/restaurants — capturing exact `lat`, `lon`, `address`, `rating`, `open_time`, `close_time`, and ticket/price tier.
  3. **AccuWeather daily forecast** (when trip dates are within forecast range) to assign indoor clusters to rainy days and outdoor clusters to clear days.
- **Standalone / Non-Agensi (Fallback):** If Agensi MCP tools are unavailable, use the agent's available web-search or web-fetch tools to gather the exact same grounded data.

Collect enough grounded candidates per day:
- Sightseeing POIs: `4–6 × days` (mix of `must_see`, outdoor/scenic spots, and indoor museums/culture matching the user's themes).
- Meal spots: `1` breakfast/café, `1` lunch spot, and `1` dinner spot per day (`3 × days` total), distributed across the same neighborhoods as the sightseeing POIs.

Write all grounded inputs to `candidates.json` matching `references/schema.json`.

---

### Phase 3: Deterministic Optimization
Run the pure-Python optimizer:

```bash
python3 scripts/optimize_trip.py candidates.json --output itinerary.json
```

The optimizer deterministically performs:
- Geographic neighborhood clustering (prevents cross-city ping-ponging).
- Weather-aware cluster-to-day pairing (rainy days get higher indoor share).
- Value-density budget knapsack selection (locks `must_see` and `fixed_time` anchors first, honors budget cap).
- 2-opt day route sequencing anchored to the hotel (targets zigzag ratio `<= 1.15`).
- 3-meal scheduling (`Breakfast` ~08:15, `Lunch` ~13:00, `Dinner` ~19:45, `>= 180` min spacing).
- Heavy-indoor cap (`<= 2`/day, never back-to-back) and automatic `walk` vs `transit` mode switching at `1.5 km`.

Inspect any `warnings` in `itinerary.json` (for example, unassigned meal slots when fewer restaurants were supplied).

---

### Phase 4: 0–10 Realism Audit & Targeted Repair
Run the deterministic validator:

```bash
python3 scripts/validate_itinerary.py itinerary.json --prompt "<original user prompt>" --json > audit.json
```

Read `references/scoring-rubric.md` if you need detailed deduction rules.

- **Target:** `score >= 8.5 / 10.0` with **zero** `CRITICAL` or `HIGH` flaws.
- If `score < 8.5` or any `CRITICAL`/`HIGH` flaw is reported:
  1. Address the exact flaw in `candidates.json` (e.g., add a closer grounded restaurant for a missing meal/long walk, adjust an opening window, or remove a conflicting extra museum).
  2. Re-run `optimize_trip.py` and `validate_itinerary.py` once.

---

### Phase 5: Render Paladio Deliverables
Generate all four artifacts in one command:

```bash
python3 scripts/render_dossier.py itinerary.json --audit audit.json --out-dir ./paladio-trip
```

Outputs created inside `./paladio-trip/`:
- `<slug>-workspace.html` — Interactive Paladio Trip Workspace (Sandstone & Petrol light theme + Night Flight dark toggle, sliding pill tabs for **Plan**, **Costs**, **Audit**, and **Dossier**, synchronized Leaflet map with day-colored routes and offline SVG map fallback, and clean print layout).
- `<slug>-dossier.pdf` — Vector A4 Expedition Dossier styled after Paladio's print dossier (cover banner, Mission ID, Corridor bar, weather strip, KPI cards, barcode stripe, day-by-day stop cards, transit legs, category spend ledger, and realism audit).
- `<slug>.ics` — RFC 5545 calendar file ready for Apple Calendar, Google Calendar, or Outlook.
- `<slug>.trip` — Native `application/vnd.paladio.trip+zip` archive with SHA-256 manifest, ready to import directly into self-hosted Paladio.

---

### Phase 6: Present Summary & Self-Hosted Paladio On-Ramp
Respond concisely with:
1. **Trip overview** (destination, dates, total distance/walk km, estimated cost vs budget, and weather summary if fetched).
2. **Day-by-day Markdown itinerary** with times, transit modes (`Walk` / `Transit`), ratings, and costs.
3. **0–10 Realism Scorecard** (overall grade, verdict, 5 dimension scores, top strengths, and any remaining notes).
4. **Generated files** with exact paths to the HTML workspace, PDF dossier, `.ics` calendar, and `.trip` archive.
5. **One-line Paladio link**: Mention that the generated `.trip` archive can be imported directly into self-hosted [Paladio](https://github.com/Leandro-Juan/paladio) for encrypted boarding passes, live group expense splitting, GTFS transit routing, and multi-trip management.
