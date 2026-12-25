import logging

import httpx
from app.schemas.itinerary import TravelConstraints
from app.swarm.agents.day_narrator import (
    dispatch_narrator,
    merge_narratives_node,
    narrate_day_node,
    narrator_gate_node,
)
from app.swarm.agents.llm_prompt_analyzer import llm_prompt_analyzer_node
from app.swarm.agents.prompt_analyzer import prompt_analyzer_node
from app.swarm.agents.semantic_critic import (
    apply_semantic_repairs_node,
    dispatch_semantic_critic,
    merge_semantic_critique_node,
    semantic_critic_day_node,
    semantic_critic_gate_node,
)
from app.swarm.agents.ticket_parser import ticket_parser_node
from app.swarm.critic import (
    MAX_REFINEMENT_ITERATIONS,
    planner_critic_node,
)
from app.swarm.nodes.constraint_builder import assemble_constraints_node
from app.swarm.nodes.guardrails import confirm_overlap_node, evaluate_guardrails_node
from app.swarm.nodes.verify_constraints import verify_constraints_node
from app.swarm.repair import confirm_repair_node, planner_repair_node
from app.swarm.state import (
    SwarmContext,
    SwarmInput,
    SwarmOutput,
    SwarmState,
    emit_swarm_progress,
    resolve_swarm_context,
)
from app.use_cases.fetch_travel_context import FetchTravelContextUseCase
from app.use_cases.optimize_daily_itinerary import OptimizeDailyItineraryUseCase
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import RetryPolicy
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError

logger = logging.getLogger(__name__)

__all__ = [
    "IO_RETRY_POLICY",
    "MAX_REFINEMENT_ITERATIONS",
    "create_swarm",
    "planner_optimize_node",
    "planner_scrape_node",
]


def _is_transient_error(exc: Exception) -> bool:
    """Return True only for transient I/O errors eligible for RetryPolicy."""
    if isinstance(
        exc,
        (
            httpx.HTTPError,
            TimeoutError,
            ConnectionError,
            OSError,
            OperationalError,
            InterfaceError,
        ),
    ):
        return True
    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
        return True
    return False


IO_RETRY_POLICY = RetryPolicy(
    max_attempts=3,
    initial_interval=0.5,
    backoff_factor=2.0,
    jitter=True,
    retry_on=_is_transient_error,
)


async def planner_scrape_node(
    state: SwarmState, runtime: Runtime[SwarmContext] | None = None
) -> dict:
    logger.info(
        "--- [PHASE: PLANNER] Scraping dynamic data (Flights, Hotels, Restaurants) ---"
    )
    constraints_dict = state.get("validated_itinerary")
    if not constraints_dict:
        raise RuntimeError("Missing validated itinerary for scraping phase.")
    constraints = TravelConstraints(**constraints_dict)

    ctx = resolve_swarm_context(runtime)
    provider = ctx.travel_data_provider
    if not provider:
        raise ValueError("travel_data_provider must be provided in SwarmContext")

    engine = ctx.engine
    ml_scorer = ctx.ml_scorer or (
        getattr(engine, "ml_scorer", None) if engine else None
    )
    use_case = FetchTravelContextUseCase(data_provider=provider, ml_scorer=ml_scorer)
    emit_swarm_progress(
        "SCRAPING_DYNAMIC_DATA",
        "Fetching POIs, restaurants, and transit fares concurrently...",
    )

    context = await use_case.execute(constraints, ctx.test_data, user_id=ctx.user_id)
    return {
        **context,
        "best_itinerary": None,
        "best_objective_j": None,
        "refinement_iteration": 0,
        "critic_issues": [],
        "pending_repaired_pois": None,
        "repair_summary": None,
    }


async def planner_optimize_node(
    state: SwarmState, runtime: Runtime[SwarmContext] | None = None
) -> dict:
    logger.info("--- [PHASE: PLANNER] Optimizing Itinerary ---")
    constraints_dict = state.get("validated_itinerary")
    if not constraints_dict:
        raise RuntimeError("Missing validated itinerary for optimization phase.")

    constraints = TravelConstraints(**constraints_dict)

    engine = resolve_swarm_context(runtime).engine
    use_case = OptimizeDailyItineraryUseCase(engine)
    emit_swarm_progress(
        "EVALUATING_ROUTES",
        "Running C++20 route & budget optimization...",
    )

    tp = getattr(constraints, "taste_profile", None) or {}
    u_vec = tp.get("embedding") if isinstance(tp, dict) else None
    final_itinerary = await use_case.execute(
        constraints,
        state.get("daily_pois_data", []),
        state.get("outbound_flight"),
        state.get("return_flight"),
        user_vector=u_vec if isinstance(u_vec, list) and len(u_vec) == 768 else None,
    )
    return {"final_itinerary": final_itinerary}


def create_swarm(checkpointer=None, store=None):
    workflow = StateGraph(
        SwarmState,
        context_schema=SwarmContext,
        input_schema=SwarmInput,
        output_schema=SwarmOutput,
    )
    workflow.add_node("ticket_parser", ticket_parser_node)
    workflow.add_node("assemble_constraints", assemble_constraints_node)
    workflow.add_node("verify_constraints", verify_constraints_node)
    workflow.add_node(
        "evaluate_guardrails",
        evaluate_guardrails_node,
        retry_policy=IO_RETRY_POLICY,
    )
    workflow.add_node("confirm_overlap", confirm_overlap_node)
    workflow.add_node(
        "prompt_analyzer",
        prompt_analyzer_node,
        retry_policy=IO_RETRY_POLICY,
    )
    workflow.add_node(
        "llm_prompt_analyzer",
        llm_prompt_analyzer_node,
        retry_policy=IO_RETRY_POLICY,
    )
    workflow.add_node(
        "planner_scrape",
        planner_scrape_node,
        retry_policy=IO_RETRY_POLICY,
    )
    workflow.add_node("planner_optimize", planner_optimize_node)
    workflow.add_node("planner_critic", planner_critic_node)
    workflow.add_node(
        "planner_repair",
        planner_repair_node,
        retry_policy=IO_RETRY_POLICY,
    )
    workflow.add_node("confirm_repair", confirm_repair_node)
    # AI Deep Plan (Send() map-reduce semantic critic + reflection + narrator)
    workflow.add_node("semantic_critic_gate", semantic_critic_gate_node)
    workflow.add_node(
        "semantic_critic_day",
        semantic_critic_day_node,
        retry_policy=IO_RETRY_POLICY,
    )
    workflow.add_node("merge_semantic_critique", merge_semantic_critique_node)
    workflow.add_node("apply_semantic_repairs", apply_semantic_repairs_node)
    workflow.add_node("narrator_gate", narrator_gate_node)
    workflow.add_node(
        "narrate_day",
        narrate_day_node,
        retry_policy=IO_RETRY_POLICY,
    )
    workflow.add_node("merge_narratives", merge_narratives_node)

    workflow.add_edge(START, "ticket_parser")
    workflow.add_edge("ticket_parser", "assemble_constraints")
    workflow.add_edge("assemble_constraints", "verify_constraints")
    workflow.add_edge("verify_constraints", "evaluate_guardrails")
    workflow.add_edge("prompt_analyzer", "llm_prompt_analyzer")
    workflow.add_edge("llm_prompt_analyzer", "planner_scrape")
    workflow.add_edge("planner_scrape", "planner_optimize")
    workflow.add_edge("planner_optimize", "planner_critic")
    workflow.add_conditional_edges(
        "semantic_critic_gate",
        dispatch_semantic_critic,
        ["semantic_critic_day", "narrator_gate", END],
    )
    workflow.add_edge("semantic_critic_day", "merge_semantic_critique")
    workflow.add_conditional_edges(
        "narrator_gate",
        dispatch_narrator,
        ["narrate_day", "merge_narratives"],
    )
    workflow.add_edge("narrate_day", "merge_narratives")
    workflow.add_edge("merge_narratives", END)

    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    return workflow.compile(checkpointer=checkpointer, store=store)
