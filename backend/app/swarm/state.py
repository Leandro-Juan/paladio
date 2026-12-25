import operator
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime


@dataclass(slots=True)
class SwarmContext:
    """Non-checkpointed execution dependencies and run/test knobs."""

    engine: Any = None
    travel_data_provider: Any = None
    ml_scorer: Any = None
    user_id: str = "default_user"
    auto_verify: bool = False
    test_mode: bool = False
    test_data: dict[str, Any] | None = None
    existing_trips: list[dict[str, Any]] | None = None
    force_ticket_parse: bool = False
    ai_deep_plan: bool = False
    llm_available: bool = False
    max_semantic_refinements: int = 2


def resolve_swarm_context(runtime: Runtime[SwarmContext] | None) -> SwarmContext:
    """Return the active SwarmContext or defaults when a node is called directly."""
    if runtime is not None and runtime.context is not None:
        return runtime.context
    return SwarmContext()


def emit_swarm_progress(event: str, data: str, status: str = "running") -> None:
    """Emit a custom progress event inside LangGraph stream_mode=['updates', 'custom']."""
    try:
        from langgraph.config import get_stream_writer

        writer = get_stream_writer()
        writer({"event": event, "status": status, "data": data})
    except RuntimeError:
        # Safe no-op when nodes/use cases are invoked outside a LangGraph streaming run.
        return


class SwarmInput(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    prompt: str | None
    booking_text: str | None
    booking_anchors: dict[str, Any] | None
    manual_constraints: dict[str, Any] | None
    user_language: str | None
    trip_id: str | None
    participants: list[dict[str, Any]] | None
    taste_profile: dict[str, Any] | None
    ai_deep_plan: bool | None


class SwarmState(SwarmInput, total=False):
    validated_itinerary: dict[str, Any] | None
    verification_completed: bool | None
    guardrail_status: Literal["PROCEED", "ABORT", "NEEDS_CONFIRMATION"] | None
    guardrail_errors: list[str] | None
    overlapping_trip: dict[str, Any] | None
    prompt_analysis: dict[str, Any] | None
    daily_pois_data: list[Any] | None
    outbound_flight: dict[str, Any] | None
    return_flight: dict[str, Any] | None
    final_itinerary: dict[str, Any] | None
    best_itinerary: dict[str, Any] | None
    current_objective_j: float | None
    best_objective_j: float | None
    refinement_iteration: int | None
    critic_issues: list[dict[str, Any]] | None
    requires_human_approval: bool | None
    pending_repaired_pois: list[Any] | None
    repair_summary: dict[str, Any] | None
    ai_deep_plan_active: bool | None
    clarification_asked: bool | None
    vibe_notes: str | None
    semantic_critic_findings: Annotated[list[dict[str, Any]], operator.add]
    semantic_refinement_iteration: int | None
    semantic_repairs_applied: list[dict[str, Any]] | None
    day_narratives: Annotated[list[dict[str, Any]], operator.add]


class SwarmOutput(TypedDict, total=False):
    booking_anchors: dict[str, Any] | None
    validated_itinerary: dict[str, Any] | None
    final_itinerary: dict[str, Any] | None
    guardrail_status: Literal["PROCEED", "ABORT", "NEEDS_CONFIRMATION"] | None
    guardrail_errors: list[str] | None
    prompt_analysis: dict[str, Any] | None
    critic_issues: list[dict[str, Any]] | None
    current_objective_j: float | None
    best_objective_j: float | None
    refinement_iteration: int | None
    verification_completed: bool | None
    outbound_flight: dict[str, Any] | None
    return_flight: dict[str, Any] | None
    ai_deep_plan_active: bool | None
    semantic_critic_findings: list[dict[str, Any]] | None
    day_narratives: list[dict[str, Any]] | None
