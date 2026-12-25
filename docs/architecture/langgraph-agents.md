# LangGraph Agentic Workflows

Paladio uses **LangGraph (`>=1.2.0`)** and **`langgraph-checkpoint-postgres` (`>=3.0.0`)** to orchestrate four durable, human-in-the-loop (HITL) workflows on top of its zero-LLM deterministic core (`paladio_core` C++20, Valhalla/GTFS, PostgreSQL 16 + TimescaleDB + `pgvector`).

When no LLM is configured, **every workflow degrades cleanly to the deterministic engine** — zero broken screens, zero mandatory API keys, and zero generative arithmetic.

---

## 1. Hybrid Neuro-Symbolic Boundary & Zero-LLM Gate

Paladio separates language reasoning from combinatorial planning and math:

| Layer | Responsibility | Implementation |
| :--- | :--- | :--- |
| **Deterministic Core (never LLM)** | Itinerary optimization (`TCOPTW` / `TSPTW` / `TSP`), walking & transit routing, fare resolution, budget/FX/expense arithmetic, RAG/taste scoring, schedule validation, RBAC | `cpp_core/`, `backend/app/engine/`, `FareResolver`, `ItineraryValidator`, `assert_trip_access` |
| **Opt-in LangGraph Agent Layer** | Nuanced intent extraction, clarification questions, per-day semantic realism critique, day narrative prose, multi-domain supervisor routing, recovery option summaries, batch document extraction & conflict notes | `backend/app/swarm/`, `backend/app/agent/graph/`, `LLMService.run_structured_extraction` |

### Capability Gate (`backend/app/swarm/llm_gate.py`)

Before entering any LLM branch, workflows call `check_llm_agent_capability(session=...)`, which never raises and verifies:

1. Optional user opt-in flag (`require_opt_in` / `opt_in_enabled`).
2. Host RAM headroom via `HardwareService.check_memory_safety()`.
3. Active provider configuration and credentials via `LLMService.get_config_from_db()` / `_resolve_provider_credentials()` (for cloud providers) or a cached 1.5s `/api/tags` reachability probe (for local `Ollama`, skipped safely during offline pytest runs).

Read-only status is exposed at `GET /api/system/llm-capabilities` (no secrets leaked):

```json
{
  "available": true,
  "provider": "google",
  "model": "gemini-3.1-flash-lite",
  "reason": "ok",
  "features": {
    "ai_deep_plan": true,
    "concierge": true,
    "guardian": true,
    "reconciler": true
  }
}
```

The frontend consumes this via `useLlmCapabilities` (`frontend/src/hooks/useLlmCapabilities.ts`) to auto-enable AI controls when ready or disable them cleanly with a tooltip when running in zero-LLM mode.

---

## 2. LangGraph Primitives Reference

Every production LangGraph primitive used across Paladio maps directly to a concrete module:

| LangGraph Primitive | Purpose in Paladio | Key Files & Symbols |
| :--- | :--- | :--- |
| `StateGraph` with typed `input_schema` / `output_schema` | Strict state contracts separating raw input, internal working state, and external output | `backend/app/swarm/graph.py` (`SwarmInput`, `SwarmState`, `SwarmOutput`) |
| `context_schema` + `Runtime[Ctx]` | Dependency injection for non-checkpointed objects (SQL sessions, C++20 adapter, ML scorer, event queues, test hooks) so checkpoints stay JSON-serializable | `SwarmContext`, `ConciergeContext`, `GuardianContext`, `ReconcilerContext` |
| `Send()` map-reduce fan-out | Parallel per-day semantic auditing, per-day narrative writing, parallel what-if recovery simulation, and parallel multi-document extraction | `dispatch_semantic_critic`, `dispatch_narrator`, `dispatch_guardian_scenarios`, `dispatch_documents` |
| `Annotated[list[...], operator.add]` reducers | Safe fan-in aggregation of concurrent `Send()` worker outputs (tagged by `iteration` in reflection loops to prevent stale replay) | `SwarmState.semantic_critic_findings`, `SwarmState.day_narratives`, `GuardianState.scenario_results`, `ReconcilerState.extracted_items` |
| `Command(goto=..., update=...)` | Dynamic routing and state updates directly from nodes (guardrails, critic loop, supervisor handoffs, post-mutation verifier) | `planner_critic_node`, `planner_repair_node`, `supervisor_router_node`, `verify_mutations_node` |
| `RetryPolicy` | Exponential backoff with jitter scoped strictly to transient HTTP/socket/DB invalidation errors | `IO_RETRY_POLICY` in `backend/app/swarm/graph.py` |
| `interrupt()` + `Command(resume=...)` | Durable human-in-the-loop pauses persisted in PostgreSQL (trip overlap warnings, constraint verification, repair approval, clarification questions, Tier C tool approvals, Guardian recovery choices, batch import confirmation) | `confirm_overlap_node`, `verify_constraints_node`, `confirm_repair_node`, `llm_prompt_analyzer_node`, `proposal_approval_node`, `await_user_decision_node`, `confirm_batch_diff_node` |
| Compiled Subgraphs | 4 independent 3-node subgraphs encapsulating narrow slices of FastMCP tools | `backend/app/agent/graph/specialists.py` (`_build_specialist_subgraph`) |
| `AsyncPostgresSaver` | Durable thread-scoped checkpointing surviving server restarts and powering time-travel | `swarm_persistence_lifespan()` in `backend/app/swarm/checkpoint.py` |
| `aget_state_history()` / `aupdate_state()` | Time-travel inspection and forking back to any prior concierge checkpoint | `list_concierge_checkpoints()`, `rewind_concierge_checkpoint()` in `backend/app/agent/graph/builder.py` |
| `AsyncPostgresStore` | Long-term cross-trip preference memory under `("users", user_id, "travel_preferences")` | `load_memory_node()`, `save_memory_node()` in `backend/app/agent/graph/memory.py` |
| `get_stream_writer()` (`stream_mode=["updates", "custom"]`) | Fine-grained mid-node progress events streamed live over WebSockets | `emit_swarm_progress()` in `backend/app/swarm/state.py` |

---

## 3. Shared Persistence, Pool Hygiene & RBAC

- **Pooled Lifecycle (`backend/app/swarm/checkpoint.py`):** `swarm_persistence_lifespan()` opens a single `psycopg_pool.AsyncConnectionPool` (`max_size=10`, `autocommit=True`, `prepare_threshold=0`), runs `setup()` for both `AsyncPostgresSaver` and `AsyncPostgresStore`, and attaches them on `app.state` in `backend/app/main.py` alongside all four compiled graphs:
  - `app.state.graph` (Trip Generation Swarm + AI Deep Plan)
  - `app.state.concierge_graph` (Multi-Agent Trip Concierge)
  - `app.state.guardian_graph` (Proactive Trip Guardian)
  - `app.state.reconciler_graph` (Multi-Document Reconciler)
- **Test/Memory Fallback:** When `SWARM_CHECKPOINTER=memory` or PostgreSQL is unreachable during pytest, it yields `(MemorySaver(), InMemoryStore(), False)` automatically.
- **Database Connection Discipline:** Nodes never hold an open SQLAlchemy transaction across long LLM calls (inputs are loaded, committed/released, the LLM executes, and a fresh session persists outcomes).
- **Durable Workflow Registry (`agent_workflow_runs`):** Added in Alembic migration `a8b9c0d1e2f3` and managed by `WorkflowRunService` (`backend/app/services/workflow_run_service.py`). Tracks `id`, `thread_id`, `trip_id`, `user_id`, `workflow_type`, `trigger_type`, `status` (`running`, `awaiting_approval`, `completed`, `dismissed`, `failed`), `summary`, `interrupt_payload`, and `result_payload`.
- **RBAC Enforcement:** Every REST/WebSocket endpoint inspecting or resuming a LangGraph `thread_id` calls `assert_trip_access(user, trip_id, level, session)` (`backend/app/core/access.py`).

---

## 4. Detailed Workflow Architecture

### Workflow 1: Trip Generation Swarm & AI Deep Plan (`backend/app/swarm/`)

Extends Paladio's existing deterministic generation graph with an opt-in **`ai_deep_plan`** branch controlled by the **Standard (Fast)** / **AI Deep Plan** segmented toggle (`DeepPlanToggle.tsx`) on `/engine`.

```mermaid
flowchart TD
    S(["START"]) --> TP["ticket_parser"]
    TP --> AC["assemble_constraints"]
    AC --> VC["verify_constraints (interrupt)"]
    VC --> EG["evaluate_guardrails (RetryPolicy)"]
    EG -- "overlap" --> CO["confirm_overlap (interrupt)"]
    EG -- "proceed" --> PA["prompt_analyzer (ONNX deterministic)"]
    CO -- "proceed" --> PA
    PA --> LPA["llm_prompt_analyzer (opt-in + optional interrupt clarifier)"]
    LPA --> PS["planner_scrape (RetryPolicy)"]
    PS --> PO["planner_optimize (C++20 TCOPTW)"]
    PO --> PC["planner_critic (Deterministic Objective J)"]
    PC -- "math issues & iter < 3" --> PR["planner_repair"]
    PR -- "approval needed" --> CR["confirm_repair (interrupt)"]
    PR -- "auto/approved" --> PO
    CR -- "approved" --> PO
    PC -- "math clean & standard" --> E(["END"])
    PC -- "math clean & ai_deep_plan" --> SG["semantic_critic_gate"]
    SG -- "Send() per day" --> SD["semantic_critic_day (parallel)"]
    SD --> MS["merge_semantic_critique (reducer)"]
    MS -- "grounded swaps & iter < 2" --> AR["apply_semantic_repairs"]
    AR --> PO
    MS -- "approved" --> NG["narrator_gate"]
    NG -- "Send() per day" --> ND["narrate_day (parallel)"]
    ND --> MN["merge_narratives"]
    MN --> E
```

**Key behaviors & safeguards:**

- **Standard (Fast) path (`ai_deep_plan=False` or LLM unavailable):** `llm_prompt_analyzer` returns `{"ai_deep_plan_active": False}`, and `planner_critic` exits directly to `END` — 100% identical to zero-LLM execution.
- **Clarification HITL (`llm_prompt_analyzer.py`):** Layers `LLMIntentRefinement` onto the ONNX `PromptIntentExtractor` baseline. If genuine contradictions exist (e.g., *"intense packed schedule yet slow relaxing days"*), it triggers `interrupt({"type": "CLARIFICATION_REQUIRED", ...})` once before scraping. Any extra mandatory POI names are matched against real candidate records; unmatched names are dropped.
- **Grounded Semantic Critic (`semantic_critic.py`):** Math catches zigzags, stop overload, and meal gaps, but cannot catch *two heavy art museums back-to-back* or *a sunset viewpoint at 10:00*. `dispatch_semantic_critic` fans out one `semantic_critic_day` worker per day via `Send()`. Each worker must pick `suggested_replacement_poi_id` strictly from that day's real candidate pool — **any ID outside the pool is stripped and logged**. Findings are tagged with `iteration` so `merge_semantic_critique` never replays stale entries from prior loops.
- **Monotonic Feasibility:** Grounded swaps applied by `apply_semantic_repairs` always route back through C++20 `planner_optimize`, and `planner_critic` tracks `best_objective_j` monotonically so semantic refinements can never degrade route feasibility.
- **Parallel Day Narrator (`day_narrator.py`):** Fans out one `narrate_day` worker per day in `user_language` to attach `theme_title`, `editorial_summary`, `transition_tips`, and `local_etiquette_note` onto each finalized day without altering stops, times, or prices.

---

### Workflow 2: Multi-Agent Trip Concierge (`backend/app/agent/graph/`)

Upgrades `Plan -> Agent` (`WS /api/ws/trip-agent/{trip_id}`) from a single flat keyword-routed agent to a **LangGraph Supervisor + 4 Compiled Specialist Subgraphs** (while keeping `fast` single-agent mode available via the **Concierge (Multi-Agent)** / **Fast** toggle in `ConciergeControls.tsx`).

```mermaid
flowchart TD
    U(["User WS Turn"]) --> LM["load_memory (AsyncPostgresStore)"]
    LM --> SUP["supervisor_router (Command goto, max_hops=5)"]
    SUP --> S1["Subgraph: itinerary_specialist"]
    SUP --> S2["Subgraph: transit_weather_specialist"]
    SUP --> S3["Subgraph: budget_expenses_specialist"]
    SUP --> S4["Subgraph: bookings_collections_specialist"]
    S1 & S2 & S3 & S4 --> VM{"verify_mutations (ItineraryValidator)"}
    VM -- "pending Tier C proposal" --> PA["proposal_approval (interrupt)"]
    PA --> SUP
    VM -- "critical issue & retries < 2" --> SUP
    VM -- "clean" --> SUP
    SUP -- "all steps resolved" --> SR["synthesize_response (Markdown)"]
    SR --> SM["save_memory (AsyncPostgresStore)"]
    SM --> END(["END"])
```

**Specialist tool scoping (`backend/app/agent/graph/specialists.py`):**

Each specialist runs as a compiled 3-node subgraph (`prepare_tools -> execute_specialist -> collect_result`) wrapping `InstrumentedMCPToolset` restricted strictly to its domain:

- `itinerary_specialist`: `CORE_TOOLS` + `engine` + `itinerary_advanced`
- `transit_weather_specialist`: trip overview/itinerary/stop/issues + `transit` + weather & deal tools
- `budget_expenses_specialist`: trip overview/itinerary + `expenses`
- `bookings_collections_specialist`: trip overview/itinerary + `tickets` + `collections` + `collab`

**Key behaviors & safeguards:**

- **Deterministic Self-Correction (`verifier.py`):** Whenever a specialist mutates the itinerary, `verify_mutations_node` runs `ItineraryValidator.validate_itinerary()` and routes critical violations (overlaps, invalid windows) back to the supervisor (up to 2 retries) before replying.
- **Durable Tier C Approvals:** High-impact MCP tools pause via LangGraph `interrupt({"type": "CONCIERGE_PROPOSAL", ...})` on thread `concierge:{trip_id}:{user_id}`. Reconnecting or restarting preserves the approval gate; WS `approve`/`reject` resumes via `Command(resume=...)`.
- **Cross-Trip Memory (`memory.py`):** Persists explicit durable preferences (e.g., *"no early mornings"*) into `AsyncPostgresStore` under `("users", user_id, "travel_preferences")` and injects them into subsequent turns.
- **Checkpoint Time-Travel:** WS `list_checkpoints` invokes `graph.aget_state_history()` to populate the animated **History** timeline card, and `rewind` forks thread state via `graph.aupdate_state()` (restoring the linked trip revision when recorded).
- **Tactical Markdown Output:** All specialists and the synthesizer share `MARKDOWN_STYLE_RULES` (`###` section headings rendered as `.mdHeading`, bullet lists, bold place names linked to interactive map chips, bold attribute labels, single-backtick time/price pills).

---

### Workflow 3: Proactive Trip Guardian (`backend/app/swarm/guardian/`)

Long-lived, event-driven workflow that proactively detects trip disruptions, computes parallel deterministic recovery options, notifies the user, and waits durably in PostgreSQL for approval.

```mermaid
flowchart TD
    T["Celery Beat (6h) / POST /guardian/scan"] --> DD["detect_disruption"]
    DD -- "no action" --> E(["END"])
    DD -- "Send() parallel strategies" --> SC["run_scenario: indoor_swap / day_swap / deal_or_budget_rebalance"]
    SC --> SO["synthesize_options (verbatim deltas)"]
    SO --> AW["await_user_decision (agent_workflow_runs + NotificationRelay + interrupt)"]
    AW -- "POST /guardian/runs/{id}/resolve" --> AR["apply_resolution (apply or dismiss)"]
    AR --> E
```

- **Zero-LLM Cost Control:** Celery Beat task `guardian_check_active_trips_task` runs every 6 hours, skips immediately when `check_llm_agent_capability()` returns `available=False`, and checks only upcoming trips (`<= 14 days`) for users with `preferences.guardian_enabled == True`.
- **Deterministic Delta Fidelity:** `synthesize_options_node` writes concise titles/summaries/pros/cons while preserving exact `walking_delta_mins` and `budget_delta` values produced by `run_scenario_node`.
- **UI & API:** Active `awaiting_approval` runs surface as `GuardianAlertBanner` inside `TripWorkspace.tsx` with **Apply Option** and **Dismiss** actions backed by `POST /api/trips/{trip_id}/guardian/runs/{run_id}/resolve`.

---

### Workflow 4: Multi-Document Booking & Receipt Reconciler (`backend/app/swarm/reconciler/`)

Batch upload workflow (`POST /api/trips/{trip_id}/documents/reconcile`, 1–10 files via `read_wallet_upload`) with a clean zero-LLM fallback returning `{"mode": "deterministic_fallback", ...}` when no LLM is configured.

```mermaid
flowchart TD
    IN["intake_documents (safe decode/bounds)"] -- "Send() per file" --> EX["extract_single_document (parallel)"]
    EX --> RC["reconcile_against_trip (PNR dedupe + transfer mismatch)"]
    RC --> CB["confirm_batch_diff (agent_workflow_runs + interrupt)"]
    CB -- "POST /documents/reconcile/{id}/confirm" --> CM["commit_reconciled_batch (selected items or dismiss)"]
    CM --> E(["END"])
```

- **Cross-Document Conflict Detection:** Compares extracted confirmation codes (PNRs) against both existing `trip_tickets` (`DUPLICATE_EXISTING_TICKET`) and other files in the same batch (`DUPLICATE_IN_BATCH`), plus flags flight arrival vs. hotel check-in date mismatches (`TRANSFER_DATE_MISMATCH`).
- **Single Batch Approval:** Pauses via `interrupt({"type": "RECONCILER_BATCH_DIFF", ...})` so the user reviews tickets, expenses, and conflict alerts together in `BatchReconcileDiff.tsx` (duplicates unchecked by default) before confirming selected `item_id`s.

---

## 5. Evaluation Harness & Verified Metrics

Paladio includes an offline, deterministic benchmark harness (`backend/app/bench/langgraph_eval.py`) that validates grounding, tool scoping, self-repair, and durable HITL pause/resume with zero API cost:

```bash
cd backend && MOCK_PALADIO_CORE=1 ../.venv/bin/python -m app.bench.langgraph_eval
```

Verified output:

| Workflow | Metric | Measured Result |
| :--- | :--- | :--- |
| **AI Deep Plan** | Hallucinated POI IDs rejected / leaked | `1` rejected / **`0` leaked** |
| **AI Deep Plan** | Grounded candidate swaps accepted | `1` / `1` |
| **Multi-Agent Concierge** | Flat tool surface vs. avg specialist tool scope | `87` -> `23.0` (**73.6% reduction**) |
| **Multi-Agent Concierge** | `ItineraryValidator` self-repair triggered | `true` |
| **Multi-Agent Concierge** | Checkpoints recorded for rewind/time-travel | `12` |
| **Trip Guardian** | Durable `interrupt()` pause & resume completion | `guardian_paused: true`, `guardian_completed: true` |
| **Document Reconciler** | Duplicate conflict detection & selective commit | `1` conflict caught, `1` selected ticket committed |
