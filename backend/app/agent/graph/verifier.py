"""Deterministic ItineraryValidator self-correction node after specialist mutations."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Literal

from langgraph.runtime import Runtime
from langgraph.types import Command

from app.agent.graph.state import (
    ConciergeContext,
    ConciergeState,
    resolve_concierge_context,
)
from app.application.trip_editing.trip_service import TripService
from app.application.trip_editing.validation import ItineraryValidator

logger = logging.getLogger(__name__)


async def verify_mutations_node(
    state: ConciergeState,
    runtime: Runtime[ConciergeContext] | None = None,
) -> Command[Literal["proposal_approval", "supervisor"]]:
    """Routes pending Tier C proposals to HITL interrupt, or validates mutated itineraries."""
    ctx = resolve_concierge_context(runtime)

    if state.get("pending_proposal"):
        return Command(goto="proposal_approval")

    if not state.get("mutated"):
        return Command(update={"validation_issues": []}, goto="supervisor")

    issues_raw: list[Any] = []
    if ctx.extra.get("validator_fn") is not None:
        issues_raw = await ctx.extra["validator_fn"](state)
    elif ctx.session is not None and ctx.user is not None and state.get("trip_id"):
        try:
            trip = await TripService.get_trip(state["trip_id"], ctx.user, ctx.session)
            doc = TripService.get_document(trip)
            issues_raw = await asyncio.to_thread(
                ItineraryValidator.validate_itinerary,
                doc,
                destination_city=trip.destination,
            )
        except Exception as exc:
            logger.debug("Deterministic post-mutation validation skipped: %s", exc)

    normalized_issues: list[dict[str, Any]] = []
    for item in issues_raw:
        if hasattr(item, "model_dump"):
            normalized_issues.append(item.model_dump(mode="json"))
        elif isinstance(item, dict):
            normalized_issues.append(item)
        else:
            normalized_issues.append({"message": str(item)})

    critical = [
        i
        for i in normalized_issues
        if str(i.get("severity") or "warning").lower() in ("error", "critical", "high")
    ]
    retries = int(state.get("validation_retries") or 0)
    if critical and retries < ctx.max_validation_retries:
        logger.info(
            "[CONCIERGE] Validator caught %d critical issue(s); looping back (retry %d).",
            len(critical),
            retries + 1,
        )
        return Command(
            update={
                "validation_issues": critical,
                "validation_retries": retries + 1,
            },
            goto="supervisor",
        )

    return Command(update={"validation_issues": []}, goto="supervisor")
