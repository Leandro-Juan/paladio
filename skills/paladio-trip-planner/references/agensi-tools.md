# Agensi MCP Tool Strategy & Standalone Fallback

This skill runs cleanly in **dual mode**: with Agensi's managed MCP tools (zero user API keys required) or with any agent's built-in web-search/fetch tools.

---

## 1. Primary Mode: Agensi MCP Tools (`agensi.io/tools`)

When publishing or running this skill on Agensi, attach tools from these three categories:

| Category | Recommended Agensi Tools | What to Extract |
|---|---|---|
| **Places, Coordinates & Reviews** | **Google Maps** (Place Search / Text Search / Place Details / Reviews) | Exact `name`, `lat`, `lon`, `address`, `category`, `rating`, `review_count`, `open_time`, `close_time`, price level / estimated ticket cost, brief review-backed note. |
| **Daily Weather Forecast** | **AccuWeather** (Daily Forecast / 5-Day or 10-Day Forecast) | `date`, `condition` (e.g., Sunny, Light Rain), `temp_min_c`, `temp_max_c`, `precip_prob` (0–100), `indoor_preferred` boolean (`true` when `precip_prob >= 50` or rain/storm). |
| **Destination Overview** | **Google Trip / Destination Data** (Highlights, Neighborhoods, Things to Do) | Iconic must-see anchors, neighborhood clusters, typical dwell duration, and local dining culture. |

### Cost-Conscious Batching (Respect Buyer Per-Call Spend)
On Agensi, buyers approve per-call costs for external API tools. Minimize unnecessary calls:
1. Run **1 destination overview call** to identify the best neighborhoods and anchor themes.
2. Run **2–4 targeted Google Maps searches** grouped by intent (e.g., `"top museums and landmarks in <city>"`, `"parks viewpoints and walking districts in <city>"`, `"best local breakfast bakeries and lunch bistros in <city>"`, `"highly rated dinner restaurants in <city>"`).
3. Fetch **Place Details** only for the shortlisted candidates needed to confirm opening hours and exact coordinates.
4. Run **1 AccuWeather daily forecast call** covering the trip date range (skip if trip dates are outside the forecast window and note clearly in `summary` that weather was out of forecast range).
5. **Never** call paid search tools inside retry loops. If a candidate lacks an exact fee, record a transparent estimated cost from Google Maps `price_level` or mark `0.0` only for genuinely free public spaces (parks, squares, public viewpoints).

### Mapping Agensi Tool Output → `candidates.json`
Normalize every tool response into `references/schema.json`:
- Convert `latitude` / `lng` → `lat` / `lon` (decimal degrees).
- Normalize opening hours to 24-hour `"HH:MM"` (`open_time`, `close_time`).
- Tag indoor/outdoor honestly (`indoor: true` for museums, galleries, covered markets, basilicas, cathedrals, indoor palaces; `false` for parks, plazas, viewpoints, riverfronts, bridges).
- Tag meal spots with `meal_type`: `"breakfast"`, `"lunch"`, or `"dinner"`.
- Store the grounded source in `source` (e.g. `"Google Maps"` or `"Web Search"`) for transparency.

---

## 2. Fallback Mode: Standalone GitHub / Non-Agensi Agents

When Agensi MCP tools are not connected:
1. Use the agent's available web-search or web-fetch tools to gather the exact same grounded attributes (official attraction sites, museum hours, admission fees, OpenStreetMap/Nominatim or verified map coordinates, and public weather forecasts).
2. Explicitly inform the user that standalone web search was used instead of Agensi MCP tools.
3. Still obey the core invariant: **never fabricate coordinates, opening hours, or place names.** If a venue's coordinates cannot be verified, omit it and pick a verified venue instead.
