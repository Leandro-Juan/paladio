import logging
from datetime import datetime, timezone
from typing import Any, Literal

from app.schemas.itinerary import TravelConstraints
from app.swarm.state import SwarmContext, SwarmState, resolve_swarm_context
from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

logger = logging.getLogger(__name__)


async def _find_overlapping_trip(
    start_date_str: str,
    end_date_str: str,
    user_id: str | None = None,
    existing_trips: list[dict] | None = None,
) -> dict | None:
    """Detects whether requested trip dates clash with existing trips in DB or context."""
    # 1. Check existing trips passed via runtime context (e.g., testing or pre-loaded trips)
    if existing_trips:
        for t in existing_trips:
            if t.get("status") in ("deal_proposal", "superseded", "discarded"):
                continue
            t_start = str(t.get("start_date") or "")[:10]
            t_end = str(t.get("end_date") or "")[:10]
            if (
                t_start
                and t_end
                and t_start <= end_date_str
                and t_end >= start_date_str
            ):
                return t

    # 2. Check database
    try:
        from app.db.models import TripModel
        from app.db.session import async_session
        from sqlalchemy import func
        from sqlalchemy.future import select

        async with async_session() as session:
            stmt = select(TripModel).where(
                func.substr(TripModel.start_date, 1, 10) <= end_date_str,
                func.substr(TripModel.end_date, 1, 10) >= start_date_str,
                TripModel.status.not_in(["deal_proposal", "superseded", "discarded"]),
            )
            if user_id and user_id != "default_user":
                stmt = stmt.where(TripModel.user_id == user_id)
            result = await session.execute(stmt.limit(1))
            t = result.scalars().first()
            if t:
                return {
                    "id": str(t.id),
                    "destination": t.destination,
                    "start_date": t.start_date,
                    "end_date": t.end_date,
                }
    except Exception as e:
        logger.warning(f"[GUARDRAILS] Could not query trip schedule from DB: {e}")

    return None


async def evaluate_guardrails_node(
    state: SwarmState, runtime: Runtime[SwarmContext] | None = None
) -> Command[Literal["prompt_analyzer", "confirm_overlap", "__end__"]]:
    """
    Evaluates deterministic guardrails and performs the schedule overlap DB lookup once:
    1. Hard Guardrails (past date, return before departure, same city, duration > 30):
       Routes to END with guardrail_status = 'ABORT'.
    2. Soft Overlap Guardrail:
       Stores overlapping_trip in state and routes to pure HITL confirm_overlap node.
    3. Clean:
       Routes to prompt_analyzer with guardrail_status = 'PROCEED'.
    """
    logger.info("--- [PHASE: GUARDRAILS] Evaluating deterministic guardrails ---")

    constraints_dict = state.get("validated_itinerary")
    if not constraints_dict:
        logger.error("[GUARDRAILS] Missing validated itinerary.")
        return Command(
            update={
                "guardrail_status": "ABORT",
                "guardrail_errors": ["Missing validated itinerary."],
                "overlapping_trip": None,
            },
            goto=END,
        )

    constraints = TravelConstraints(**constraints_dict)
    hard_errors: list[str] = []
    today = datetime.now(timezone.utc).date()

    # 1. Hard Guardrail: Departure in past
    if constraints.start_date and constraints.start_date < today:
        hard_errors.append(
            f"Departure date ({constraints.start_date}) cannot be in the past."
        )

    # 2. Hard Guardrail: Return before departure
    if (
        constraints.start_date
        and constraints.end_date
        and constraints.end_date < constraints.start_date
    ):
        hard_errors.append(
            f"Return date ({constraints.end_date}) cannot be before departure date ({constraints.start_date})."
        )

    # 3. Hard Guardrail: Origin == Destination
    if (
        constraints.origin_city
        and constraints.destination_city
        and constraints.origin_city.strip().lower()
        == constraints.destination_city.strip().lower()
        and constraints.origin_city.lower() != "unknown"
    ):
        hard_errors.append(
            f"Origin city ({constraints.origin_city}) cannot be the same as destination city."
        )

    # 4. Hard Guardrail: Duration > 30 days
    if constraints.start_date and constraints.end_date:
        duration = (constraints.end_date - constraints.start_date).days
        if duration > 30:
            hard_errors.append(
                f"Trip duration ({duration} days) exceeds maximum limit of 30 days."
            )

    if hard_errors:
        logger.error(f"[GUARDRAILS] Hard guardrail violation: {hard_errors}")
        return Command(
            update={
                "guardrail_status": "ABORT",
                "guardrail_errors": hard_errors,
                "overlapping_trip": None,
            },
            goto=END,
        )

    ctx = resolve_swarm_context(runtime)
    start_str = constraints.start_date.isoformat() if constraints.start_date else ""
    end_str = constraints.end_date.isoformat() if constraints.end_date else ""

    if start_str and end_str:
        overlapping = await _find_overlapping_trip(
            start_str,
            end_str,
            user_id=ctx.user_id,
            existing_trips=ctx.existing_trips,
        )
        if overlapping:
            logger.warning(
                f"[GUARDRAILS] Schedule overlap detected with trip {overlapping['destination']} ({overlapping['start_date']} to {overlapping['end_date']})"
            )
            return Command(
                update={
                    "guardrail_status": "NEEDS_CONFIRMATION",
                    "overlapping_trip": overlapping,
                    "guardrail_errors": [],
                },
                goto="confirm_overlap",
            )

    logger.info("[GUARDRAILS] All guardrails passed successfully.")
    return Command(
        update={
            "guardrail_status": "PROCEED",
            "guardrail_errors": [],
            "overlapping_trip": None,
        },
        goto="prompt_analyzer",
    )


async def confirm_overlap_node(
    state: SwarmState,
) -> Command[Literal["prompt_analyzer", "__end__"]]:
    """
    Pure HITL node for schedule overlap confirmation.
    Contains zero DB queries or side effects before interrupt() so replay on resume is deterministic.
    """
    overlapping = state.get("overlapping_trip")
    if not overlapping:
        return Command(
            update={"guardrail_status": "PROCEED", "guardrail_errors": []},
            goto="prompt_analyzer",
        )

    warning_payload = {
        "type": "TRIP_OVERLAP_WARNING",
        "message": (
            f"Trip schedule overlap detected with existing trip to {overlapping['destination']} "
            f"({overlapping['start_date']} to {overlapping['end_date']})."
        ),
        "warning_title": "[WARNING] TRIP SCHEDULE OVERLAP",
        "overlapping_trip": overlapping,
        "variant": "warning",
    }

    user_decision: Any = interrupt(warning_payload)

    approved = False
    if isinstance(user_decision, dict):
        approved = bool(
            user_decision.get("approved") or user_decision.get("proceed")
        ) and not bool(user_decision.get("abort"))
    elif user_decision is True:
        approved = True

    if approved:
        logger.info(
            "[GUARDRAILS] User selected PROCEED ANYWAY after schedule overlap warning."
        )
        return Command(
            update={"guardrail_status": "PROCEED", "guardrail_errors": []},
            goto="prompt_analyzer",
        )

    logger.info("[GUARDRAILS] User selected ABORT after schedule overlap warning.")
    return Command(
        update={
            "guardrail_status": "ABORT",
            "guardrail_errors": ["User aborted due to trip schedule overlap."],
        },
        goto=END,
    )
