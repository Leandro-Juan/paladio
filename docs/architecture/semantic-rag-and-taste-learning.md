# Semantic RAG and taste learning engine

Paladio embeds POIs and user preferences into L2-normalized **768-dimensional vectors** via `EmbeddingService` (defaulting to in-process CPU ONNX via `fastembed`, with 6 optional remote or local backends), retrieves candidates in a single 4-CTE SQL RRF query with `HybridRetriever` (SQL Reciprocal Rank Fusion + composite reranking + Spatial-Semantic MMR), and ranks venues using **768-D Exponential Moving Average (EMA) taste trajectories**, **8-D Bayesian `Beta` posteriors**, and the **14-feature pure-NumPy `TasteRankerModel`**.

```mermaid
flowchart LR
    Docs["PoiDocumentBuilder v3 + Facets"] --> Embed["EmbeddingService (768-D L2)\nONNX Default or Remote Provider"]
    Embed --> PG[("PostgreSQL pgvector HNSW\n+ FTS + Trigram + Categories")]
    Prompt["User Prompt / Search"] --> Intent["PromptIntentExtractor + QueryRewriter"]
    Intent --> Ret["HybridRetriever\n4-Way SQL RRF + Composite + MMR"]
    PG --> Ret
    Signals["Implicit & Explicit TasteEvents"] --> Updater["TasteProfileUpdater\n768-D Signed EMA + 8-D Beta"]
    Updater --> Pool["Itinerary v2 Candidate Pool\ncompute_taste_score + 14-D TasteRankerModel"]
    Ret --> Pool
```

## 768-D embedding layer (`OnnxEmbeddingProvider` & `EmbeddingService`)

Running embeddings through an external Ollama daemon previously added container startup latency, GPU/VRAM contention, and network hop failures. Paladio now defaults to an in-process CPU ONNX runtime while allowing administrators to switch embedding backends dynamically without changing vector storage or schemas:

- **Default in-process CPU ONNX (`OnnxEmbeddingProvider`, `backend/app/infrastructure/providers/onnx_embedding_provider.py`)**: Embeds text directly inside Python using quantized CPU ONNX (`fastembed`, default `nomic-ai/nomic-embed-text-v1.5-Q`, baked into `/opt/models/fastembed` during Docker build). Honors `FASTEMBED_THREADS`, `FASTEMBED_OFFLINE`, and `FASTEMBED_IDLE_TIMEOUT_SECONDS` (immediately unloading after `embed_text` via `gc.collect()` and `malloc_trim(0)` when `<= 0`, plus `unload_idle_models()`).
- **Configurable multi-provider embeddings (`EmbeddingService` & `RemoteEmbeddingProvider`, `backend/app/services/embedding_service.py`, `backend/app/infrastructure/providers/remote_embedding_provider.py`)**: Admins can configure `onnx` (built-in), `openai`, `google`, `ollama`, `openrouter`, `together`, or `custom_openai` (vLLM / TEI / LocalAI) via **Settings** (`/config`, stored in `system_config` under `embedding_config`) or `EMBEDDING_*` environment variables. Switching providers clears cached category anchor vectors across `PromptIntentExtractor`, `TasteService`, and `/api/system/taste-profile`.
- **Strict 768-D L2-normalized contract**: `validate_and_normalize_vector` and `validate_and_normalize_batch` enforce `768` dimensions (sending `dimensions=768` or `outputDimensionality=768` where supported), reject `NaN`/`Inf`, near-zero norms (`< 1e-6`), and uniform vectors, and normalize every output to unit L2 length. Task-aware prefixes (`search_query:` / `search_document:` for `nomic` models; `RETRIEVAL_QUERY` / `RETRIEVAL_DOCUMENT` for Google Gemini) align short queries with POI documents.
- **Versioned POI documents & provenance (`PoiDocumentBuilder`)**: `backend/app/engine/hydration/document_builder.py` (`DOCUMENT_VERSION = 3`) produces deterministic, boilerplate-free 100–220 token POI texts (omitting raw prices and opening hours so SQL filters handle them) paired with controlled facets from `backend/app/engine/hydration/facet_extractor.py` and `doc_quality` grades (`A`/`B`/`C`). `needs_reembedding()` flags POIs when vectors are missing, `embedding_text_hash` changes, `embedding_model` changes, or `embedding_version < 3`.
- **Zero-LLM `PromptIntentExtractor` (`backend/app/engine/nlp/intent_extractor.py`)**: Projects trip prompts onto 8 curated 768-D `CATEGORY_ANCHORS`, blends lexical boosts and negation parsing, matches mandatory POIs via `rapidfuzz` against the destination DB catalog, and feeds `QueryRewriter` without calling a generative LLM.

## Hybrid SQL RRF retrieval, composite reranking, and MMR

`QueryRewriter` (`backend/app/engine/retrieval/query_rewriter.py`) deterministically extracts `required_facets` (`rain_friendly`, `indoor_outdoor`, `budget_tier`, `themes`, `vibes`), `max_cost_eur`, `max_tier`, `target_categories`, `lexical_keywords`, and multilingual subqueries (`EN_TO_LOCAL_VOCAB`). `HybridRetriever.search_hybrid` (`backend/app/engine/retrieval/hybrid_retriever.py`) then filters `city_scope` (destination match, `max_tier`, `max_cost_eur`, `require_rain_friendly`, and `exclude_transit`), applies `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` and `SET LOCAL hnsw.ef_search = 100`, and fuses **four ranked SQL CTEs** in one SQL query using Reciprocal Rank Fusion (`1 / (60 + rank)`):

1. **Vector cosine similarity (`semantic_rank`)**: `pgvector` HNSW index (`m=16, ef_construction=128`) on `attractions.embedding` (`LIMIT 150`, default `w_vec = 0.50`; `0.55` in `GET /api/pois/search`).
2. **Full-text search (`fts_rank`)**: PostgreSQL `tsvector` GIN index using `immutable_unaccent` and `websearch_to_tsquery` over `name`, `neighborhood`, and `description` (`LIMIT 100`, default `w_fts = 0.30`; `0.25` in `GET /api/pois/search`).
3. **Fuzzy trigram matching (`trgm_rank`)**: `pg_trgm` GIN index (`immutable_unaccent(lower(name))`) matching misspellings and partial names across `name` and `aliases` (`LIMIT 50`, default `w_trgm = 0.20`).
4. **Target category authority (`category_rank`)**: Category-matched candidates ordered by `tier ASC`, `iconicity_score DESC`, and description presence (`LIMIT 150`, default `w_cat = 0.35`).

Up to `200` fused candidates are then scored by a composite reranker combining normalized RRF (`NormRRF`), `iconicity_score`, `cat_match`, `compute_facet_match_score` (evaluating `facets` `jsonb_path_ops` with category-based indoor/outdoor inference), and `compute_info_richness_score` (`doc_quality` + description length, neighborhood, opening hours, facets/links):

- **With target categories**: `0.36 * NormRRF + 0.22 * Iconicity + 0.26 * CatMatch + 0.08 * FacetMatch + 0.08 * InfoRichness`
- **Without target categories**: `0.48 * NormRRF + 0.34 * Iconicity + 0.10 * FacetMatch + 0.08 * InfoRichness`

Finally, `apply_spatial_semantic_mmr` (`mmr_lambda = 0.70`) diversifies the result set using `0.65 * cos(e_i, e_j) + 0.35 * I(same_cat_or_taxonomy) * exp(-d_km / 0.5)` so near-duplicate venues in the same micro-block do not crowd out neighborhood variety. In `GET /api/pois/search`, exact or fuzzy name hits pivot directly to nearby 768-D similar POIs (`w_vec = 1.0`), natural-language queries execute the full `QueryRewriter` + `HybridRetriever` pipeline, and empty-query recommendations blend `user.embedding` 768-D cosine similarity (`0.27`) with `iconicity_score` (`0.65`) and `InfoRichness` (`0.08`).

## 768-D taste learning, 8-D harmonics, and 14-feature `TasteRankerModel`

In production Itinerary v2 (`run_itinerary_v2_pipeline` -> `build_candidate_pool`), personalization operates directly over **768-D continuous semantic embeddings**, **8-D Bayesian `Beta` posteriors**, and a **14-feature learned ranker** rather than the earlier 16-D fixed-weight encoder:

- **768-D signed EMA hypersphere (`SemanticLearningEngine`, `backend/app/engine/scoring/semantic_learning.py`)**: `users.embedding` and `user_taste_profiles.embedding` persist unit L2-normalized 768-D taste vectors (starting from a uniform unit prior `1 / sqrt(768)`). `apply_signed_ema_update` moves the user vector toward positive signals and away from negative signals with `180.0`-day half-life decay (`base_gamma = 0.30` during cold start `< 10` events, `0.15` thereafter in `TasteProfileUpdater`; `0.20` for `prompt_text` / `0.35` for `prompt_affinities` in `MLScorer`) before re-normalizing onto the unit hypersphere.
- **8-D harmonic projection & Taste Star radar**: `project_to_8d_harmonics` and `synthesize_768d_from_harmonics` map between the opaque 768-D vector and 8 interpretable `TAG_KEYS` (`art_culture`, `history_heritage`, `nature_outdoors`, `architecture`, `food_culinary`, `nightlife`, `shopping`, `scenic_views`) via cosine similarity to `CATEGORY_ANCHORS`, powering Control Center's **Taste Star** (`GET /api/system/taste-profile`).
- **Bayesian posteriors, implicit mining, and group consensus (`TasteProfileUpdater` & `TripTasteAggregator`, `backend/app/engine/scoring/taste_engine.py`)**:
  - `UserTasteProfile` (`user_taste_profiles` + `taste_events`) maintains `Beta(alpha, beta)` posteriors (`prior alpha = 2.0, beta = 2.0`, 180-day decay, hard-dislike veto at `mean <= 0.18` with `alpha + beta >= 6.0`) over categories, cuisines, and seasonal/time-of-day `contextual_profiles`, alongside per-POI `poi_priors` (`score_delta`, `hard_veto`, 180-day repeat-visit decay), `behavioral_params` (walking cap, stops/day, chronotype, pace), and `economic_profile` (price sensitivity and lodging/flight/deal preferences).
  - `ImplicitSignalExtractor` records typed `TasteEvent`s from itinerary revision diffs (`STOP_ADDED`, `STOP_REMOVED` disambiguated into `SAME_CATEGORY_SWAP`, `DISTANCE_OUTLIER`, `PACE_OVERLOAD`, or `TASTE_DISLIKE`), locks/unlocks, pace and day-bounds edits, post-trip `STOP_KEPT` harvests, collections, wallet bookings, deal feedback, prompts, and chat preferences.
  - `TripTasteAggregator` combines multi-traveler profiles using least-misery fairness (`0.60 * weighted_mean + 0.40 * min`, organizer weight `1.15`), union hard vetoes, conservative behavioral/economic intersections, and a normalized weighted 768-D centroid.
- **Itinerary v2 `compute_taste_score` and 14-feature `TasteRankerModel` (`backend/app/engine/candidate_pool.py`, `backend/app/engine/scoring/learned_ranker.py`)**:
  - `compute_taste_score` scores candidate POIs (`[0.0, 100.0]`) from hard vetoes, 768-D cosine similarity (`vec_sim`) + `iconicity_score` (or `HybridRetriever` similarity), 8-D `BetaPosterior` `tag_affinities` + seasonal `contextual_profiles`, keyword/cuisine/price-sensitivity terms, repeat-visit decay, and deterministic `crc32` uncertainty exploration.
  - Once a user has `n_samples >= 5`, `compute_taste_score` blends in `TasteRankerModel.predict_score` up to weight `alpha_r = min(0.40, n_samples / 80.0)`. `TasteRankerModel` is a pure-NumPy **pointwise logistic + pairwise Bradley-Terry preference ranker** (`STOP_ADDED` vs `SAME_CATEGORY_SWAP` `STOP_REMOVED` pairs) with L2 Bayesian shrinkage (`l2_prior_reg = 0.35`, `n_iters = 120`, `lr = 0.15`) toward domain priors (`PRIOR_WEIGHTS`) across **14 features**:
    `sim_768d`, `cat_affinity`, `cat_uncertainty`, `iconicity`, `tier_norm`, `cost_norm`, `duration_norm`, `time_of_day_fit`, `context_fit`, `is_meal`, `price_sensitivity_fit`, `distance_norm`, `repeat_penalty`, and `group_min_affinity`.
  - `TasteService.record_events` (`backend/app/application/taste/taste_service.py`) and Celery Beat's daily `04:00 UTC` `retrain_taste_profiles_task` refit per-user ranker weights from up to `250` recent `taste_events`.

## Secondary / legacy 16-D `PoiEncoder` and `HybridSovereignScorer`

Earlier iterations used a JAX/Flax MLP over a **16-D `PoiEncoder`** feature vector (`backend/app/engine/scoring/features.py`, `FEATURE_DIM = 16`: `[0..7]` normalized cost, duration, rating, log-reviews, raw rating/reviews, free flag, outdoor flag; `[8..15]` 8 multi-hot category tags). `HybridSovereignScorer` (`backend/app/infrastructure/scoring/hybrid_scorer.py`) replaced that untrained MLP in pure NumPy using fixed heuristic weights (`w_quality = 0.35`, `w_affinity = 0.40`, `w_pacing = 0.15`, `w_budget = 0.10`) and 8-tag online SGD (`learning_rate = 0.15`, `l2_reg = 0.01`).

!!! note "Where 16-D `PoiEncoder` still remains wired"
    The primary Itinerary v2 pipeline (`build_candidate_pool` -> `compute_taste_score` -> `TasteRankerModel`) no longer uses `PoiEncoder` or `HybridSovereignScorer` whenever PostgreSQL holds hydrated city POIs (`>= 5` Tier 1/2 sights). The 16-D encoder remains active only in two legacy/bridge paths:

    1. **`MLScorer` (`backend/app/infrastructure/engine/ml_scorer.py`)**: Called by `FetchTravelContextUseCase` (`planner_scrape`) to populate `ml_affinity_score` for the non-DB `InMemoryPoiRepository` fallback and by `CppOptimizationAdapter`, overriding the 8-tag slice with 768-D `semantic_affinities` whenever 768-D embeddings are present.
    2. **WebSocket `"feedback"` (`SwarmSessionAdapter`, `backend/app/infrastructure/swarm/swarm_session_adapter.py`)**: Encodes a 16-D POI vector for `HybridSovereignScorer.update_user`, writes the resulting 8-D `tag_affinities` and synthesized 768-D vector, and records a structured `TasteEvent` via `TasteService.record_events`.
