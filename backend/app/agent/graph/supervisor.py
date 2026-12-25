"""Supervisor router node dispatching to scoped specialist subgraphs via Command."""

from __future__ import annotations

import logging
from typing import Literal

from langgraph.runtime import Runtime
from langgraph.types import Command
from pydantic import BaseModel

from app.agent.events import AgentServerEvent
from app.agent.graph.state import (
    ConciergeContext,
    ConciergeState,
    resolve_concierge_context,
)
from app.services.llm_service import LLMService

logger = logging.getLogger(__name__)

SupervisorTarget = Literal[
    "itinerary_specialist",
    "transit_weather_specialist",
    "budget_expenses_specialist",
    "bookings_collections_specialist",
    "synthesize_response",
]


class SupervisorDecision(BaseModel):
    """Structured routing decision emitted by the Supervisor agent."""

    next_specialist: SupervisorTarget
    task_instruction: str
    reasoning_short: str = ""


_SUPERVISOR_INSTRUCTIONS = (
    "You are the Trip Concierge Supervisor coordinating 4 specialist subgraphs:\n"
    "- itinerary_specialist: stops, meals, schedules, pacing, day optimization (C++20), locks, undo.\n"
    "- transit_weather_specialist: public transit, directions, passes, weather forecasts, weather swaps, flight/hotel deals.\n"
    "- budget_expenses_specialist: expenses, budgets, currency conversion, participant splits, settlements.\n"
    "- bookings_collections_specialist: tickets, boarding passes, hotel bookings, saved places, collections, collaborators.\n"
    "- synthesize_response: choose ONLY when every part of the user's request is answered or resolved.\n"
    "If validation_issues is non-empty, delegate immediately to the specialist that can repair those issues. "
    "Never re-run a specialist unnecessarily once its output covers its part of the request."
)


async def _emit_stage(
    ctx: ConciergeContext,
    specialist: str,
    summary: str,
) -> None:
    if ctx.event_queue is not None:
        await ctx.event_queue.put(
            AgentServerEvent(
                event="agent_stage",
                turn_id=ctx.turn_id,
                specialist=specialist,
                stage_summary=summary,
            )
        )


async def supervisor_router_node(
    state: ConciergeState,
    runtime: Runtime[ConciergeContext] | None = None,
) -> Command[SupervisorTarget]:
    """Routes the active turn to the next specialist subgraph or synthesis."""
    ctx = resolve_concierge_context(runtime)
    step_index = int(state.get("current_step_index") or 0)
    turn_id = state.get("turn_id") or ""
    outputs = [
        o
        for o in (state.get("specialist_outputs") or [])
        if o.get("turn_id") == turn_id
    ]
    validation_issues = state.get("validation_issues") or []

    # Hard loop guard prevents runaway multi-agent ping-pong.
    if step_index >= ctx.max_hops:
        await _emit_stage(ctx, "supervisor", "Synthesizing final response...")
        return Command(
            update={"active_specialist": "synthesize_response"},
            goto="synthesize_response",
        )

    decision: SupervisorDecision | None = None
    if ctx.supervisor_decider is not None:
        raw = await ctx.supervisor_decider(state, outputs, validation_issues)
        decision = (
            raw
            if isinstance(raw, SupervisorDecision)
            else SupervisorDecision.model_validate(raw)
        )
    else:
        prompt = (
            f"User message: {state.get('user_message') or ''}\n"
            f"Memory preferences: {state.get('memory_context') or []}\n"
            f"Completed specialist steps this turn ({len(outputs)}): "
            f"{[{'specialist': o.get('specialist'), 'summary': o.get('summary')} for o in outputs]}\n"
            f"Deterministic validation_issues to fix: {validation_issues}\n"
            f"Proposal decision (if user just approved/rejected): {state.get('proposal_decision')}\n"
            f"Trip digest:\n{(state.get('trip_digest') or '')[:2000]}"
        )
        decision = await LLMService.run_structured_extraction(
            output_type=SupervisorDecision,
            prompt=prompt,
            instructions=_SUPERVISOR_INSTRUCTIONS,
            session=ctx.session,
            retries=2,
        )

    if decision is None:
        # Safe deterministic fallback: route first hop to itinerary_specialist, then synthesize.
        target: SupervisorTarget = (
            "itinerary_specialist" if not outputs else "synthesize_response"
        )
        instruction = str(state.get("user_message") or "")
        reasoning = (
            "Fallback routing because structured supervisor output was unavailable."
        )
    else:
        target = decision.next_specialist
        instruction = decision.task_instruction
        reasoning = decision.reasoning_short

    await _emit_stage(
        ctx,
        target,
        reasoning or f"Delegating to {target.replace('_', ' ')}",
    )
    plan_steps = list(state.get("plan_steps") or [])
    plan_steps.append(
        {
            "step": step_index,
            "specialist": target,
            "instruction": instruction,
            "reasoning": reasoning,
        }
    )

    return Command(
        update={
            "active_specialist": target,
            "task_instruction": instruction,
            "current_step_index": step_index + 1,
            "plan_steps": plan_steps,
        },
        goto=target,
    )
