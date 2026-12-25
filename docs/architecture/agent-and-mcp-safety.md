# Interactive AI agent and MCP safety model

Paladio exposes 82 trip-manipulation tools over FastMCP (`/mcp` HTTP and `stdio`) and drives the interactive `Plan -> Agent` chat assistant (`TripAgentRunner`) with tiered write confirmations, turn locking, DNS-rebinding checks, and full audit logging.

## Tool execution pipeline and `InstrumentedMCPToolset`

Inside `backend/app/agent/runner.py`, `pydantic_ai.Agent` connects directly to the in-process FastMCP server through `InstrumentedMCPToolset` under a scoped user context (`with_user_context`). Every tool call emits structured WebSocket events (`tool_call`, `tool_result`, `proposal`, `trip_updated`) over `/api/ws/trip-agent/{trip_id}` so the UI shows live progress without polling.

- **Dynamic toolset gating (`backend/app/agent/toolsets.py`)**: Turns start with 21 core tools (`CORE_TOOLS`) to keep context windows small and fast across local and cloud LLMs, dynamically activating up to 9 specialized domain toolsets (`expenses`, `tickets`, `transit`, `collab`, `collections`, `market`, `jobs`, `engine`, `itinerary_advanced`) from message keywords or `load_toolset`. (Note: 3 MCP tools—`create_custom_stop`, `export_trip_package`, `update_trip_details`—are currently omitted from the interactive `filtered_toolset` lists in `toolsets.py`.)
- **90s exclusive turn lock & live cancellation**: Redis key `paladio:agent:lock:{trip_id}` prevents concurrent chat turns on the same trip, while `register_cancel_token` wires an `asyncio.Event` so users can abort mid-stream.

## Safety classification (`Read` / `Tier W` / `Tier J` / `Tier C`)

Tools are annotated with explicit MCP metadata (`readOnlyHint`, `idempotentHint`, `destructiveHint`) and enforced server-side before modifying PostgreSQL.

| Safety tier | Behavior | Representative tools |
| :--- | :--- | :--- |
| **Read & Simulate (`Read`)** | Executes immediately; never mutates DB; wallet secrets masked | `get_trip_overview`, `get_itinerary`, `search_pois`, `what_if`, `compare_metrics`, `list_tickets` |
| **Routine Write (`Tier W`)** | Executes immediately under `EDITOR`/`OWNER` RBAC; itinerary mutations routed through `TripService.apply_mutation` snapshot `trip_revisions`, broadcast `paladio:trip:{trip_id}`, and return an undo token (direct expense/ticket/collection writes commit without `trip_revisions`) | `add_stop`, `move_stop`, `lock_stop`, `set_stop_time`, `optimize_day`, `add_expense`, `create_ticket` |
| **Async Job (`Tier J`)** | Dispatches a background Celery worker task (`EDITOR`/`OWNER` RBAC) and returns a job ID | `request_transit_build` |
| **Confirmation Gate (`Tier C`)** | Unless invoked with `confirmed=true` after approval, stores a Redis proposal (`paladio:proposal:{id}`, `600s` TTL; `ProposalCard` client fallback `300s`) with diff summary and pauses for user `approve` / `reject` | `remove_stop` (locked or flight/hotel anchors), `swap_days`, `remove_day`, `optimize_trip`, `rebalance_days`, `fit_to_budget`, `delete_ticket`, `delete_expense`, `remove_participant`, `change_hotel_anchor`, `update_trip_details` (destination/dates), `export_trip_package` (`community_shareable`) |

## Revision snapshots, audit trail, and HTTP hardening

Every mutation executed through the agent or MCP server stays reversible and cryptographically auditable:

- **Immutable `trip_revisions` & Undo**: Mutating tools record full before/after itinerary snapshots in `trip_revisions`, enabling instant 1-step (`undo_last_change`) or target-revision (`undo_to`) rollbacks.
- **Audit trail (`agent_actions`)**: `backend/app/mcp/audit.py` logs tool invocations with user ID, trip ID, outcome, and SHA-256-hashed arguments without leaking sensitive raw payloads.
- **Network & auth isolation**: `verify_origin_and_host` (`backend/app/mcp/auth.py`) enforces `Host` and `Origin` allowlists (`localhost`, `127.0.0.1`, `0.0.0.0`, `::1`, plus `MCP_ALLOWED_HOSTS`) on Streamable HTTP `/mcp` requests alongside Bearer JWT verification (`PALADIO_API_TOKEN` for `stdio`).

## Multi-Agent Concierge mode (LangGraph Supervisor + Subgraphs)

Alongside single-agent `fast` mode, `Plan -> Agent` supports opt-in **`concierge`** mode (`backend/app/agent/graph/`, documented in full in [LangGraph Agentic Workflows](langgraph-agents.md)):

- **Supervisor & 4 compiled specialist subgraphs**: `supervisor_router_node` routes multi-domain requests via `Command(goto=...)` across `itinerary_specialist`, `transit_weather_specialist`, `budget_expenses_specialist`, and `bookings_collections_specialist`, cutting the average tool surface per turn by **73.6%** (`87` -> `23.0` tools).
- **Deterministic self-correction (`verifier.py`)**: After any specialist mutation, `verify_mutations_node` runs `ItineraryValidator.validate_itinerary` and loops critical schedule conflicts back to the supervisor (max 2 retries) before synthesizing the final Markdown response.
- **Durable Tier C proposals & time-travel**: High-impact actions pause via LangGraph `interrupt()` persisted in `AsyncPostgresSaver` (`concierge:{trip_id}:{user_id}`), cross-trip preferences persist in `AsyncPostgresStore`, and WebSocket `list_checkpoints` / `rewind` expose checkpoint inspection and rollback.
