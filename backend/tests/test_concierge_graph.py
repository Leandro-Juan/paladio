"""Phase 2 tests: Multi-Agent Trip Concierge (Supervisor, Subgraphs, Validator, HITL, Store, Rewind)."""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from app.agent.graph.builder import (
    concierge_thread_id,
    create_concierge_graph,
    list_concierge_checkpoints,
    rewind_concierge_checkpoint,
)
from app.agent.graph.state import ConciergeContext


@pytest.mark.asyncio
async def test_concierge_multi_specialist_and_validator_repair():
    saver = MemorySaver()
    store = InMemoryStore()
    await store.aput(
        ("users", "u1", "travel_preferences"),
        "pref1",
        {"text": "Prefers slow mornings"},
    )
    graph = create_concierge_graph(checkpointer=saver, store=store)

    seen_memory: list[list[str]] = []
    calls: list[str] = []
    val_count = {"n": 0}

    async def decider(state, outputs, issues):
        if len(outputs) == 0:
            return {
                "next_specialist": "transit_weather_specialist",
                "task_instruction": "Check rain on Day 2",
            }
        if len(outputs) == 1:
            return {
                "next_specialist": "itinerary_specialist",
                "task_instruction": "Swap outdoor stop on Day 2",
            }
        if issues:
            return {
                "next_specialist": "itinerary_specialist",
                "task_instruction": "Fix time overlap",
            }
        return {"next_specialist": "synthesize_response", "task_instruction": "Done"}

    async def spec_exec(name, sub_state):
        calls.append(name)
        seen_memory.append(list(sub_state.get("memory_context") or []))
        return {
            "summary": f"{name} ok",
            "tools_called": [
                "get_weather_forecast" if "transit" in name else "move_stop"
            ],
            "mutated": name == "itinerary_specialist",
            "revision": 2 if name == "itinerary_specialist" else None,
        }

    async def validator(_state):
        val_count["n"] += 1
        return (
            [{"severity": "error", "message": "Overlap"}] if val_count["n"] == 1 else []
        )

    cfg = {"configurable": {"thread_id": concierge_thread_id("t1", "u1")}}
    res = await graph.ainvoke(
        {
            "messages": [{"role": "user", "content": "It is raining on Day 2"}],
            "trip_id": "t1",
            "user_id": "u1",
            "user_message": "It is raining on Day 2",
            "turn_id": "turn_1",
        },
        config=cfg,
        context=ConciergeContext(
            supervisor_decider=decider,
            specialist_executor=spec_exec,
            extra={"validator_fn": validator},
        ),
    )

    assert calls == [
        "transit_weather_specialist",
        "itinerary_specialist",
        "itinerary_specialist",
    ]
    assert ["Prefers slow mornings"] in seen_memory
    assert res["final_response"]

    cps = await list_concierge_checkpoints(graph, "t1", "u1")
    assert len(cps) >= 3
    rewound = await rewind_concierge_checkpoint(
        graph, "t1", "u1", cps[1]["checkpoint_id"]
    )
    assert rewound["checkpoint_id"] == cps[1]["checkpoint_id"]


@pytest.mark.asyncio
async def test_concierge_durable_tier_c_proposal_interrupt():
    saver = MemorySaver()
    graph = create_concierge_graph(checkpointer=saver)
    step = {"n": 0}

    async def decider(state, outputs, issues):
        step["n"] += 1
        if step["n"] == 1:
            return {
                "next_specialist": "bookings_collections_specialist",
                "task_instruction": "Delete old hotel ticket",
            }
        return {"next_specialist": "synthesize_response", "task_instruction": "Done"}

    async def spec_exec(name, _sub_state):
        return {
            "summary": "Awaiting user approval",
            "tools_called": ["delete_ticket"],
            "pending_proposal": {
                "proposal_id": "prop_abc",
                "tool": "delete_ticket",
                "summary": "Delete ticket #42",
            },
        }

    executed_props: list[str] = []

    async def prop_exec(proposal):
        executed_props.append(proposal["proposal_id"])
        return {"summary": "Deleted ticket #42"}

    cfg = {"configurable": {"thread_id": concierge_thread_id("t2", "u2")}}
    ctx = ConciergeContext(
        supervisor_decider=decider,
        specialist_executor=spec_exec,
        proposal_executor=prop_exec,
    )
    paused = await graph.ainvoke(
        {
            "messages": [{"role": "user", "content": "Delete old ticket"}],
            "trip_id": "t2",
            "user_id": "u2",
            "user_message": "Delete old ticket",
            "turn_id": "turn_p",
        },
        config=cfg,
        context=ctx,
    )
    assert "__interrupt__" in paused
    assert paused["__interrupt__"][0].value["type"] == "CONCIERGE_PROPOSAL"

    resumed = await graph.ainvoke(
        Command(resume={"approved": True}),
        config=cfg,
        context=ctx,
    )
    assert executed_props == ["prop_abc"]
    assert "Deleted ticket #42" in resumed["final_response"]
