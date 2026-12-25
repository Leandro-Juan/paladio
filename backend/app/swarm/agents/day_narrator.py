"""Parallel Day Narrator (Send() map-reduce) for AI Deep Plan."""

from __future__ import annotations

import copy
import logging
from typing import Any

from langgraph.types import Send
from pydantic import BaseModel, Field

from app.services.llm_service import LLMService
from app.swarm.state import SwarmState, emit_swarm_progress

logger = logging.getLogger(__name__)


class DayNarrative(BaseModel):
    """Localized editorial prose attached to a finalized, solver-verified day."""

    day_index: int
    theme_title: str
    editorial_summary: str
    transition_tips: list[str] = Field(default_factory=list)
    local_etiquette_note: str | None = None


_NARRATOR_INSTRUCTIONS = (
    "You are an editorial travel writer crafting concise, practical narrative notes for ONE finalized itinerary day. "
    "Write in the requested language. Do NOT change, add, or remove stops, times, or prices — strictly narrate "
    "the stops given. Keep theme_title under 60 chars and editorial_summary under 3 sentences."
)


def narrator_gate_node(state: SwarmState) -> dict[str, Any]:
    """Pass-through anchor node for parallel day narration Send() fan-out."""
    return {}


def dispatch_narrator(state: SwarmState) -> list[Send] | str:
    """Fan out one narrate_day task per day in final_itinerary."""
    if not state.get("ai_deep_plan_active"):
        return "merge_narratives"
    final_itin = state.get("final_itinerary") or {}
    days = final_itin.get("days") or []
    if not days:
        return "merge_narratives"

    user_lang = str(state.get("user_language") or "en")
    vibe_notes = str(state.get("vibe_notes") or "")
    sends: list[Send] = []
    for idx, day in enumerate(days):
        if not isinstance(day, dict):
            continue
        stops = [
            {
                "name": str((item.get("poi") or item).get("name") or ""),
                "category": str((item.get("poi") or item).get("category") or ""),
                "arrival_time": str(item.get("arrival_time") or ""),
            }
            for item in (day.get("optimal_path") or day.get("stops") or [])
            if isinstance(item, dict)
        ]
        sends.append(
            Send(
                "narrate_day",
                {
                    "day_index": idx,
                    "date": str(day.get("date") or ""),
                    "stops": stops,
                    "user_language": user_lang,
                    "vibe_notes": vibe_notes,
                },
            )
        )
    if not sends:
        return "merge_narratives"

    emit_swarm_progress(
        "GENERATING_NARRATIVES",
        f"Writing editorial summaries and transition tips for {len(sends)} day(s)...",
    )
    return sends


async def narrate_day_node(payload: dict[str, Any]) -> dict[str, Any]:
    """Map worker: generates a localized DayNarrative for one finalized day."""
    day_index = int(payload.get("day_index", 0))
    stops = payload.get("stops") or []
    user_lang = str(payload.get("user_language") or "en")
    vibe_notes = str(payload.get("vibe_notes") or "")

    prompt = (
        f"Language: {user_lang}\n"
        f"Day: {day_index + 1} ({payload.get('date') or ''})\n"
        f"Vibe: {vibe_notes}\n"
        f"Verified stops in order:\n{stops}"
    )
    narrative = await LLMService.run_structured_extraction(
        output_type=DayNarrative,
        prompt=prompt,
        instructions=_NARRATOR_INSTRUCTIONS,
        retries=2,
    )
    if narrative is None:
        return {"day_narratives": []}
    dumped = narrative.model_dump(mode="json")
    dumped["day_index"] = day_index
    return {"day_narratives": [dumped]}


def merge_narratives_node(state: SwarmState) -> dict[str, Any]:
    """Reduce node: attaches generated day narratives to final_itinerary days."""
    final_itin = state.get("final_itinerary")
    narratives = state.get("day_narratives") or []
    if not isinstance(final_itin, dict) or not narratives:
        return {}

    updated = copy.deepcopy(final_itin)
    days = updated.get("days")
    if not isinstance(days, list):
        return {}

    by_day = {
        int(n["day_index"]): n
        for n in narratives
        if isinstance(n, dict) and n.get("day_index") is not None
    }
    for idx, day in enumerate(days):
        if isinstance(day, dict) and idx in by_day:
            day["narrative"] = by_day[idx]

    return {"final_itinerary": updated}
