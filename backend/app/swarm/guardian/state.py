"""State and runtime context for the long-lived proactive Trip Guardian graph."""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypedDict

from langgraph.runtime import Runtime

TriggerType = Literal["WEATHER_STORM", "DEAL_DROP", "FLIGHT_SHIFT", "MANUAL_SCAN"]


@dataclass(slots=True)
class GuardianContext:
    """Non-checkpointed execution dependencies for Guardian workflow runs."""

    session_factory: Any = None
    user: Any = None
    disruption_detector: Any = None  # Optional test hook
    scenario_runner: Any = None  # Optional test hook
    options_synthesizer: Any = None  # Optional test hook
    resolution_applier: Any = None  # Optional test hook
    notification_sender: Any = None  # Optional test hook
    extra: dict[str, Any] = field(default_factory=dict)


def resolve_guardian_context(
    runtime: Runtime[GuardianContext] | None,
) -> GuardianContext:
    if runtime is not None and runtime.context is not None:
        return runtime.context
    return GuardianContext()


class GuardianState(TypedDict, total=False):
    run_id: str
    trip_id: str
    user_id: str
    trigger_type: TriggerType
    trigger_payload: dict[str, Any]
    has_disruption: bool
    disruption_summary: str
    affected_days: list[int]
    base_revision: int | None
    trip_destination: str
    user_language: str
    scenario_results: Annotated[list[dict[str, Any]], operator.add]
    synthesized_options: list[dict[str, Any]]
    headline: str
    decision: dict[str, Any] | None
    applied_result: dict[str, Any] | None
    status: str
