# WebSocket protocols reference

Paladio uses two WebSocket channels for real-time telemetry: `/api/ws/stream` fans out Redis `paladio:events` (trip generation jobs, deals, hydration, GTFS builds) and handles keepalive/feedback actions, while `/api/ws/trip-agent/{trip_id}` streams interactive AI assistant turns, proposals, and live trip sync updates.

## Swarm and global event stream (`WS /api/ws/stream`)

Handled by `backend/app/api/websockets.py`, `/api/ws/stream` accepts optional JWT authentication via `?token=your_jwt_here` or inside the JSON payload `"token"` field, sends a `15s` heartbeat (`{"event": "HEARTBEAT", "status": "ping"}`), and subscribes to the global Redis `paladio:events` pub/sub channel. Trip generation and HITL resume are initiated over REST (`POST /api/trips/generate` and `POST /api/trips/generation-jobs/{job_id}/resume` via `TripGenerationManager`), which publish progress and interrupt frames onto `paladio:events`.

### Client-to-server actions on `/api/ws/stream`

Send JSON frames specifying `"action"`:

| Action | Key payload fields | Purpose |
| :--- | :--- | :--- |
| `"ping"` | None | Triggers an immediate `{"event": "PONG", "status": "ok"}` response |
| `"feedback"` | `poi`, `target_score`, `trip_id` | Encodes a 16-D POI vector and updates `HybridSovereignScorer` + 768-D profile |

### Server-to-client events on `/api/ws/stream`

Every outbound JSON frame contains `"event"` (and typically `"status"`, `"data"`, or job fields from `TripGenerationManager`).

| Event | Trigger | UI meaning |
| :--- | :--- | :--- |
| `HEARTBEAT` | Every `15s` | Keepalive ping |
| `PONG` | `"ping"` action | Keepalive acknowledgement |
| `TRIP_JOB_STARTED` | `TripGenerationManager` start | Background swarm job initialized |
| `TRIP_JOB_PROGRESS` | Swarm stage transition (`stage`) | Reports `STARTING_INFERENCE`, `PARSING_TICKETS`, `EXTRACTING_CONSTRAINTS`, `VERIFYING_CONSTRAINTS`, `VERIFICATION_COMPLETED`, `EVALUATING_GUARDRAILS`, `GUARDRAILS_PASSED`, `ANALYZING_PROMPT`, `SCRAPING_DYNAMIC_DATA`, `RETRIEVING_CONTEXT`, `EVALUATING_ROUTES`, `SEMANTIC_CRITIQUE`, `GENERATING_NARRATIVES`, or `SAVING_TRIP` |
| `TRIP_JOB_AWAITING_INPUT` | `verify_constraints`, `guardrails`, `planner_repair`, or `llm_prompt_analyzer` `interrupt()` | Pauses for user input (`interrupt_type`: `VERIFICATION_REQUIRED`, `TRIP_OVERLAP_WARNING`, `REPAIR_APPROVAL_REQUIRED`, `CLARIFICATION_NEEDED`, or `CLARIFICATION_REQUIRED`) |
| `TRIP_JOB_ABORTED` / `TRIP_JOB_FAILED` / `TRIP_JOB_CANCELLED` | Guardrail abort, error, or cancellation | Terminal non-success state |
| `TRIP_JOB_COMPLETED` | Swarm finished and saved trip | Terminal success carrying generated trip summary |
| `DEAL_PROPOSAL` | `RedisWebSocketNotifier` | New verified Deal Engine candidate broadcast |
| `FEEDBACK_PROCESSED` / `ERROR` | `"feedback"` action | Taste vector updated and persisted, or feedback error |

## Interactive Trip Agent stream (`WS /api/ws/trip-agent/{trip_id}`)

Defined in `backend/app/agent/api.py`, this channel enforces strict JWT authentication (from `?token=`, `Authorization: Bearer`, `paladio_token` cookie, or `access_token` cookie) plus `assert_trip_access(user, trip_id, TripAccessLevel.VIEWER, db)`. Connections failing auth close immediately with `WS_1008_POLICY_VIOLATION`, and connected sockets subscribe to `paladio:trip:{trip_id}` for external edit broadcasts.

### Client-to-server `AgentClientMessage` frames

Every inbound JSON message validates against `AgentClientMessage` (`backend/app/agent/events.py`).

| `type` | Additional fields | Behavior |
| :--- | :--- | :--- |
| `"user_message"` | `message`, optional `ui_context` (tab, day, stop ID, viewport bounds), optional `mode` (`"concierge"` or `"fast"`) | Starts an exclusive `TripAgentRunner` turn (90s Redis lock) using either the Multi-Agent LangGraph Concierge or single-agent Fast mode |
| `"approve"` | `proposal_id` | Resumes a paused LangGraph `interrupt()` proposal (`Command(resume={"approved": True})`) or re-executes the stored Tier C Redis proposal with `confirmed=True` |
| `"reject"` | `proposal_id` | Resumes a paused LangGraph `interrupt()` proposal as rejected or discards the pending Redis proposal |
| `"cancel"` | None | Triggers the active `asyncio.Event` cancellation token for `trip_id` |
| `"undo"` | Optional `revision` (schema also declares `undo_token`) | Calls `TripService.undo_to_revision` or `TripService.undo_last_change` |
| `"list_checkpoints"` | None | Returns recent LangGraph checkpoint snapshots for the trip concierge thread |
| `"rewind"` | `checkpoint_id` | Forks the concierge thread back to `checkpoint_id` and restores its linked trip revision if recorded |

### Server-to-client `AgentServerEvent` frames

Every outbound JSON frame serializes `AgentServerEvent` (`event`, `turn_id`, `timestamp`, plus event-specific fields).

| `event` | Payload fields | Purpose |
| :--- | :--- | :--- |
| `"turn_started"` | `turn_id` | Signals agent turn start |
| `"agent_stage"` | `specialist`, `stage_summary` | Reports the active specialist subgraph during Multi-Agent Concierge routing |
| `"checkpoints"` | `checkpoints` | Lists recent LangGraph checkpoints for the **History / Rewind** UI |
| `"token"` | `token` | Streams partial assistant response tokens |
| `"tool_call"` | `call_id`, `tool`, `args` | Reports tool invocation start |
| `"tool_result"` | `tool`, `ok`, `summary`, `change_set`, `data` | Delivers structured tool execution output |
| `"proposal"` | `proposal_id`, `tool`, `summary`, `diff`, `expires_in_seconds` (`600`) | Requests user confirmation for a Tier C operation |
| `"trip_updated"` | `revision`, `undo_token`, `affected_days`, `changed_stop_ids`, `summary` | Broadcasts persisted DB changes (including `paladio:trip:{trip_id}` updates) |
| `"warning"` / `"error"` | `message`, `code` | Emits turn conflicts, cancellations, expired proposals, or failures (`BAD_REQUEST`, `EXPIRED`, `TURN_FAILED`, `APPROVAL_FAILED`, `UNDO_FAILED`, `TURN_IN_PROGRESS`, `CANCELLED`, `CONCURRENT_TURN`, `LOW_MEMORY`, `RATE_LIMIT_EXCEEDED`, `ACCESS_DENIED`, `AUTH_FAILED`, `INTERNAL_ERROR`) |
| `"turn_done"` | `final_text`, `tools_called` | Marks turn completion |
