"""State and runtime context schemas for the Multi-Agent Trip Concierge."""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime

SpecialistName = Literal[
    "itinerary_specialist",
    "transit_weather_specialist",
    "budget_expenses_specialist",
    "bookings_collections_specialist",
]


@dataclass(slots=True)
class ConciergeContext:
    """Non-checkpointed execution dependencies injected per turn."""

    user: Any = None
    session: Any = None
    event_queue: Any = None
    turn_id: str = ""
    cancel_event: Any = None
    model: Any = None
    destination_city: str = ""
    specialist_executor: Any = None  # Optional test hook for deterministic unit tests
    supervisor_decider: Any = None  # Optional test hook for deterministic unit tests
    synthesizer: Any = None  # Optional test hook for deterministic unit tests
    proposal_executor: Any = None  # Optional test hook for deterministic unit tests
    max_hops: int = 5
    max_validation_retries: int = 2
    extra: dict[str, Any] = field(default_factory=dict)


def resolve_concierge_context(
    runtime: Runtime[ConciergeContext] | None,
) -> ConciergeContext:
    if runtime is not None and runtime.context is not None:
        return runtime.context
    return ConciergeContext()


class ConciergeState(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    trip_id: str
    user_id: str
    user_message: str
    trip_digest: str
    memory_context: list[str]
    plan_steps: list[dict[str, Any]]
    current_step_index: int
    active_specialist: str | None
    task_instruction: str | None
    specialist_outputs: Annotated[list[dict[str, Any]], operator.add]
    tools_called: Annotated[list[str], operator.add]
    mutated: bool
    mutated_revisions: Annotated[list[int], operator.add]
    validation_issues: list[dict[str, Any]]
    validation_retries: int
    pending_proposal: dict[str, Any] | None
    proposal_decision: dict[str, Any] | None
    last_revision: int | None
    final_response: str | None
    turn_id: str
    turn_complete: bool
