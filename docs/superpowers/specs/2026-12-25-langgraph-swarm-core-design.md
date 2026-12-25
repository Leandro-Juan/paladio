# LangGraph Swarm Core, State Hygiene & Concurrency — Design Spec

**Date:** 2026-12-25
**Issue:** #202
**Phase:** Sub-Project 1 of 3 — LangGraph Improvement Roadmap
**Status:** Approved

## 1. Context & Roadmap Position

Paladio's trip-generation swarm (`backend/app/swarm/`) runs on **LangGraph `1.2.20`** (`langgraph-checkpoint 4.3.1`), while the interactive chat agent (`backend/app/agent/`) stays on PydanticAI + FastMCP. This spec defines the first of three sequential sub-projects improving the trip-generation swarm:

1. **Sub-Project 1 (this spec):** Graph Core, State Hygiene & Concurrency.
2. **Sub-Project 2:** Durable PostgreSQL Checkpointing (`AsyncPostgresSaver`), restart recovery, multi-worker `/resume`, and checkpoint cleanup.
3. **Sub-Project 3:** HITL wiring (`swarm.require_human_approval_on_repair`), clean resume flow in `SwarmSessionAdapter`, `stream_mode=["updates", "custom"]` (`get_stream_writer()`), and pooled Redis pub/sub.

### Engineering Constraints
- **Target runtime:** LangGraph `1.2.20` using `StateGraph(state_schema, context_schema=..., input_schema=..., output_schema=...)`, `Runtime[SwarmContext]`, `Command`, and `RetryPolicy`.
- **Zero-legacy policy:** Refactor all callers and tests directly into the new contract. Do not keep deprecated `config["configurable"]` shims, unused fields, or the module-level `graph` singleton.
- **No hardcoded data or mock fallbacks:** All runtime data remains dynamic from PostgreSQL/pgvector, live providers, and user parameters. Test-only overrides (`test_data`, `existing_trips`, `auto_verify`, `test_mode`, `force_ticket_parse`) live on `SwarmContext` and are never persisted in checkpoints.

## 2. State Schema & Runtime Context (`backend/app/swarm/state.py`)

Split the single flat `SwarmState` into a typed runtime context and explicit input/internal/output `TypedDict` schemas.

### 2.1 `SwarmContext` (Non-Checkpointed Runtime Context)

Passed via `context_schema=SwarmContext` and injected into nodes as `runtime: Runtime[SwarmContext]`. Never serialized into checkpoints.

```python
@dataclass(slots=True)
class SwarmContext:
    engine: Any = None
    travel_data_provider: Any = None
    ml_scorer: Any = None
    user_id: str = "default_user"
    auto_verify: bool = False
    test_mode: bool = False
    test_data: dict[str, Any] | None = None
    existing_trips: list[dict[str, Any]] | None = None
    force_ticket_parse: bool = False
```

### 2.2 `SwarmInput` (`TypedDict(total=False)`, `input_schema=SwarmInput`)

Strict graph ingress contract:

- `messages: Annotated[list, add_messages]`
- `prompt: str | None` *(newly declared; previously silently dropped on ingress)*
- `booking_text: str | None`
- `booking_anchors: dict[str, Any] | None`
- `manual_constraints: dict[str, Any] | None`
- `user_language: str | None`
- `trip_id: str | None`
- `participants: list[dict[str, Any]] | None`
- `taste_profile: dict[str, Any] | None`

### 2.3 `SwarmState(SwarmInput, total=False)` (Internal Checkpointed State)

Plain JSON-serializable dicts/lists/scalars for clean msgpack/JSON serialization in Sub-Project 2:

- `validated_itinerary: dict[str, Any] | None` — canonical single source of truth for `taste_profile` once assembled. `prompt_analyzer_node` clears top-level `taste_profile: None` after merging it into `validated_itinerary["taste_profile"]` so the 768D embedding is never duplicated in checkpoints.
- `verification_completed: bool | None`
- `guardrail_status: Literal["PROCEED", "ABORT", "NEEDS_CONFIRMATION"] | None`
- `guardrail_errors: list[str] | None`
- `overlapping_trip: dict[str, Any] | None`
- `prompt_analysis: dict[str, Any] | None`
- `daily_pois_data: list[Any] | None`
- `outbound_flight: dict[str, Any] | None`
- `return_flight: dict[str, Any] | None`
- `final_itinerary: dict[str, Any] | None`
- `best_itinerary: dict[str, Any] | None`
- `current_objective_j: float | None`
- `best_objective_j: float | None`
- `refinement_iteration: int | None`
- `critic_issues: list[dict[str, Any]] | None`
- `requires_human_approval: bool | None` *(retained until Sub-Project 3 wires or removes `swarm.require_human_approval_on_repair`)*

### 2.4 `SwarmOutput` (`TypedDict(total=False)`, `output_schema=SwarmOutput`)

Caller-facing output schema hiding internal scratchpad fields:

- Exposed: `booking_anchors`, `validated_itinerary`, `final_itinerary`, `guardrail_status`, `guardrail_errors`, `prompt_analysis`, `critic_issues`, `current_objective_j`, `best_objective_j`, `refinement_iteration`, `verification_completed`, `outbound_flight`, `return_flight`.
- Omitted: `daily_pois_data`, `overlapping_trip`, `best_itinerary`, `requires_human_approval`, and input-only fields.

### 2.5 Removals
- Delete dead field `error_count` from `SwarmState` and all production initialization sites.
- Remove `user_id`, `auto_verify`, `test_mode`, `test_data`, `existing_trips`, and `force_ticket_parse` from `SwarmState` (all live on `SwarmContext`).
- Remove undeclared `state.get("destination_city")` reads in `prompt_analyzer.py`; read from `validated_itinerary["destination_city"]`.
- Remove the module-level `graph = create_swarm()` singleton in `backend/app/swarm/graph.py` so only `main.py` lifespan (or explicit callers) constructs a compiled graph.

## 3. Graph Topology, `Command` Control Flow & Guardrails Split

Replace static conditional edges (`route_guardrails`, `route_critic`) and the unconditional `planner_repair -> planner_optimize` edge with typed `Command[Literal[...]]` returns.

```mermaid
flowchart LR
  START --> ticket_parser --> assemble_constraints --> verify_constraints --> evaluate_guardrails
  evaluate_guardrails -->|PROCEED| prompt_analyzer
  evaluate_guardrails -->|NEEDS_CONFIRMATION| confirm_overlap
  evaluate_guardrails -->|ABORT| END
  confirm_overlap -->|approved| prompt_analyzer
  confirm_overlap -->|aborted| END
  prompt_analyzer --> planner_scrape --> planner_optimize --> planner_critic
  planner_critic -->|issues & iter < 3| planner_repair
  planner_critic -->|clean or iter >= 3| END
  planner_repair -->|modified| planner_optimize
  planner_repair -->|not modified| END
```

### 3.1 Replay-Safe Guardrails Split (`backend/app/swarm/nodes/guardrails.py`)

- **`evaluate_guardrails_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> Command[Literal["prompt_analyzer", "confirm_overlap", "__end__"]]`**:
  - Runs the 4 hard checks (past departure, return before departure, origin == destination, duration > 30 days).
  - Hard failure returns `Command(update={"guardrail_status": "ABORT", "guardrail_errors": hard_errors}, goto=END)`.
  - Queries `_find_overlapping_trip(start_str, end_str, user_id=runtime.context.user_id, existing_trips=runtime.context.existing_trips)` once.
  - Overlap found returns `Command(update={"guardrail_status": "NEEDS_CONFIRMATION", "overlapping_trip": overlapping, "guardrail_errors": []}, goto="confirm_overlap")`.
  - Clean returns `Command(update={"guardrail_status": "PROCEED", "guardrail_errors": [], "overlapping_trip": None}, goto="prompt_analyzer")`.
- **`confirm_overlap_node(state: SwarmState) -> Command[Literal["prompt_analyzer", "__end__"]]`**:
  - Pure HITL node with zero DB queries or side effects before `interrupt()`.
  - Builds the existing `TRIP_OVERLAP_WARNING` payload from `state["overlapping_trip"]` (preserving the exact frontend contract in `TripGenerationOverlay.tsx`) and calls `interrupt(warning_payload)`.
  - If user resumes with approval (`approved=True`, `proceed=True`, or `True`), returns `Command(update={"guardrail_status": "PROCEED", "guardrail_errors": []}, goto="prompt_analyzer")`.
  - Otherwise returns `Command(update={"guardrail_status": "ABORT", "guardrail_errors": ["User aborted due to trip schedule overlap."]}, goto=END)`.
  - Because no DB lookup runs on resume, mutating or deleting the overlapping trip while paused cannot skip the interrupt or ignore an `ABORT` decision.

### 3.2 Constraints Verification (`backend/app/swarm/nodes/verify_constraints.py`)

- Update signature to `verify_constraints_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> dict`.
- Read `runtime.context.auto_verify` instead of `state.get("auto_verify")`.
- Keep `_extract_missing_fields(constraints)` pure and CPU-only before `interrupt(payload)`.

### 3.3 Monotonic Critic / Repair Convergence (`critic.py`, `repair.py`)

- **`planner_critic_node(state: SwarmState) -> Command[Literal["planner_repair", "__end__"]]`**:
  - Calls `evaluate_itinerary_quality(...)` to compute `(issues, j_score)`.
  - Tracks best score monotonically: if `state.get("best_objective_j") is None` or `j_score >= state["best_objective_j"]`, updates `best_itinerary = state["final_itinerary"]` and `best_objective_j = j_score`; otherwise preserves the prior `best_itinerary` and `best_objective_j`.
  - If `issues` and `(state.get("refinement_iteration") or 0) < MAX_REFINEMENT_ITERATIONS`: returns `Command(update=..., goto="planner_repair")`.
  - Otherwise (clean or iteration cap hit): includes `"final_itinerary": chosen_best_itinerary` in `update` and returns `Command(update=..., goto=END)`.
- **`planner_repair_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> Command[Literal["planner_optimize", "__end__"]]`**:
  - Uses `runtime.context.travel_data_provider` when fetching candidate restaurants on `MEAL_GAP`.
  - If `modified` is `True`: returns `Command(update={"daily_pois_data": repaired_pois, "refinement_iteration": next_iteration, "critic_issues": [], "requires_human_approval": requires_approval}, goto="planner_optimize")`.
  - If `modified` is `False`: short-circuits immediately with `Command(update={"final_itinerary": state.get("best_itinerary") or state.get("final_itinerary"), "refinement_iteration": next_iteration, "critic_issues": [], "requires_human_approval": requires_approval}, goto=END)`, eliminating wasted re-optimization loops.

### 3.4 Adapter & Caller Alignment

- **`backend/app/infrastructure/swarm/swarm_session_adapter.py`**:
  - Build `SwarmContext(...)` from adapter services (`engine`, `travel_data_provider`, `ml_scorer`) and request options (`user_id`, `auto_verify`, `test_mode`, `test_data`, `existing_trips`, `force_ticket_parse`).
  - Remove moved keys (`error_count`, `user_id`, `auto_verify`, `test_mode`) from `initial_state`.
  - Call `self.graph.astream(stream_input, config={"configurable": {"thread_id": thread_id}}, context=swarm_context, stream_mode="updates")`.
  - Handle node updates for both `evaluate_guardrails` (`ABORT` -> `GUARDRAILS_ABORTED`, `PROCEED` -> `GUARDRAILS_PASSED` + `ANALYZING_PROMPT`, `NEEDS_CONFIRMATION` -> no event because `confirm_overlap` immediately triggers `__interrupt__`) and `confirm_overlap` (`ABORT` / `PROCEED`).
  - Update `latest_itinerary` whenever `planner_optimize`, `planner_critic`, or `planner_repair` emits a non-error `final_itinerary`, ensuring a restored `best_itinerary` is emitted on completion.
- **Node signatures**:
  - `ticket_parser_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> dict` reads `runtime.context.force_ticket_parse`.
  - `assemble_constraints_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> dict` reads `runtime.context.test_mode`.
  - `prompt_analyzer_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> dict` reads `runtime.context.user_id` and `runtime.context.test_data` (passing them into `PromptIntentExtractor.extract(...)` without storing them on `SwarmState`), merges `taste_profile` into `validated_itinerary["taste_profile"]`, and returns `"taste_profile": None`.
  - `planner_scrape_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> dict` and `planner_optimize_node(state: SwarmState, runtime: Runtime[SwarmContext]) -> dict` read `engine`, `travel_data_provider`, `ml_scorer`, `user_id`, and `test_data` from `runtime.context`.
- **Lifecycle callers**:
  - `backend/app/main.py` continues to initialize `app.state.graph = create_swarm()`.
  - `backend/app/services/trip_generation_manager.py` removes the `from app.swarm.graph import graph as default_graph` fallback and calls `create_swarm()` if `app.state.graph` is `None`.

## 4. Concurrency, `RetryPolicy` & Error Handling

### 4.1 Concurrent I/O Inside `planner_scrape` (`backend/app/use_cases/fetch_travel_context.py`)

Keep `planner_scrape` as a single graph node so intermediate raw POI/restaurant lists are never persisted in checkpoints. Run the 4 independent I/O operations concurrently with `asyncio.gather`:

1. `self.data_provider.get_pois(city, mandatory_names)` — required; raises on failure.
2. `self.data_provider.get_restaurants(city, preferred_cuisines=preferred_cuisines, target_frequency=calculated_target)` — required; raises on failure.
3. `_prewarm_transit_fare(city)` — best-effort; logs debug and returns `None` on failure.
4. `_geocode_hotel_if_needed(hotel_anchor, city)` — runs only when `hotel_anchor` matches `city` and lacks valid non-zero coordinates; best-effort; logs warning and returns `None` so callers fall back to city center.

Compute `num_days` and `calculated_target` before calling `asyncio.gather` (moving the date validation ahead of I/O so invalid date ranges fail fast before hitting providers). After `asyncio.gather` completes, run `ml_scorer.score_pois(...)`, city-center median / Nominatim fallback geocoding, airport resolution, and deterministic selection/day assignment in sequence as before.

**SQLAlchemy session safety:** Verified that `DefaultTravelDataProvider.get_pois`, `DefaultTravelDataProvider.get_restaurants`, and `TransitFareService` each open their own independent short-lived `async with async_session()` context; no session is shared across concurrent tasks.

### 4.2 `RetryPolicy` & Exception Semantics (`backend/app/swarm/graph.py`)

Define a strict transient-error predicate:

```python
def _is_transient_error(exc: Exception) -> bool:
    if isinstance(
        exc,
        (
            httpx.HTTPError,
            TimeoutError,
            ConnectionError,
            OSError,
            sqlalchemy.exc.OperationalError,
            sqlalchemy.exc.InterfaceError,
        ),
    ):
        return True
    if isinstance(exc, sqlalchemy.exc.DBAPIError) and exc.connection_invalidated:
        return True
    return False
```

- Permanent errors (`ValueError`, `KeyError`, `TypeError`, `pydantic.ValidationError`, `BookingParseError`, `RuntimeError`) fail fast with zero retries.
- Attach `RetryPolicy(max_attempts=3, initial_interval=0.5, backoff_factor=2.0, jitter=True, retry_on=_is_transient_error)` to I/O nodes: `planner_scrape`, `evaluate_guardrails`, `prompt_analyzer`, and `planner_repair`.
- Remove the `except (RuntimeError, ValueError, TypeError, KeyError)` wrapping into `RuntimeError` inside `planner_scrape_node` and `planner_optimize_node` so transient exceptions propagate unaltered to LangGraph's `RetryPolicy` while permanent errors still fail fast with their original type and traceback.

## 5. Testing & Verification Plan

### 5.1 New Targeted Tests
1. **State / Context boundary:** Verify `SwarmOutput` omits internal scratchpad fields (`daily_pois_data`, `overlapping_trip`, `best_itinerary`, `requires_human_approval`); `prompt` survives `SwarmInput` ingress; `taste_profile` is cleared from top-level state after `prompt_analyzer` merges it into `validated_itinerary`; no `SwarmContext` field appears in `graph.get_state(config).values`.
2. **Guardrails replay safety:** Pause at `confirm_overlap`, delete/mutate the overlapping trip, resume with `{"approved": False, "abort": True}` — assert `_find_overlapping_trip` is called exactly once (never on resume) and the graph ends with `guardrail_status == "ABORT"`.
3. **Critic / Repair convergence & regression guard:**
   - When `apply_repairs` returns `modified=False`, assert `planner_optimize` runs exactly once and the graph exits directly to `END`.
   - When iteration 1 scores `J=400` and iteration 2 scores `J=320`, assert the final `final_itinerary` matches iteration 1's `best_itinerary` and `best_objective_j == 400`.
4. **Concurrency & `RetryPolicy`:**
   - Assert the 4 `FetchTravelContextUseCase.execute()` tasks run concurrently (e.g., via `asyncio.Event` / barrier synchronization or timing checks) and that a best-effort failure does not abort required fetches.
   - Assert 2 transient `TimeoutError` failures in `planner_scrape` retry and succeed on attempt 3, while a permanent `ValueError` fails on attempt 1 without retrying.

### 5.2 Existing Test Migration
Refactor directly to `SwarmContext` / `Runtime`, split guardrails nodes (`evaluate_guardrails_node`, `confirm_overlap_node`), and `Command` outputs (no compatibility shims):

- `backend/tests/test_first_three_nodes.py`
- `backend/tests/test_prompt_analyzer.py`
- `backend/tests/test_dynamic_ml_taste_evolution.py`
- `backend/tests/test_swarm_session.py`
- `backend/tests/test_swarm.py`
- `backend/tests/test_swarm_e2e.py`
- `backend/tests/test_settings_remediation.py`
- `backend/tests/test_trip_creation_bug_fixes.py`

Run scoped pytest checks on these files plus the new test module after implementation, along with repo pre-commit lint/format hooks (`ruff-check`, `ruff-format`).
