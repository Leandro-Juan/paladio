"""Deterministic Itinerary Repairer for Paladio Swarm (Phase 6).

Applies targeted repair operations to daily_pois_data based on critic issues:
1. MEAL_GAP: Injects/promotes lunch candidate in missing slot
2. DAY_OVERLOADED: Relocates lowest-priority sight to adjacent day with slack or shortens duration
3. DAY_UNDERLOADED: Borrows sight from overloaded/adjacent day if slack permits

Terminates if iteration limit >= 3 or no viable repairs exist.
"""

import copy
import logging
from typing import Any, Literal

from app.services.settings_service import SettingsService
from app.swarm.critic import CriticIssueType
from app.swarm.state import SwarmContext, SwarmState, resolve_swarm_context
from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

logger = logging.getLogger(__name__)


def apply_repairs(
    daily_pois_data: list[list[dict[str, Any]]],
    critic_issues: list[dict[str, Any]],
    candidate_restaurants: list[dict[str, Any]] | None = None,
    lunch_window: tuple[int, int] | None = None,
) -> tuple[list[list[dict[str, Any]]], bool]:
    """Applies targeted repairs to daily_pois_data. Returns (repaired_data, modified)."""
    if not daily_pois_data or not critic_issues:
        return daily_pois_data, False

    w_start, w_end = lunch_window if lunch_window else (690, 900)

    repaired = copy.deepcopy(daily_pois_data)
    modified = False

    for issue in critic_issues:
        itype = issue.get("issue_type")
        d_idx = issue.get("day_index")
        if d_idx is None or d_idx >= len(repaired):
            continue

        day_pois = repaired[d_idx]

        # 1. Repair MEAL_GAP: ensure a lunch restaurant exists in the day with lunch window
        if itype == CriticIssueType.MEAL_GAP:
            has_lunch = any(
                "lunch" in (p.get("name", "").lower())
                or (
                    p.get("category") in ("RESTAURANT", "CAFE")
                    and w_start <= p.get("open_time_mins_by_day", [0])[0] <= w_end
                )
                for p in day_pois
            )
            if not has_lunch and candidate_restaurants:
                existing_names = {
                    p.get("name", "").lower() for day in repaired for p in day
                }
                available = [
                    c
                    for c in candidate_restaurants
                    if c.get("name", "").lower() not in existing_names
                ]
                candidate = available[0] if available else candidate_restaurants[0]
                lunch_spot = copy.deepcopy(candidate)
                lunch_spot["is_lunch_spot"] = True
                if not lunch_spot.get("open_time_mins_by_day"):
                    lunch_spot["open_time_mins_by_day"] = [w_start] * 7
                if not lunch_spot.get("close_time_mins_by_day"):
                    lunch_spot["close_time_mins_by_day"] = [w_end] * 7
                day_pois.append(lunch_spot)
                modified = True
                logger.info(
                    f"--- [REPAIR] Injected dynamic restaurant '{lunch_spot.get('name')}' into Day {d_idx + 1} ---"
                )
            elif not has_lunch:
                logger.warning(
                    f"--- [REPAIR] MEAL_GAP on Day {d_idx + 1} could not be repaired: no dynamic restaurant candidates available. ---"
                )

        # 2. Repair DAY_OVERLOADED: relocate lowest priority sight to an adjacent day
        elif itype == CriticIssueType.DAY_OVERLOADED:
            sights = [
                (idx, p)
                for idx, p in enumerate(day_pois)
                if p.get("category") not in ("HOTEL", "AIRPORT", "RESTAURANT", "CAFE")
                and not p.get("is_mandatory")
            ]
            if len(sights) > 4:
                # Sort by tier ascending (higher tier number = lower priority)
                sights.sort(key=lambda item: item[1].get("tier", 3), reverse=True)
                remove_idx, sight_to_move = sights[0]
                target_day = (
                    d_idx - 1
                    if d_idx > 0
                    else (d_idx + 1 if d_idx + 1 < len(repaired) else None)
                )
                if target_day is not None and len(repaired[target_day]) < 8:
                    day_pois.pop(remove_idx)
                    repaired[target_day].append(sight_to_move)
                    modified = True
                    logger.info(
                        f"--- [REPAIR] Relocated '{sight_to_move.get('name')}' from Day {d_idx + 1} to Day {target_day + 1} ---"
                    )

        # 3. Repair DAY_UNDERLOADED: borrow from adjacent overloaded day if available
        elif itype == CriticIssueType.DAY_UNDERLOADED:
            adj_day = (
                d_idx + 1
                if d_idx + 1 < len(repaired)
                else (d_idx - 1 if d_idx > 0 else None)
            )
            if adj_day is not None:
                adj_sights = [
                    (idx, p)
                    for idx, p in enumerate(repaired[adj_day])
                    if p.get("category")
                    not in ("HOTEL", "AIRPORT", "RESTAURANT", "CAFE")
                    and not p.get("is_mandatory")
                ]
                if len(adj_sights) >= 4:
                    rem_idx, sight_to_borrow = adj_sights[-1]
                    repaired[adj_day].pop(rem_idx)
                    day_pois.append(sight_to_borrow)
                    modified = True
                    logger.info(
                        f"--- [REPAIR] Borrowed '{sight_to_borrow.get('name')}' from Day {adj_day + 1} for Day {d_idx + 1} ---"
                    )

    return repaired, modified


async def planner_repair_node(
    state: SwarmState, runtime: Runtime[SwarmContext] | None = None
) -> Command[
    Literal["planner_optimize", "confirm_repair", "semantic_critic_gate", "__end__"]
]:
    """LangGraph node: Applies targeted repairs to daily POIs data and routes conditionally."""
    daily_pois = state.get("daily_pois_data") or []
    issues = state.get("critic_issues") or []
    iteration = state.get("refinement_iteration") or 0

    lunch_window = None
    constraints_dict = state.get("validated_itinerary") or {}
    meals = constraints_dict.get("meals") or []
    for m in meals:
        m_type = (
            getattr(m, "meal_type", None)
            or (m.get("meal_type") if isinstance(m, dict) else "")
        ).upper()
        if "LUNCH" in m_type:
            st = getattr(m, "start_time", None) or (
                m.get("start_time") if isinstance(m, dict) else None
            )
            et = getattr(m, "end_time", None) or (
                m.get("end_time") if isinstance(m, dict) else None
            )
            if st and et:
                from app.swarm.critic import _hhmm

                s_mins = (
                    _hhmm(str(st))
                    if isinstance(st, str)
                    else (st.hour * 60 + st.minute)
                )
                e_mins = (
                    _hhmm(str(et))
                    if isinstance(et, str)
                    else (et.hour * 60 + et.minute)
                )
                lunch_window = (s_mins, e_mins)
                break

    ctx = resolve_swarm_context(runtime)
    candidate_restaurants = None
    has_meal_gap = any(i.get("issue_type") == CriticIssueType.MEAL_GAP for i in issues)
    if has_meal_gap:
        city = constraints_dict.get("destination_city") or constraints_dict.get("city")
        provider = ctx.travel_data_provider
        if provider and city:
            try:
                candidate_restaurants = await provider.get_restaurants(city=city)
            except Exception as e:
                logger.warning(f"Could not load dynamic restaurants for repair: {e}")

    repaired_pois, modified = apply_repairs(
        daily_pois,
        issues,
        candidate_restaurants=candidate_restaurants,
        lunch_window=lunch_window,
    )
    next_iteration = iteration + 1
    swarm_cfg = await SettingsService.get_domain_settings_safe("swarm")
    requires_approval = bool(swarm_cfg.get("require_human_approval_on_repair", False))

    logger.info(
        f"--- [PHASE: REPAIR] Applied repairs (modified={modified}, iteration={next_iteration}) ---"
    )

    if not modified:
        return Command(
            update={
                "final_itinerary": state.get("best_itinerary")
                or state.get("final_itinerary"),
                "pending_repaired_pois": None,
                "repair_summary": None,
                "refinement_iteration": next_iteration,
                "critic_issues": [],
                "requires_human_approval": requires_approval,
            },
            goto="semantic_critic_gate" if state.get("ai_deep_plan_active") else END,
        )

    if requires_approval and not ctx.auto_verify:
        return Command(
            update={
                "pending_repaired_pois": repaired_pois,
                "repair_summary": {
                    "iteration": next_iteration,
                    "issues": issues,
                    "issue_count": len(issues),
                    "current_objective_j": state.get("current_objective_j"),
                },
                "refinement_iteration": next_iteration,
                "critic_issues": [],
                "requires_human_approval": True,
            },
            goto="confirm_repair",
        )

    return Command(
        update={
            "daily_pois_data": repaired_pois,
            "pending_repaired_pois": None,
            "repair_summary": None,
            "refinement_iteration": next_iteration,
            "critic_issues": [],
            "requires_human_approval": requires_approval,
        },
        goto="planner_optimize",
    )


async def confirm_repair_node(
    state: SwarmState,
) -> Command[Literal["planner_optimize", "__end__"]]:
    """Pure HITL node that pauses before applying deterministic itinerary repairs."""
    pending = state.get("pending_repaired_pois")
    summary = state.get("repair_summary") or {}
    if not pending:
        return Command(
            update={
                "final_itinerary": state.get("best_itinerary")
                or state.get("final_itinerary"),
                "pending_repaired_pois": None,
                "repair_summary": None,
            },
            goto=END,
        )

    issues = summary.get("issues") or []
    iteration = summary.get("iteration") or state.get("refinement_iteration") or 1
    payload = {
        "type": "REPAIR_APPROVAL_REQUIRED",
        "message": (
            f"Critic detected {len(issues)} schedule issue(s). "
            f"Apply deterministic repair pass #{iteration}?"
        ),
        "iteration": iteration,
        "issues": issues,
        "current_objective_j": summary.get("current_objective_j"),
        "variant": "warning",
    }

    decision: Any = interrupt(payload)

    approved = False
    if isinstance(decision, dict):
        approved = bool(
            decision.get("approved") or decision.get("proceed")
        ) and not bool(decision.get("abort") or decision.get("skip_repair"))
    elif decision is True:
        approved = True

    if approved:
        logger.info("[REPAIR] User approved repair pass #%s.", iteration)
        return Command(
            update={
                "daily_pois_data": pending,
                "pending_repaired_pois": None,
                "repair_summary": None,
            },
            goto="planner_optimize",
        )

    logger.info(
        "[REPAIR] User declined repair pass #%s; keeping best itinerary.", iteration
    )
    return Command(
        update={
            "final_itinerary": state.get("best_itinerary")
            or state.get("final_itinerary"),
            "pending_repaired_pois": None,
            "repair_summary": None,
        },
        goto=END,
    )
