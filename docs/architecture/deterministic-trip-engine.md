# Deterministic trip engine and LangGraph swarm

Paladio generates itineraries through a 9-node deterministic LangGraph state machine driving an 8-stage Itinerary v2 pipeline and a critic-repair refinement loop, combining LangGraph checkpointing with zero generative LLM reliance.

## The 9-node deterministic LangGraph swarm

Mounted at `app.state.graph` (`backend/app/swarm/graph.py`), the swarm is initiated via `POST /api/trips/generate` (and resumed after HITL pauses via `POST /api/trips/generation-jobs/{job_id}/resume`) through `TripGenerationManager`, publishing `TRIP_JOB_*` progress and interrupt events over `WS /api/ws/stream` and Redis `paladio:events`.

```mermaid
flowchart LR
    Start(["START"]) --> TP["ticket_parser"]
    TP --> AC["assemble_constraints"]
    AC --> VC{"verify_constraints\n(HITL #1 interrupt)"}
    VC --> GR{"guardrails\n(Hard checks + HITL #2)"}
    GR -->|"ABORT / END"| End(["END"])
    GR -->|"PROCEED"| PA["prompt_analyzer"]
    PA --> PS["planner_scrape"]
    PS --> PO["planner_optimize"]
    PO --> PC{"planner_critic\n(Objective J)"}
    PC -->|"Issues & iter < 3"| PR["planner_repair"]
    PR --> PO
    PC -->|"Clean or iter = 3"| End
```

| Swarm node | Deterministic responsibility | Key design note |
| :--- | :--- | :--- |
| `ticket_parser` | Extracts flight windows, IATA codes, and hotel anchors from booking text | Replaced earlier Pydantic AI LLM parsing with deterministic regex/date parsers |
| `assemble_constraints` | Normalizes dates, airports, budget, and depot fields into `TravelConstraints` | Validates structure via Pydantic before downstream DB or C++ execution |
| `verify_constraints` | Triggers LangGraph `interrupt({"type": "VERIFICATION_REQUIRED", …})` | Bypassed automatically when `auto_verify=True` |
| `guardrails` | Rejects past dates, return < start, identical origin/dest, or trips > 30 days; raises `TRIP_OVERLAP_WARNING` interrupt on DB date collision | Prevents infeasible or accidentally overlapping trips before scraping |
| `prompt_analyzer` | Runs `PromptIntentExtractor` (768-D `EmbeddingService` anchor projection + `rapidfuzz` POI matching) and merges participant taste vectors | Extracts tastes, cuisines, pace, and mandatory POIs in milliseconds with zero LLM tokens |
| `planner_scrape` | Executes `FetchTravelContextUseCase` to ensure destination city POIs, ratings, and 768-D embeddings exist and pre-assign candidate days | Hydrates missing city data dynamically from OSM (Nominatim + Overpass) and CPU ONNX (`WikimediaEnrichmentProvider` runs in background Celery/CLI enrichment) |
| `planner_optimize` | Executes `OptimizeDailyItineraryUseCase` running the 8-stage Itinerary v2 pipeline | Solves daily subgraphs sequentially via `solve_trip_v2`, offloading each day's `paladio_core.optimize_itinerary` call via `asyncio.to_thread` |
| `planner_critic` | Audits realism issues (emits `DAY_OVERLOADED`, `DAY_UNDERLOADED`, `MEAL_GAP`, `EXCESSIVE_TRANSIT`, `ZIGZAG_ROUTING`; `CriticIssueType` also reserves `MISSING_TIER_1` and `IDLE_GAP`) and scores `J` | Evaluates 2-opt geometry (`zigzag ratio > 1.25`) to catch ping-pong routes |
| `planner_repair` | Applies targeted deterministic repairs (`MEAL_GAP`, `DAY_OVERLOADED`, `DAY_UNDERLOADED`) to `daily_pois_data` and re-routes to `planner_optimize` | Bounded at `MAX_REFINEMENT_ITERATIONS = 3` (`daily_pois_data` feeds the in-memory fallback repository when `< 5` Tier 1/2 DB POIs exist) |

!!! warning "Checkpointer volatility across backend restarts"
    `create_swarm()` uses LangGraph's in-memory `MemorySaver` by default. If `api` restarts mid-generation while paused at a `VERIFICATION_REQUIRED` or `TRIP_OVERLAP_WARNING` interrupt, `TripGenerationManager` marks interrupted jobs as `failed` and resume requires starting a fresh trip generation request from `/engine`.

## Objective score $J$ in `planner_critic`

`evaluate_itinerary_quality` in `backend/app/swarm/critic.py` quantifies itinerary realism deterministically after each optimization pass:

$$
J = (\text{total\_sights} \times 100.0) - (\text{total\_travel\_mins} \times 1.5) - \left(\sum_{i \in \text{issues}} i.\text{severity} \times 50.0\right) \times \frac{\text{critic\_strictness}}{0.75}
$$

## The 8-stage Itinerary v2 pipeline

Inside `backend/app/engine/pipeline.py`, `run_itinerary_v2_pipeline` breaks multi-day trip planning into eight composable stages so C++ branch-and-bound sees compact, well-clustered daily subgraphs (`N <= 64`) rather than an intractable city-wide graph (in code, candidate pooling runs before deriving city center and dining rhythms for the trip frame):

1. **Candidate pool (`build_candidate_pool`)**: Gathers 100% of Tier 1/2 sights, top personalized POIs retrieved via 768-D Hybrid RRF + MMR (when a `user_vector` is available, falling back to `find_by_city`) and scored by `compute_taste_score` (768-D similarity, 8-D `tag_affinities`, and `TasteRankerModel` when `n_samples >= 5`), mandatory stops, and candidate meal venues.
2. **Trip frame (`build_trip_frame`)**: Computes usable daily time windows from flight arrival/departure hours, hotel depot coordinates (defaulting to the coordinate-wise median of Tier 1/2 sights if unanchored), pace caps, and local dining rhythms (`compute_city_rhythm_profile`).
3. **Trip-level submodular selection (`select_trip_pois`)**: Locks mandatory and iconic stops first, then runs submodular greedy selection balancing category diversity against utility.
4. **Day assignment (`assign_pois_to_days`)**: Groups sights into walking bundles and anchor seeds using regret-2 insertion and Hungarian assignment so neighboring POIs share the same day.
5. **Budget allocation (`allocate_trip_budget`)**: Distributes available discretionary budget pro-rata across active days using live FX conversions.
6. **Sequential C++20 daily solving (`solve_trip_v2`)**: Iterates sequentially across days (carrying forward meal deduplication and unspent budget), flattens each day's Valhalla/transit matrices, offloads `paladio_core.optimize_itinerary` via `asyncio.to_thread` (with GIL released), and runs post-solve 2-opt smoothing, `snap_corridor_meals`, and `verify_day_schedule`.
7. **Budget slack redistribution (`redistribute_budget_slack`)**: Whenever `unspent_budget_eur > 5.0` after a day solves, splits the surplus equally across remaining subsequent days.
8. **Explainable synthesis**: Attaches day themes, selection reason codes, and explicit lists of `dropped_pois` explaining why omitted venues did not fit.
