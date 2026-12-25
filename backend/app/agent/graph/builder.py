"""Compiled Multi-Agent Trip Concierge graph + durable HITL & time-travel helpers."""

from __future__ import annotations

import logging
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from pydantic_ai import Agent

from app.agent.events import AgentServerEvent
from app.agent.graph.memory import load_memory_node, save_memory_node
from app.agent.graph.specialists import MARKDOWN_STYLE_RULES, make_specialist_wrapper
from app.agent.graph.state import (
    ConciergeContext,
    ConciergeState,
    resolve_concierge_context,
)
from app.agent.graph.supervisor import supervisor_router_node
from app.agent.graph.verifier import verify_mutations_node
from app.mcp.context import with_user_context
from app.mcp.proposals import consume_proposal, get_proposal
from app.mcp.server import mcp

logger = logging.getLogger(__name__)


def concierge_thread_id(trip_id: str, user_id: str) -> str:
    """Canonical durable LangGraph thread ID for a user's trip concierge conversation."""
    return f"concierge:{trip_id}:{user_id}"


async def proposal_approval_node(
    state: ConciergeState,
    runtime: Runtime[ConciergeContext] | None = None,
) -> Command[Literal["supervisor"]]:
    """Durable HITL node pausing on Tier C MCP proposals via LangGraph interrupt()."""
    ctx = resolve_concierge_context(runtime)
    proposal = state.get("pending_proposal")
    if not proposal:
        return Command(goto="supervisor")

    decision: Any = interrupt(
        {
            "type": "CONCIERGE_PROPOSAL",
            "proposal": proposal,
        }
    )

    approved = False
    if isinstance(decision, dict):
        approved = bool(decision.get("approved"))
    elif decision is True:
        approved = True

    prop_id = proposal.get("proposal_id")
    outcome_summary = "Proposal rejected by user."
    if approved and prop_id:
        if ctx.proposal_executor is not None:
            res = await ctx.proposal_executor(proposal)
            outcome_summary = str(res.get("summary") or "Proposal executed.")
        else:
            stored = await get_proposal(prop_id)
            if stored and ctx.user is not None and ctx.session is not None:
                tool_name = stored.get("tool")
                tool_args = dict(stored.get("arguments") or {})
                tool_args["confirmed"] = True
                async with with_user_context(
                    user=ctx.user, session=ctx.session, auth_mode="trip_agent_ws"
                ):
                    await mcp.call_tool(tool_name, tool_args)
                await consume_proposal(prop_id)
                outcome_summary = f"Approved and executed '{tool_name}'."
    elif prop_id:
        await consume_proposal(prop_id)

    return Command(
        update={
            "pending_proposal": None,
            "proposal_decision": {
                "proposal_id": prop_id,
                "approved": approved,
                "summary": outcome_summary,
            },
            "mutated": bool(state.get("mutated") or approved),
            "specialist_outputs": [
                {
                    "turn_id": state.get("turn_id") or "",
                    "specialist": "proposal_approval",
                    "summary": outcome_summary,
                    "tools_called": [],
                    "mutated": approved,
                }
            ],
        },
        goto="supervisor",
    )


async def synthesize_response_node(
    state: ConciergeState,
    runtime: Runtime[ConciergeContext] | None = None,
) -> dict[str, Any]:
    """Combines all specialist outputs into one grounded, streaming user-facing reply."""
    ctx = resolve_concierge_context(runtime)
    turn_id = state.get("turn_id") or ""
    outputs = [
        o
        for o in (state.get("specialist_outputs") or [])
        if o.get("turn_id") == turn_id
    ]

    final_text = ""
    if ctx.synthesizer is not None:
        final_text = str(await ctx.synthesizer(state, outputs))
    elif len(outputs) == 1 and outputs[0].get("summary"):
        final_text = str(outputs[0]["summary"])
    elif ctx.model is not None and outputs:
        synth_prompt = (
            f"User request: {state.get('user_message') or ''}\n\n"
            f"Specialist reports:\n"
            + "\n".join(
                f"- [{o.get('specialist')}]: {o.get('summary')}" for o in outputs
            )
            + "\n\nWrite one clear, concise, grounded answer summarizing what was checked and changed."
        )
        try:
            synth_agent = Agent(
                model=ctx.model,
                system_prompt=(
                    "You are Paladio's Trip Concierge synthesizing specialist results. "
                    "Only cite facts, numbers, and edits present in the specialist reports."
                    + MARKDOWN_STYLE_RULES
                ),
            )
            res = await synth_agent.run(synth_prompt)
            final_text = str(res.output or "")
        except Exception as exc:
            logger.warning("Concierge synthesis fallback: %s", exc)
            final_text = "\n\n".join(
                str(o.get("summary") or "") for o in outputs if o.get("summary")
            )
    else:
        final_text = (
            "\n\n".join(
                str(o.get("summary") or "") for o in outputs if o.get("summary")
            )
            or "Completed your request."
        )

    if ctx.event_queue is not None and final_text:
        await ctx.event_queue.put(
            AgentServerEvent(
                event="token",
                turn_id=ctx.turn_id,
                token=final_text,
            )
        )

    return {
        "final_response": final_text,
        "messages": [{"role": "assistant", "content": final_text}],
    }


def create_concierge_graph(checkpointer=None, store=None):
    """Compile the Multi-Agent Trip Concierge parent StateGraph."""
    workflow = StateGraph(ConciergeState, context_schema=ConciergeContext)

    workflow.add_node("load_memory", load_memory_node)
    workflow.add_node("supervisor", supervisor_router_node)
    workflow.add_node(
        "itinerary_specialist", make_specialist_wrapper("itinerary_specialist")
    )
    workflow.add_node(
        "transit_weather_specialist",
        make_specialist_wrapper("transit_weather_specialist"),
    )
    workflow.add_node(
        "budget_expenses_specialist",
        make_specialist_wrapper("budget_expenses_specialist"),
    )
    workflow.add_node(
        "bookings_collections_specialist",
        make_specialist_wrapper("bookings_collections_specialist"),
    )
    workflow.add_node("verify_mutations", verify_mutations_node)
    workflow.add_node("proposal_approval", proposal_approval_node)
    workflow.add_node("synthesize_response", synthesize_response_node)
    workflow.add_node("save_memory", save_memory_node)

    workflow.add_edge(START, "load_memory")
    workflow.add_edge("load_memory", "supervisor")
    for spec_name in (
        "itinerary_specialist",
        "transit_weather_specialist",
        "budget_expenses_specialist",
        "bookings_collections_specialist",
    ):
        workflow.add_edge(spec_name, "verify_mutations")
    workflow.add_edge("synthesize_response", "save_memory")
    workflow.add_edge("save_memory", END)

    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    return workflow.compile(checkpointer=checkpointer, store=store)


async def list_concierge_checkpoints(
    graph: Any,
    trip_id: str,
    user_id: str,
    limit: int = 12,
) -> list[dict[str, Any]]:
    """Return recent LangGraph state checkpoints for time-travel / rewind UI."""
    if graph is None:
        return []
    cfg = {"configurable": {"thread_id": concierge_thread_id(trip_id, user_id)}}
    entries: list[dict[str, Any]] = []
    async for snapshot in graph.aget_state_history(cfg, limit=limit):
        scfg = snapshot.config.get("configurable", {})
        values = snapshot.values or {}
        entries.append(
            {
                "checkpoint_id": scfg.get("checkpoint_id"),
                "created_at": getattr(snapshot, "created_at", None),
                "next": list(getattr(snapshot, "next", ()) or ()),
                "user_message": str(values.get("user_message") or "")[:120],
                "last_revision": values.get("last_revision"),
                "active_specialist": values.get("active_specialist"),
                "tools_called": list(values.get("tools_called") or [])[-8:],
            }
        )
    return entries


async def rewind_concierge_checkpoint(
    graph: Any,
    trip_id: str,
    user_id: str,
    checkpoint_id: str,
) -> dict[str, Any]:
    """Fork the LangGraph thread back to a selected checkpoint_id and return its metadata."""
    tid = concierge_thread_id(trip_id, user_id)
    target_cfg = {"configurable": {"thread_id": tid, "checkpoint_id": checkpoint_id}}
    snapshot = await graph.aget_state(target_cfg)
    if snapshot is None or not snapshot.values:
        raise ValueError(f"Checkpoint '{checkpoint_id}' not found for trip {trip_id}.")
    values = dict(snapshot.values)
    # Create a forked head pointing at the chosen snapshot state.
    await graph.aupdate_state(
        {"configurable": {"thread_id": tid}},
        values={
            "user_message": values.get("user_message") or "",
            "last_revision": values.get("last_revision"),
            "active_specialist": None,
            "pending_proposal": None,
            "validation_issues": [],
        },
    )
    return {
        "checkpoint_id": checkpoint_id,
        "last_revision": values.get("last_revision"),
        "user_message": values.get("user_message") or "",
    }
