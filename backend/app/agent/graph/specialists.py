"""4 compiled LangGraph specialist subgraphs scoped to FastMCP tool domains."""

from __future__ import annotations

import logging
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic_ai import Agent
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.settings import ModelSettings
from pydantic_ai.tool_manager import ToolManager

from app.agent.events import AgentServerEvent
from app.agent.graph.state import (
    ConciergeContext,
    ConciergeState,
    resolve_concierge_context,
)
from app.agent.runner import InstrumentedMCPToolset
from app.agent.toolsets import CORE_TOOLS, DOMAIN_TOOLSETS
from app.mcp.context import with_user_context
from app.mcp.server import mcp

logger = logging.getLogger(__name__)

# Strict per-specialist subsets of Paladio's 82 FastMCP tools.
SPECIALIST_TOOL_SCOPES: dict[str, set[str]] = {
    "itinerary_specialist": (
        set(CORE_TOOLS)
        | set(DOMAIN_TOOLSETS.get("engine", []))
        | set(DOMAIN_TOOLSETS.get("itinerary_advanced", []))
    ),
    "transit_weather_specialist": (
        {"get_trip_overview", "get_itinerary", "get_stop", "get_trip_issues"}
        | set(DOMAIN_TOOLSETS.get("transit", []))
        | {
            "get_weather_forecast",
            "suggest_weather_swaps",
            "scan_flight_deals",
            "scan_hotel_deals",
            "get_price_trends",
        }
    ),
    "budget_expenses_specialist": (
        {"get_trip_overview", "get_itinerary"}
        | set(DOMAIN_TOOLSETS.get("expenses", []))
    ),
    "bookings_collections_specialist": (
        {"get_trip_overview", "get_itinerary"}
        | set(DOMAIN_TOOLSETS.get("tickets", []))
        | set(DOMAIN_TOOLSETS.get("collections", []))
        | set(DOMAIN_TOOLSETS.get("collab", []))
    ),
}

MARKDOWN_STYLE_RULES = (
    "\n\nResponse Formatting Rules:\n"
    "- Respond in crisp, scannable standard Markdown (never a single dense paragraph).\n"
    "- Use `### Section Title` headings for multi-part answers (e.g. `### Day 1 Overview`, `### Schedule Audit`).\n"
    "- Use Markdown bullets (`- `) or numbered lists (`1. `); never literal `•` characters.\n"
    "- Wrap every place/venue name in bold (`**Place Name**`) so the UI links it to interactive map chips.\n"
    "- Use bold labels ending in a colon (`**Morning:**`, `**Afternoon:**`, `**Status:**`, `**Issues:**`).\n"
    "- Wrap times, prices, durations, and counts in single-backtick inline code (e.g. `09:30`, `€25`, `90m`).\n"
    "- Never output raw internal IDs, never use emojis, and skip greetings/conversational filler."
)

_SPECIALIST_PROMPTS: dict[str, str] = {
    "itinerary_specialist": (
        "You are Paladio's Itinerary & C++20 Optimizer Specialist. Use your scoped MCP tools "
        "to modify stops, meals, timings, locks, pacing, and run deterministic optimize_day/what_if. "
        "Never invent coordinates, IDs, or transit times." + MARKDOWN_STYLE_RULES
    ),
    "transit_weather_specialist": (
        "You are Paladio's Transit & Weather Specialist. Check real Valhalla/GTFS directions, "
        "passes, live weather forecasts, weather swaps, and flight/hotel deals with your MCP tools."
        + MARKDOWN_STYLE_RULES
    ),
    "budget_expenses_specialist": (
        "You are Paladio's Budget & Expenses Specialist. Use MCP tools for all currency conversion, "
        "budget math, expense logging, and participant settlements. Never do mental arithmetic."
        + MARKDOWN_STYLE_RULES
    ),
    "bookings_collections_specialist": (
        "You are Paladio's Bookings, Tickets & Collections Specialist. Manage tickets, booking anchors, "
        "saved places, collections, and trip collaborators using your scoped MCP tools."
        + MARKDOWN_STYLE_RULES
    ),
}


class _SpecialistSubState(TypedDict, total=False):
    specialist_name: str
    trip_id: str
    trip_digest: str
    task_instruction: str
    memory_context: list[str]
    allowed_tools: list[str]
    summary: str
    tools_called: list[str]
    mutated: bool
    revision: int | None
    pending_proposal: dict[str, Any] | None


def _build_specialist_subgraph(specialist_name: str):
    """Compile a reusable 3-node LangGraph subgraph for one specialist domain."""
    allowed = sorted(SPECIALIST_TOOL_SCOPES[specialist_name])

    def prepare_tools(_sub_state: _SpecialistSubState) -> dict[str, Any]:
        return {"specialist_name": specialist_name, "allowed_tools": allowed}

    async def execute_specialist(
        sub_state: _SpecialistSubState,
        runtime: Runtime[ConciergeContext] | None = None,
    ) -> dict[str, Any]:
        ctx = resolve_concierge_context(runtime)
        instruction = str(sub_state.get("task_instruction") or "")
        trip_id = str(sub_state.get("trip_id") or "")

        if ctx.specialist_executor is not None:
            res = await ctx.specialist_executor(specialist_name, sub_state)
            return {
                "summary": str(res.get("summary") or ""),
                "tools_called": list(res.get("tools_called") or []),
                "mutated": bool(res.get("mutated", False)),
                "revision": res.get("revision"),
                "pending_proposal": res.get("pending_proposal"),
            }

        allowed_set = set(SPECIALIST_TOOL_SCOPES[specialist_name])
        tools_called: list[str] = []
        captured: dict[str, Any] = {
            "mutated": False,
            "revision": None,
            "proposal": None,
        }

        import asyncio

        local_queue: asyncio.Queue[AgentServerEvent] = asyncio.Queue()
        toolset = InstrumentedMCPToolset(
            event_queue=local_queue,
            turn_id=ctx.turn_id,
            tools_called=tools_called,
            allowed_tool_names=allowed_set,
            trip_id=trip_id,
            cancel_event=ctx.cancel_event,
            client=mcp,
        )
        filtered = toolset.filtered(lambda _rctx, t: t.name in allowed_set)
        settings_kwargs: dict[str, Any] = {"max_tokens": 768}
        if not isinstance(ctx.model, GoogleModel):
            settings_kwargs["parallel_tool_calls"] = False

        agent = Agent(
            model=ctx.model,
            system_prompt=_SPECIALIST_PROMPTS[specialist_name],
            toolsets=[filtered],
            retries=2,
            model_settings=ModelSettings(**settings_kwargs),
        )
        mem_lines = sub_state.get("memory_context") or []
        prompt = (
            f"Trip digest:\n{sub_state.get('trip_digest') or ''}\n\n"
            f"Known user preferences: {mem_lines}\n\n"
            f"Task:\n{instruction}"
        )

        summary = ""
        async with with_user_context(
            user=ctx.user, session=ctx.session, auth_mode="trip_agent_ws"
        ):
            with ToolManager.parallel_execution_mode("sequential"):
                result = await agent.run(prompt)
                summary = str(result.output or "")

        while not local_queue.empty():
            ev = local_queue.get_nowait()
            if ev.event == "trip_updated":
                captured["mutated"] = True
                captured["revision"] = ev.revision
            elif ev.event == "proposal":
                captured["proposal"] = {
                    "proposal_id": ev.proposal_id,
                    "tool": ev.tool,
                    "summary": ev.summary,
                    "diff": ev.diff,
                    "expires_in_seconds": ev.expires_in_seconds,
                }
            if ctx.event_queue is not None:
                await ctx.event_queue.put(ev)

        return {
            "summary": summary,
            "tools_called": tools_called,
            "mutated": captured["mutated"],
            "revision": captured["revision"],
            "pending_proposal": captured["proposal"],
        }

    def collect_result(sub_state: _SpecialistSubState) -> dict[str, Any]:
        return {
            "summary": sub_state.get("summary") or "",
            "tools_called": sub_state.get("tools_called") or [],
            "mutated": bool(sub_state.get("mutated", False)),
            "revision": sub_state.get("revision"),
            "pending_proposal": sub_state.get("pending_proposal"),
        }

    sub = StateGraph(_SpecialistSubState, context_schema=ConciergeContext)
    sub.add_node("prepare_tools", prepare_tools)
    sub.add_node("execute_specialist", execute_specialist)
    sub.add_node("collect_result", collect_result)
    sub.add_edge(START, "prepare_tools")
    sub.add_edge("prepare_tools", "execute_specialist")
    sub.add_edge("execute_specialist", "collect_result")
    sub.add_edge("collect_result", END)
    return sub.compile()


def make_specialist_wrapper(specialist_name: str):
    """Return a parent-graph node invoking the compiled specialist subgraph."""
    subgraph = _build_specialist_subgraph(specialist_name)

    async def _run_subgraph(
        state: ConciergeState,
        runtime: Runtime[ConciergeContext] | None = None,
    ) -> dict[str, Any]:
        sub_out = await subgraph.ainvoke(
            {
                "specialist_name": specialist_name,
                "trip_id": state.get("trip_id") or "",
                "trip_digest": state.get("trip_digest") or "",
                "task_instruction": state.get("task_instruction")
                or state.get("user_message")
                or "",
                "memory_context": state.get("memory_context") or [],
            },
            context=runtime.context if runtime is not None else None,
        )
        update: dict[str, Any] = {
            "specialist_outputs": [
                {
                    "turn_id": state.get("turn_id") or "",
                    "specialist": specialist_name,
                    "summary": sub_out.get("summary") or "",
                    "tools_called": sub_out.get("tools_called") or [],
                    "mutated": bool(sub_out.get("mutated", False)),
                }
            ],
            "tools_called": list(sub_out.get("tools_called") or []),
            "mutated": bool(state.get("mutated") or sub_out.get("mutated", False)),
            "pending_proposal": sub_out.get("pending_proposal"),
        }
        if sub_out.get("revision") is not None:
            update["last_revision"] = sub_out["revision"]
            update["mutated_revisions"] = [int(sub_out["revision"])]
        return update

    return _run_subgraph
