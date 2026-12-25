"""Phase 3 tests: Proactive Trip Guardian (Send() scenarios, durable HITL pause/resume)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.swarm.guardian.graph import create_guardian_graph
from app.swarm.guardian.state import GuardianContext


@pytest.mark.asyncio
async def test_guardian_parallel_scenarios_pause_and_apply():
    graph = create_guardian_graph(checkpointer=MemorySaver())
    notified: list[dict] = []
    applied: list[str] = []

    async def notifier(payload):
        notified.append(payload)

    async def applier(_state, selected):
        applied.append(selected["option_id"])
        return {"revision": 9, "option_id": selected["option_id"]}

    cfg = {"configurable": {"thread_id": "guardian-test-1"}}
    ctx = GuardianContext(
        notification_sender=notifier,
        resolution_applier=applier,
        options_synthesizer=AsyncMock(
            return_value={
                "headline": "Heavy rain forecast on Day 2",
                "options": [
                    {
                        "option_id": "opt_indoor_swap",
                        "strategy": "indoor_swap",
                        "title": "Swap outdoor stops for indoor museums",
                        "walking_delta_mins": -15,
                        "budget_delta": 0.0,
                    },
                    {
                        "option_id": "opt_day_swap",
                        "strategy": "day_swap",
                        "title": "Swap Day 2 with Day 3",
                        "walking_delta_mins": 0,
                        "budget_delta": 0.0,
                    },
                ],
            }
        ),
    )

    paused = await graph.ainvoke(
        {
            "run_id": "g_run_1",
            "trip_id": "trip_99",
            "user_id": "user_1",
            "trigger_type": "WEATHER_STORM",
            "trigger_payload": {"affected_days": [2], "indoor_walk_delta": -15},
            "trip_destination": "Kyoto",
        },
        config=cfg,
        context=ctx,
    )
    assert "__interrupt__" in paused
    assert len(notified) == 1
    assert len(paused["scenario_results"]) == 2

    resumed = await graph.ainvoke(
        Command(resume={"action": "apply", "option_id": "opt_indoor_swap"}),
        config=cfg,
        context=ctx,
    )
    assert applied == ["opt_indoor_swap"]
    assert resumed["status"] == "completed"
    assert resumed["applied_result"]["revision"] == 9


@pytest.mark.asyncio
async def test_guardian_exits_early_when_no_disruption():
    graph = create_guardian_graph(checkpointer=MemorySaver())
    res = await graph.ainvoke(
        {
            "run_id": "g_run_none",
            "trip_id": "trip_99",
            "user_id": "user_1",
            "trigger_type": "DEAL_DROP",
            "trigger_payload": {"drop_pct": 3.0},
        },
        config={"configurable": {"thread_id": "guardian-none-1"}},
        context=GuardianContext(),
    )
    assert res["has_disruption"] is False
    assert "__interrupt__" not in res
