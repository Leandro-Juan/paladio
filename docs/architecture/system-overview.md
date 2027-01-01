# System architecture overview

Paladio separates deterministic travel planning, mathematical route optimization, and local semantic search from optional conversational Large Language Model (LLM) interfaces across a self-hosted Docker Compose stack (7 long-running services plus one-shot `migrate`) and a Clean Architecture backend.

## Why deterministic planning replaces end-to-end LLM chains

Earlier iterations delegated booking parsing, constraint extraction, and route scoring to local LLM calls and an untrained JAX Multi-Layer Perceptron (MLP), which introduced non-deterministic schedules, latency spikes, and arithmetic errors. Paladio now enforces a strict architectural split:

- **Deterministic generation and optimization**: Booking text parsing, constraint assembly, 768-dimensional semantic embedding (`fastembed` CPU ONNX by default, or configurable providers via `EmbeddingService`), Bayesian + `TasteRankerModel` venue scoring, and daily itinerary scheduling (`paladio_core` C++20) run without generative LLM calls.
- **Optional LLM integrations**: Generative LLMs (13 supported providers via `LLMService`) are optional and isolated to `llm_gate.py`-gated LangGraph workflows (`backend/app/swarm/`, `backend/app/agent/graph/` — see [LangGraph Agentic Workflows](langgraph-agents.md)), opt-in Wallet document parsing (`travel_document_scanner.py`), and LLM translation fallback (`translation_service.py`).

## Clean Architecture backend boundaries

The backend (`backend/app/`) enforces dependency inversion so domain entities and solvers stay decoupled from FastAPI routers, SQLAlchemy ORM sessions, and external HTTP scrapers.

```mermaid
flowchart TB
    API["app/api & app/agent & app/mcp (Transport)"] --> App["app/application & app/use_cases & app/services"]
    App --> Domain["app/domain (Entities & ABC Ports)"]
    App --> Engine["app/engine (Itinerary v2, Scoring, NLP, Market)"]
    Swarm["app/swarm & app/agent/graph (4 Durable LangGraph Workflows)"] --> App
    Adapters["app/adapters & app/infrastructure & app/db (SQL, ONNX, Valhalla, Fares)"] --> Domain
    Engine -->|"optimize_itinerary (TCOPTW)"| CPP["paladio_core (C++20 TCOPTW / TSPTW / TSP)"]
    App -->|"solve_tsptw / solve_tsp_tour"| CPP
```

| Layer | Responsibility | Key modules |
| :--- | :--- | :--- |
| **Domain** | Pure entities (`City`, `Poi`, `UserTasteProfile`, `MergedTripTasteProfile`, `TasteEvent`), 10 `abc.ABC` port interfaces, ISO currency codes | `backend/app/domain/` |
| **Application, Services & Use Cases** | Trip editing, revision snapshots, `TripReoptimizationService` (`solve_tsptw`/`solve_tsp_tour`), `RoutingService`, `TransitDerivationService`, `FareResolver`, `EmbeddingService`, `LLMService`, expense settlement, participants, tickets, collections, taste service | `backend/app/application/`, `backend/app/services/`, `backend/app/use_cases/` |
| **Core Engine** | 8-stage Itinerary v2 pipeline, `PromptIntentExtractor`, SQL RRF retrieval, `TasteProfileUpdater` & `TasteRankerModel`, Deal Engine | `backend/app/engine/` |
| **LangGraph Workflows** | 4 durable `StateGraph` workflows (Generation Swarm + AI Deep Plan, Multi-Agent Trip Concierge, Proactive Trip Guardian, Multi-Document Reconciler) backed by pooled `AsyncPostgresSaver` & `AsyncPostgresStore` ([details](langgraph-agents.md)) | `backend/app/swarm/`, `backend/app/agent/graph/` |
| **Adapters, Persistence & Packaging** | Async SQLAlchemy ORM (`app/db/`), repositories, `OnnxEmbeddingProvider` & `RemoteEmbeddingProvider`, `HybridSovereignScorer`, OSM/PBF/Wikimedia ingest, `CppOptimizationAdapter`, `.trip` packaging, wallet encryption | `backend/app/adapters/`, `backend/app/infrastructure/`, `backend/app/db/`, `backend/app/trip_package/`, `backend/app/wallet/` |
| **Transport & Workers** | 16 FastAPI router modules, 2 WebSockets, FastMCP `/mcp` mount, and 20 Celery tasks across 3 queues | `backend/app/api/`, `backend/app/agent/`, `backend/app/mcp/`, `backend/app/tasks.py` |

## Dynamic data invariant and zero-legacy policy

Two repository-wide engineering invariants shape every subsystem in Paladio:

1. **Dynamic data everywhere**: Production paths across the frontend, backend, swarm, and C++ core never emit mock itineraries, synthetic fallback POIs, or hardcoded pricing catalogs. Data is loaded dynamically from PostgreSQL 16 (TimescaleDB + `pgvector`), OpenStreetMap/Wikidata/Wikimedia, Valhalla/GTFS feeds, live exchange rates, or user input, failing fast when required data is missing.
2. **Zero legacy compatibility shims**: Routes, schemas, and storage tables evolve cleanly in place without `/api/v1` version aliases, schema synonym fields, or backward-compatibility wrappers (for example, the obsolete `city_transit_fares` table was dropped outright in favor of the normalized 13 derived GTFS tables + `transit_cache` and `transit_fare_quotes`).
