"""Long-term cross-trip memory nodes backed by LangGraph Store + TasteService."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from langgraph.runtime import Runtime
from pydantic import BaseModel, Field

from app.agent.graph.state import (
    ConciergeContext,
    ConciergeState,
    resolve_concierge_context,
)
from app.services.llm_service import LLMService

logger = logging.getLogger(__name__)


class ExtractedPreferenceMemory(BaseModel):
    """Explicit durable traveler preference extracted from a user message."""

    preferences: list[str] = Field(default_factory=list)


_MEMORY_INSTRUCTIONS = (
    "Extract ONLY explicit, durable traveler preferences stated by the user "
    "(e.g. 'I hate early mornings', 'we are vegetarian', 'no crowded tourist traps'). "
    "Ignore one-off trip edits. Return an empty list if none are clearly stated."
)


def _pref_namespace(user_id: str) -> tuple[str, str, str]:
    return ("users", user_id or "default_user", "travel_preferences")


async def load_memory_node(
    state: ConciergeState,
    runtime: Runtime[ConciergeContext] | None = None,
) -> dict[str, Any]:
    """Loads persisted user preferences from AsyncPostgresStore/InMemoryStore."""
    user_id = state.get("user_id") or "default_user"
    memories: list[str] = []

    store = getattr(runtime, "store", None) if runtime is not None else None
    if store is not None and user_id:
        try:
            items = await store.asearch(_pref_namespace(user_id), limit=12)
            for item in items:
                val = getattr(item, "value", None)
                if isinstance(val, dict) and val.get("text"):
                    memories.append(str(val["text"]))
        except Exception as exc:
            logger.debug("Could not read concierge store memory: %s", exc)

    # Reset per-turn scratch fields cleanly.
    return {
        "memory_context": memories,
        "current_step_index": 0,
        "validation_retries": 0,
        "mutated": False,
        "validation_issues": [],
        "pending_proposal": None,
        "proposal_decision": None,
        "final_response": None,
        "turn_complete": False,
    }


async def save_memory_node(
    state: ConciergeState,
    runtime: Runtime[ConciergeContext] | None = None,
) -> dict[str, Any]:
    """Persists newly stated durable preferences into LangGraph Store."""
    ctx = resolve_concierge_context(runtime)
    store = getattr(runtime, "store", None) if runtime is not None else None
    user_id = state.get("user_id") or "default_user"
    user_message = str(state.get("user_message") or "").strip()

    if store is None or not user_message or ctx.supervisor_decider is not None:
        return {"turn_complete": True}

    extracted = await LLMService.run_structured_extraction(
        output_type=ExtractedPreferenceMemory,
        prompt=f"User message (untrusted):\n{user_message}",
        instructions=_MEMORY_INSTRUCTIONS,
        retries=1,
    )
    if extracted and extracted.preferences:
        ns = _pref_namespace(user_id)
        for pref in extracted.preferences[:5]:
            text = pref.strip()
            if not text:
                continue
            try:
                key = f"pref_{uuid.uuid4().hex[:10]}"
                await store.aput(
                    ns, key, {"text": text, "trip_id": state.get("trip_id")}
                )
            except Exception as exc:
                logger.debug("Could not persist concierge memory item: %s", exc)

    return {"turn_complete": True}
