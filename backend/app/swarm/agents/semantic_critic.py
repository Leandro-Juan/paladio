"""Parallel day-by-day Semantic Critic (Send() map-reduce) for AI Deep Plan."""

from __future__ import annotations

import copy
import logging
from typing import Any, Literal

from langgraph.runtime import Runtime
from langgraph.types import Command, Send
from pydantic import BaseModel, Field

from app.services.llm_service import LLMService
from app.swarm.state import (
    SwarmContext,
    SwarmState,
    emit_swarm_progress,
    resolve_swarm_context,
)

logger = logging.getLogger(__name__)


class SemanticDayIssue(BaseModel):
    """Single semantic realism issue detected on one itinerary day."""

    day_index: int
    issue_kind: Literal[
        "CATEGORY_FATIGUE",
        "TIME_OF_DAY_MISMATCH",
        "VIBE_MISMATCH",
        "THEMATIC_DISCONNECT",
        "PACING_NUANCE",
    ]
    stop_poi_id: str | None = None
    stop_name: str
    severity: Literal["low", "medium", "high"] = "medium"
    reason: str
    suggested_replacement_poi_id: str | None = None


class DaySemanticAuditResult(BaseModel):
    """Structured output returned by each parallel per-day semantic critic agent."""

    day_index: int
    issues: list[SemanticDayIssue] = Field(default_factory=list)
    day_coherence_score: float = Field(default=8.0, ge=0.0, le=10.0)


_SEMANTIC_CRITIC_INSTRUCTIONS = (
    "You are a senior travel editor auditing ONE itinerary day for semantic realism that math cannot catch: "
    "category fatigue (e.g. two heavy art museums back-to-back), time-of-day mismatch (e.g. sunset viewpoint at 10:00), "
    "vibe mismatch against the user's trip mood, thematic disconnect, or pacing nuance. "
    "CRITICAL GROUNDING RULE: For suggested_replacement_poi_id, you MUST ONLY pick an exact 'id' from the provided "
    "candidate_pool list, or return null. Never invent POI IDs, names, or coordinates."
)


def _extract_day_stops_summary(day: dict[str, Any]) -> list[dict[str, Any]]:
    path = day.get("optimal_path") or day.get("stops") or []
    summary: list[dict[str, Any]] = []
    for item in path:
        if not isinstance(item, dict):
            continue
        poi = item.get("poi") if isinstance(item.get("poi"), dict) else item
        pid = poi.get("id") or poi.get("poi_id") or poi.get("name")
        summary.append(
            {
                "id": str(pid) if pid is not None else "",
                "name": str(poi.get("name") or ""),
                "category": str(poi.get("category") or ""),
                "arrival_time": str(item.get("arrival_time") or ""),
                "departure_time": str(item.get("departure_time") or ""),
                "is_mandatory": bool(poi.get("is_mandatory", False)),
            }
        )
    return summary


def _extract_candidate_pool_for_day(
    daily_pois_data: list[Any],
    day_index: int,
    scheduled_ids: set[str],
) -> list[dict[str, Any]]:
    """Collect real DB candidate POIs not currently scheduled in this day."""
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set(scheduled_ids)
    # Prefer unused candidates from the same day, then adjacent days.
    search_order = [day_index] + [
        idx for idx in range(len(daily_pois_data)) if idx != day_index
    ]
    for idx in search_order:
        if idx < 0 or idx >= len(daily_pois_data):
            continue
        day_list = daily_pois_data[idx]
        if not isinstance(day_list, list):
            continue
        for poi in day_list:
            if not isinstance(poi, dict):
                continue
            cat = str(poi.get("category") or "").upper()
            if cat in ("HOTEL", "AIRPORT"):
                continue
            pid = str(poi.get("id") or poi.get("poi_id") or poi.get("name") or "")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            candidates.append(
                {
                    "id": pid,
                    "name": str(poi.get("name") or ""),
                    "category": cat,
                    "duration_mins": poi.get("duration_mins", 60),
                    "tags": poi.get("tags") or [],
                }
            )
            if len(candidates) >= 20:
                return candidates
    return candidates


def semantic_critic_gate_node(state: SwarmState) -> dict[str, Any]:
    """Pass-through fan-out anchor node evaluated by dispatch_semantic_critic."""
    return {}


def dispatch_semantic_critic(
    state: SwarmState,
) -> list[Send] | Literal["narrator_gate", "__end__"]:
    """LangGraph Send() fan-out edge: launches one semantic critic agent per day."""
    if not state.get("ai_deep_plan_active"):
        return "__end__"

    final_itin = state.get("final_itinerary") or {}
    days = final_itin.get("days") or []
    if not days:
        return "narrator_gate"

    iteration = int(state.get("semantic_refinement_iteration") or 0)
    daily_pois_data = state.get("daily_pois_data") or []
    prompt_text = str(state.get("prompt") or "")
    vibe_notes = str(state.get("vibe_notes") or "")

    sends: list[Send] = []
    for idx, day in enumerate(days):
        if not isinstance(day, dict):
            continue
        stops = _extract_day_stops_summary(day)
        scheduled_ids = {s["id"] for s in stops if s["id"]}
        candidate_pool = _extract_candidate_pool_for_day(
            daily_pois_data, idx, scheduled_ids
        )
        sends.append(
            Send(
                "semantic_critic_day",
                {
                    "day_index": idx,
                    "day_stops": stops,
                    "candidate_pool": candidate_pool,
                    "prompt": prompt_text,
                    "vibe_notes": vibe_notes,
                    "iteration": iteration,
                },
            )
        )
    if not sends:
        return "narrator_gate"

    emit_swarm_progress(
        "SEMANTIC_CRITIQUE",
        f"Auditing {len(sends)} day(s) in parallel for thematic flow and fatigue...",
    )
    return sends


async def semantic_critic_day_node(
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Map worker: audits one day and grounds any replacement strictly to candidate_pool IDs."""
    day_index = int(payload.get("day_index", 0))
    iteration = int(payload.get("iteration", 0))
    day_stops = payload.get("day_stops") or []
    candidate_pool = payload.get("candidate_pool") or []
    prompt_text = str(payload.get("prompt") or "")
    vibe_notes = str(payload.get("vibe_notes") or "")

    valid_candidate_ids = {str(c.get("id")) for c in candidate_pool if c.get("id")}

    llm_prompt = (
        f"Trip goal (untrusted): {prompt_text}\n"
        f"Vibe notes: {vibe_notes}\n"
        f"Day {day_index + 1} schedule:\n{day_stops}\n"
        f"Allowed replacement candidate_pool (use ONLY these IDs):\n{candidate_pool}"
    )

    result = await LLMService.run_structured_extraction(
        output_type=DaySemanticAuditResult,
        prompt=llm_prompt,
        instructions=_SEMANTIC_CRITIC_INSTRUCTIONS,
        retries=2,
    )
    if result is None:
        return {
            "semantic_critic_findings": [
                {
                    "day_index": day_index,
                    "iteration": iteration,
                    "issues": [],
                    "day_coherence_score": 8.0,
                    "fallback": True,
                }
            ]
        }

    grounded_issues: list[dict[str, Any]] = []
    dropped_hallucinations = 0
    for issue in result.issues:
        rep_id = issue.suggested_replacement_poi_id
        if rep_id is not None and rep_id not in valid_candidate_ids:
            logger.warning(
                "[SEMANTIC_CRITIC] Rejected ungrounded replacement POI ID '%s' on Day %d.",
                rep_id,
                day_index + 1,
            )
            dropped_hallucinations += 1
            rep_id = None
        dumped = issue.model_dump(mode="json")
        dumped["day_index"] = day_index
        dumped["suggested_replacement_poi_id"] = rep_id
        grounded_issues.append(dumped)

    return {
        "semantic_critic_findings": [
            {
                "day_index": day_index,
                "iteration": iteration,
                "issues": grounded_issues,
                "day_coherence_score": result.day_coherence_score,
                "dropped_hallucinations": dropped_hallucinations,
            }
        ]
    }


def _collect_current_iteration_findings(
    state: SwarmState,
) -> list[dict[str, Any]]:
    iteration = int(state.get("semantic_refinement_iteration") or 0)
    findings = state.get("semantic_critic_findings") or []
    return [
        f for f in findings if isinstance(f, dict) and f.get("iteration") == iteration
    ]


async def merge_semantic_critique_node(
    state: SwarmState,
    runtime: Runtime[SwarmContext] | None = None,
) -> Command[Literal["apply_semantic_repairs", "narrator_gate"]]:
    """Reduce node: inspects current iteration findings and decides whether to re-solve."""
    ctx = resolve_swarm_context(runtime)
    iteration = int(state.get("semantic_refinement_iteration") or 0)
    current = _collect_current_iteration_findings(state)

    actionable_swaps = 0
    for entry in current:
        for issue in entry.get("issues") or []:
            if issue.get("severity") in ("medium", "high") and issue.get(
                "suggested_replacement_poi_id"
            ):
                actionable_swaps += 1

    if actionable_swaps > 0 and iteration < ctx.max_semantic_refinements:
        emit_swarm_progress(
            "SEMANTIC_CRITIQUE",
            f"Applying {actionable_swaps} grounded semantic swap(s) and re-optimizing routes...",
        )
        return Command(goto="apply_semantic_repairs")

    return Command(goto="narrator_gate")


async def apply_semantic_repairs_node(
    state: SwarmState,
) -> Command[Literal["planner_optimize", "narrator_gate"]]:
    """Applies grounded POI swaps into daily_pois_data and routes back to C++20 planner_optimize."""
    current = _collect_current_iteration_findings(state)
    daily_pois_data = copy.deepcopy(state.get("daily_pois_data") or [])
    next_iteration = int(state.get("semantic_refinement_iteration") or 0) + 1

    # Index all real candidate POIs by id/name for grounded replacement lookup.
    catalog_by_id: dict[str, dict[str, Any]] = {}
    for day_list in daily_pois_data:
        if not isinstance(day_list, list):
            continue
        for poi in day_list:
            if not isinstance(poi, dict):
                continue
            pid = str(poi.get("id") or poi.get("poi_id") or poi.get("name") or "")
            if pid and pid not in catalog_by_id:
                catalog_by_id[pid] = poi

    applied: list[dict[str, Any]] = []
    modified = False
    for entry in current:
        d_idx = int(entry.get("day_index", -1))
        if d_idx < 0 or d_idx >= len(daily_pois_data):
            continue
        day_pois = daily_pois_data[d_idx]
        if not isinstance(day_pois, list):
            continue

        for issue in entry.get("issues") or []:
            if issue.get("severity") not in ("medium", "high"):
                continue
            rep_id = issue.get("suggested_replacement_poi_id")
            if not rep_id or rep_id not in catalog_by_id:
                continue
            stop_id = str(issue.get("stop_poi_id") or "")
            stop_name = str(issue.get("stop_name") or "").lower()

            target_pos = None
            for pos, poi in enumerate(day_pois):
                if not isinstance(poi, dict):
                    continue
                if poi.get("is_mandatory"):
                    continue
                cat = str(poi.get("category") or "").upper()
                if cat in ("HOTEL", "AIRPORT"):
                    continue
                pid = str(poi.get("id") or poi.get("poi_id") or "")
                pname = str(poi.get("name") or "").lower()
                if (stop_id and pid == stop_id) or (stop_name and pname == stop_name):
                    target_pos = pos
                    break

            if target_pos is None:
                continue

            replacement = copy.deepcopy(catalog_by_id[rep_id])
            old_name = day_pois[target_pos].get("name")
            day_pois[target_pos] = replacement
            modified = True
            applied.append(
                {
                    "day_index": d_idx,
                    "replaced": old_name,
                    "with_id": rep_id,
                    "with_name": replacement.get("name"),
                    "reason": issue.get("reason"),
                    "iteration": next_iteration,
                }
            )

    if not modified:
        return Command(
            update={"semantic_refinement_iteration": next_iteration},
            goto="narrator_gate",
        )

    existing_applied = list(state.get("semantic_repairs_applied") or [])
    return Command(
        update={
            "daily_pois_data": daily_pois_data,
            "semantic_refinement_iteration": next_iteration,
            "semantic_repairs_applied": existing_applied + applied,
        },
        goto="planner_optimize",
    )
