# FastAPI REST API reference

Paladio's FastAPI gateway (`backend/app/main.py`) serves 185 HTTP `@router` bindings and 2 `@router.websocket` bindings (187 total across 16 router modules, including `backend/app/agent/api.py`, `backend/app/api/websockets.py`, and `backend/app/api/guardian.py`, plus `GET /health` and the `/mcp` FastMCP mount) with automatic interactive OpenAPI docs at `/docs` and `/redoc`.

## Authentication and authorization model

Protected HTTP endpoints accept `Authorization: Bearer <jwt>` signed with HS256 (`JWT_SECRET_KEY`). WebSocket endpoints additionally accept `?token=<jwt>` query parameters (and `paladio_token` / `access_token` cookies or `Authorization: Bearer` headers on `WS /api/ws/trip-agent/{trip_id}`, or an optional JSON `"token"` field on `WS /api/ws/stream`).

- **Public bootstrap**: `GET /health`, `GET /api/auth/setup-status`, `POST /api/auth/setup` (valid only when zero users exist), `POST /api/auth/login`, and `POST /api/auth/register` (auto-admin if zero users exist; otherwise gated by `ALLOW_PUBLIC_REGISTRATION`).
- **Role tiers**: Standard users hold `get_current_user`; system infrastructure routes enforce `get_current_admin_user` (`role == "admin"`).
- **Trip RBAC**: Trip routes check `assert_trip_access(user, trip_id, required_level, db)` (`VIEWER` < `EDITOR` < `OWNER`). Unowned local trips (`user_id IS NULL`) allow owner access in sovereign single-user setups.

## Health, authentication, and user profiles

Manage initial admin setup, token login, collaborator lookup, user provisioning, and taste profile exports.

| Method & Path | Access | Description |
| :--- | :--- | :--- |
| `GET /health` | Public | Container healthcheck returning `{"status": "ok", "service": "Paladio Gateway"}` |
| `GET /api/auth/setup-status` | Public | Returns whether initial admin setup at `/setup` is required |
| `POST /api/auth/setup` | Public (0 users) | Creates initial master administrator account and returns JWT |
| `POST /api/auth/register` | Gated | Registers first admin or public user when `ALLOW_PUBLIC_REGISTRATION=true` |
| `POST /api/auth/login` | Public | Authenticates username or email with PBKDF2-SHA256 and issues JWT |
| `GET /api/users/collaborators/options` | Optional user | Lists eligible Paladio accounts to invite onto trips |
| `GET /api/users/`, `POST /api/users/` | Admin | Lists or creates user accounts |
| `PATCH /api/users/{user_id}`, `DELETE /api/users/{user_id}` | Admin | Updates role, active state, currency, or deletes a user |
| `GET /api/users/me`, `PATCH /api/users/me` | User | Reads or updates current account profile, avatar, and password |
| `PUT /api/users/me/preferences` | User | Updates preferences (locale, currency, units, clock, holidays, taste tags) |
| `GET /api/users/me/embedding`, `PUT /api/users/me/embedding` | User | Reads or updates the user's 768-D semantic taste vector |
| `GET /api/users/me/taste`, `POST /api/users/me/taste/reset`, `DELETE /api/users/me/taste` | User | Exports, resets to neutral, or purges stored taste history |

## Trips, revisions, participants, expenses, photos, and `.trip` packages

Core trip endpoints mount under `/api/trips` (`backend/app/api/trips.py`, with `collections_router` and `tickets_router` included under the same prefix).

| Method & Path | Access | Description |
| :--- | :--- | :--- |
| `POST /api/trips/generate` | Optional user | Starts a background LangGraph trip generation job and returns HTTP `202` (`TripGenerationJobResponse`, identifier field `id`) |
| `GET /api/trips/generation-jobs`, `GET /api/trips/generation-jobs/{job_id}` | Optional user | Lists active/recent generation jobs or polls a specific job |
| `POST /api/trips/generation-jobs/{job_id}/resume`, `POST .../cancel`, `POST .../acknowledge` | Optional user | Resumes a paused HITL interrupt, cancels, or acknowledges a generation job |
| `POST /api/trips/`, `GET /api/trips/` | Optional user | Creates a Blank or configured trip; lists trips |
| `GET /api/trips/dashboard/summaries` | User | Returns compact dashboard trip summaries (optional `include_proposals`, `include_itinerary_pois`) |
| `GET /api/trips/dashboard/recommendations` | User | Returns ranked dashboard POI recommendations (`limit`, default `200`, max `1000`) |
| `GET /api/trips/{trip_id}`, `PUT /api/trips/{trip_id}`, `DELETE /api/trips/{trip_id}` | Optional user / Editor / Owner | Fetches (household universal read), updates, or deletes an expedition |
| `POST /api/trips/{trip_id}/reoptimize` | Editor | Invokes C++20 `solve_tsptw` (with `solve_tsp_tour` fallback) on the itinerary |
| `POST /api/trips/{trip_id}/shift-dates`, `POST /api/trips/{trip_id}/duplicate` | Editor | Shifts trip dates or clones an expedition |
| `POST /api/trips/{trip_id}/upgrade-transit` | Editor | Replaces estimated legs with compiled GTFS + Valhalla transit connections |
| `POST /api/trips/scan-boarding-pass` | Public | Scans PDF/image/`.pkpass`/text flight or hotel confirmations via BCBP and OCR |
| `POST /api/trips/expenses/scan-receipt`, `POST /api/trips/{trip_id}/expenses/scan-receipt` | Optional user / Editor | Scans receipt images or PDFs for merchant, amount, currency, and date |
| `GET/POST /api/trips/{trip_id}/participants`, `DELETE /api/trips/{trip_id}/participants/{participant_id}` | Viewer / Editor | Manages Crew Roster participants |
| `GET/POST /api/trips/{trip_id}/expenses`, `PUT/DELETE /api/trips/{trip_id}/expenses/{expense_id}` | Viewer / Editor | Manages shared expenses and splits |
| `GET /api/trips/{trip_id}/settlement` | Viewer | Computes net balances and simplified settlement transfers |
| `POST /api/trips/{trip_id}/photos`, `GET /api/trips/{trip_id}/photos/{photo_id}`, `DELETE /api/trips/{trip_id}/photos/{photo_id}` | Editor / Public / Editor | Uploads or deletes trip gallery photos (RBAC-protected); serves photo bytes directly for browser `<img>` tags |
| `GET /api/trips/{trip_id}/export`, `POST /api/trips/import` | Viewer / Optional user | Exports (`full_vault` or `community_shareable`) or imports `.trip` ZIP packages |
| `GET /api/trips/{trip_id}/revisions` | Viewer | Lists immutable itinerary revision snapshots |
| `POST /api/trips/{trip_id}/revisions/{revision_id}/revert`, `POST /api/trips/{trip_id}/revisions/{target_revision}/restore` | Editor | Reverts a specific revision diff or restores a historical revision snapshot |

## Saved collections and Bookings Wallet (`tickets`)

Global and trip-scoped bookmark collections plus encrypted wallet tickets share the `/api/trips` prefix.

| Method & Path | Access | Description |
| :--- | :--- | :--- |
| `GET/POST /api/trips/saved-collections`, `PUT/DELETE /api/trips/saved-collections/{collection_id}` | Optional user | Manages global reusable POI collections (`trip_id IS NULL`) |
| `POST/PATCH/DELETE /api/trips/saved-collections/{collection_id}/items[/{poi_id}]` | Optional user | Adds, updates visit status, or removes POIs in global collections |
| `POST /api/trips/saved-collections/{collection_id}/import` | Optional user | Imports GPX, KML, KMZ, or Google Maps lists into a global collection |
| `GET/POST /api/trips/{trip_id}/collections`, `PUT/DELETE /api/trips/{trip_id}/collections/{collection_id}` | Viewer / Editor | Manages trip-scoped collections |
| `POST/PATCH/DELETE /api/trips/{trip_id}/collections/{collection_id}/items[/{poi_id}]` | Editor | Adds, edits, or removes trip collection stops |
| `POST /api/trips/{trip_id}/collections/{collection_id}/import` | Editor | Imports GPX/KML/KMZ/Google Maps places into a trip collection |
| `GET /api/trips/{trip_id}/pois/{poi_id}/collections`, `POST /api/trips/{trip_id}/pois/{poi_id}/toggle` | Viewer / Editor | Lists POI collection memberships or toggles bookmark state |
| `GET/POST /api/trips/{trip_id}/tickets`, `GET /api/trips/{trip_id}/tickets/suggestions` | Viewer / Editor | Lists/creates tickets and suggests unlinked itinerary anchors |
| `GET/PUT/DELETE /api/trips/{trip_id}/tickets/{ticket_id}` | Viewer / Editor | Reads, updates, or deletes an encrypted ticket |
| `POST /api/trips/{trip_id}/tickets/sync`, `POST /api/trips/{trip_id}/tickets/scan` | Editor | Syncs wallet anchors into the itinerary or scans ticket files |
| `POST /api/trips/{trip_id}/tickets/{ticket_id}/scan-update` | Editor | Re-scans an uploaded document into an existing ticket |
| `POST /api/trips/{trip_id}/tickets/{ticket_id}/attachments`, `GET .../attachments/{attachment_id}`, `DELETE .../attachments/{attachment_id}` | Editor / Viewer / Editor | Uploads, streams, or deletes stored ticket PDF, image, or `.pkpass` attachments |
| `POST /api/trips/{trip_id}/documents/reconcile`, `POST .../documents/reconcile/{run_id}/confirm` | Editor | Batch-uploads 1–10 documents for parallel LangGraph extraction/conflict diff (falls back cleanly when no LLM is configured) and commits selected items |

## Trip Guardian, Trip Agent attachments, and WebSockets

These routes are mounted via `backend/app/api/guardian.py` (prefix `/api`), `backend/app/agent/api.py` (no prefix), and `backend/app/api/websockets.py` (prefix `/api`).

| Method & Path | Access | Description |
| :--- | :--- | :--- |
| `POST /api/trips/{trip_id}/guardian/scan`, `GET /api/trips/{trip_id}/guardian/runs`, `POST .../guardian/runs/{run_id}/resolve` | Editor / Viewer / Editor | Triggers an on-demand Trip Guardian recovery scan, lists workflow runs, and resumes a paused recovery decision (`apply` or `dismiss`) |
| `POST /api/trip-agent/{trip_id}/attachments` | Editor | Uploads PNG, JPEG, WebP, or PDF chat attachments (max 10 MB); returns HTTP `201` with `{"upload_id": ...}` |
| `WS /api/ws/stream` | Optional user | Live swarm/event stream (15s `HEARTBEAT`, Redis `paladio:events`; inbound `ping` and `feedback` actions) |
| `WS /api/ws/trip-agent/{trip_id}` | Viewer (JWT required) | Interactive Trip Agent WebSocket (sends `history` on connect, subscribes to Redis `paladio:trip:{trip_id}`, accepts `AgentClientMessage` commands) |

## Points of interest, locations, transit, weather, currency, and holidays

Geographic discovery, OSM/GTFS dataset pipelines, routing, and auxiliary context endpoints span seven router groups.

| Router Prefix | Key endpoints |
| :--- | :--- |
| **`/api/pois`** | `GET /search`, `POST /city/{city}/download` (alias `POST /{city}/download`), `GET /city/{city}/status`, `POST /batch-photos`, `GET /check-duplicate`, `GET /{poi_id}`, `POST ""`, `PUT /{poi_id}`, `POST /{poi_id}/translate`, `DELETE /{poi_id}` |
| **`/api/locations`** | `GET /search` (cities and nearest airports), `GET /resolve-airport`, `GET /hotels`, `GET /reverse`, `GET /places` |
| **`/api` (Transit)** | `GET /trips/{trip_id}/transit/{availability,nearby,lines,lines/{line_id},stations/{station_id},stations/{station_id}/departures}`, `POST /trips/{trip_id}/transit/directions` (`Viewer` RBAC via `assert_trip_access`), `GET /transit/{city}/{map-stations,stations/{station_id},stations/{station_id}/departures,lines/{line_id}}`, `POST /transit/directions` |
| **`/api/trips` (City/GTFS Ops)** | `GET /transit-status`, `GET /{trip_id}/transit-status`, `GET /transit/planned-status`, `POST /transit/sync-planned`, `GET /transit/registry`, `POST /transit/compile`, `DELETE /transit/{city}`, `DELETE /city/{city}/pois` (alias `DELETE /pois/{city}`), `POST /city/{city}/pois/download` (alias `POST /pois/{city}/download`) |
| **`/api/currency`** | `GET /rates` (live FX rates), `GET /destination-currency` |
| **`/api/calendar`** | `GET /holidays` (statutory public holidays), `GET /countries` |
| **`/api/weather`** | `GET /forecast` (Open-Meteo weather + AQI + seasonal climate) |

## Route monitoring (`/api/market`) and system administration (`/api/system`)

Deal telemetry routes run under `/api/market` (local self-hosted optional/open access), while `/api/system` enforces admin access for config/secret writes and infrastructure actions (with user-level access on `GET /update/status`, `GET /llm/config`, `GET /embeddings/config`, `POST /taste-profile/reset`, and optional-user access on `GET /llm-capabilities`, `GET /taste-profile`, and `GET /settings/{engine,swarm}`).

| Router Prefix | Key endpoints |
| :--- | :--- |
| **`/api/market`** | `GET /summary`, `GET/POST /routes`, `PATCH/DELETE /routes/{route_id}`, `POST /routes/{route_id}/scan`, `GET /routes/{route_id}/history`, `POST /routes/{route_id}/backfill`, `GET /routes/{route_id}/corpus`, `GET /routes/{route_id}/lodging`, `GET /routes/{route_id}/calendar`, `GET /routes/{route_id}/stats`, `GET /routes/{route_id}/events`, `GET /deals`, `GET /routes-best-deals`, `GET /routes/{route_id}/deals`, `POST /deals/{deal_id}/discard`, `POST /deals/{deal_id}/feedback`, `GET /providers/health`, `GET /telemetry/daily-report`, `POST /holiday-matches` |
| **`/api/system`** | `GET /update/status`, `POST /update/{config,check,download}`, `GET/POST /llm/config`, `GET /llm-capabilities`, `POST /llm/{test,unload,models}`, `DELETE /llm/provider/{provider}`, `GET/POST /embeddings/config`, `POST /embeddings/{test,models}`, `DELETE /embeddings/provider/{provider}`, `GET/POST /settings/{domain}` (`engine`, `swarm`, `vault`, `notifications`), `POST /photo-sync/{test,sync-all}`, `POST /notifications/{test,relay}`, `GET/POST /secrets`, `DELETE /secrets/{secret_type}`, `POST /secrets/test/{secret_type}`, `GET /taste-profile`, `POST /taste-profile/reset`, `POST /deals/sweep`, `POST /vault/snapshot`, `POST /cache/purge` |
