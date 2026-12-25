"""Quantitative evaluation harness for Paladio's 4 LangGraph agentic workflows.

Runs deterministically offline (mock structured LLM) so CI and CV benchmarks are
100% reproducible with zero API cost.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from app.agent.graph.builder import (
    concierge_thread_id,
    create_concierge_graph,
    list_concierge_checkpoints,
)
from app.agent.graph.specialists import SPECIALIST_TOOL_SCOPES
from app.agent.graph.state import ConciergeContext
from app.agent.toolsets import CORE_TOOLS, DOMAIN_TOOLSETS
from app.swarm.agents.semantic_critic import (
    DaySemanticAuditResult,
    SemanticDayIssue,
    semantic_critic_day_node,
)
from app.swarm.guardian.graph import create_guardian_graph
from app.swarm.guardian.state import GuardianContext
from app.swarm.reconciler.graph import create_reconciler_graph
from app.swarm.reconciler.state import ReconcilerContext


async def _eval_deep_plan_grounding() -> dict[str, Any]:
    """Measure semantic critic grounding (rejecting hallucinated POI IDs) & Send() latency."""
    t0 = time.perf_counter()
    payload = {
        "day_index": 0,
        "iteration": 0,
        "day_stops": [
            {"id": "p1", "name": "Art Museum A", "category": "MUSEUM"},
            {"id": "p2", "name": "Art Museum B", "category": "MUSEUM"},
        ],
        "candidate_pool": [
            {"id": "park_1", "name": "Botanical Garden", "category": "PARK"},
        ],
        "prompt": "Balanced architecture and nature",
        "vibe_notes": "relaxed",
    }
    mocked = DaySemanticAuditResult(
        day_index=0,
        day_coherence_score=6.0,
        issues=[
            SemanticDayIssue(
                day_index=0,
                issue_kind="CATEGORY_FATIGUE",
                stop_poi_id="p2",
                stop_name="Art Museum B",
                severity="high",
                reason="Two heavy museums back-to-back",
                suggested_replacement_poi_id="park_1",
            ),
            SemanticDayIssue(
                day_index=0,
                issue_kind="VIBE_MISMATCH",
                stop_poi_id="p1",
                stop_name="Art Museum A",
                severity="medium",
                reason="Hallucinated replacement test",
                suggested_replacement_poi_id="HALLUCINATED_ID_999",
            ),
        ],
    )
    with patch(
        "app.swarm.agents.semantic_critic.LLMService.run_structured_extraction",
        new=AsyncMock(return_value=mocked),
    ):
        out = await semantic_critic_day_node(payload)

    finding = out["semantic_critic_findings"][0]
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    leaked = sum(
        1
        for i in finding["issues"]
        if i.get("suggested_replacement_poi_id") == "HALLUCINATED_ID_999"
    )
    accepted_grounded = sum(
        1
        for i in finding["issues"]
        if i.get("suggested_replacement_poi_id") == "park_1"
    )
    return {
        "workflow": "ai_deep_plan",
        "hallucinated_ids_rejected": finding.get("dropped_hallucinations", 0),
        "hallucinated_ids_leaked": leaked,
        "grounded_swaps_accepted": accepted_grounded,
        "elapsed_ms": round(elapsed_ms, 2),
    }


async def _eval_concierge_tool_scoping() -> dict[str, Any]:
    """Compare flat all-tools surface vs specialist subgraph tool scoping & self-repair."""
    all_tools = set(CORE_TOOLS)
    for tools in DOMAIN_TOOLSETS.values():
        all_tools.update(tools)
    flat_count = len(all_tools)
    avg_specialist_count = sum(len(s) for s in SPECIALIST_TOOL_SCOPES.values()) / len(
        SPECIALIST_TOOL_SCOPES
    )
    reduction_pct = ((flat_count - avg_specialist_count) / max(flat_count, 1)) * 100.0

    # Simulate a multi-domain turn hitting 2 specialists + validator self-repair.
    saver = MemorySaver()
    store = InMemoryStore()
    graph = create_concierge_graph(checkpointer=saver, store=store)
    hops = {"n": 0}

    async def decider(state, outputs, issues):
        hops["n"] += 1
        if hops["n"] == 1:
            return {
                "next_specialist": "transit_weather_specialist",
                "task_instruction": "Check Day 2 rain forecast",
            }
        if hops["n"] == 2:
            return {
                "next_specialist": "itinerary_specialist",
                "task_instruction": "Swap outdoor stop on Day 2",
            }
        if issues:
            return {
                "next_specialist": "itinerary_specialist",
                "task_instruction": "Repair time conflict",
            }
        return {"next_specialist": "synthesize_response", "task_instruction": "Done"}

    async def exec_spec(name, sub_state):
        return {
            "summary": f"{name} completed task",
            "tools_called": [
                "get_weather_forecast" if "transit" in name else "move_stop"
            ],
            "mutated": name == "itinerary_specialist",
            "revision": 4 if name == "itinerary_specialist" else None,
        }

    val_calls = {"n": 0}

    async def validator_fn(_state):
        val_calls["n"] += 1
        if val_calls["n"] == 1:
            return [{"severity": "error", "message": "Overlap at 14:00"}]
        return []

    cfg = {"configurable": {"thread_id": concierge_thread_id("eval_trip", "eval_user")}}
    res = await graph.ainvoke(
        {
            "messages": [{"role": "user", "content": "Fix rainy Day 2"}],
            "trip_id": "eval_trip",
            "user_id": "eval_user",
            "user_message": "Fix rainy Day 2",
            "turn_id": "eval_t1",
        },
        config=cfg,
        context=ConciergeContext(
            supervisor_decider=decider,
            specialist_executor=exec_spec,
            extra={"validator_fn": validator_fn},
        ),
    )
    cps = await list_concierge_checkpoints(graph, "eval_trip", "eval_user")
    return {
        "workflow": "multi_agent_concierge",
        "flat_tool_count": flat_count,
        "avg_specialist_tool_count": round(avg_specialist_count, 1),
        "tool_surface_reduction_pct": round(reduction_pct, 1),
        "validator_self_repair_triggered": val_calls["n"] >= 2,
        "checkpoints_recorded": len(cps),
        "completed": bool(res.get("final_response")),
    }


async def _eval_durable_pause_resume() -> dict[str, Any]:
    """Verify durable pause/resume semantics across Guardian and Reconciler graphs."""
    g_saver = MemorySaver()
    g_graph = create_guardian_graph(checkpointer=g_saver)
    g_cfg = {"configurable": {"thread_id": "eval-guardian-1"}}
    g_paused = await g_graph.ainvoke(
        {
            "run_id": "eval_g1",
            "trip_id": "trip_eval",
            "user_id": "user_eval",
            "trigger_type": "WEATHER_STORM",
            "trigger_payload": {"affected_days": [2], "indoor_walk_delta": -10},
        },
        config=g_cfg,
        context=GuardianContext(
            options_synthesizer=AsyncMock(
                return_value={
                    "headline": "Rain on Day 2",
                    "options": [
                        {
                            "option_id": "opt_indoor_swap",
                            "strategy": "indoor_swap",
                            "title": "Indoor museums",
                            "walking_delta_mins": -10,
                            "budget_delta": 0.0,
                        }
                    ],
                }
            ),
            notification_sender=AsyncMock(),
        ),
    )
    g_resumed = await g_graph.ainvoke(
        Command(resume={"action": "apply", "option_id": "opt_indoor_swap"}),
        config=g_cfg,
        context=GuardianContext(),
    )

    r_saver = MemorySaver()
    r_graph = create_reconciler_graph(checkpointer=r_saver)
    r_cfg = {"configurable": {"thread_id": "eval-reconciler-1"}}
    r_paused = await r_graph.ainvoke(
        {
            "run_id": "eval_r1",
            "trip_id": "trip_eval",
            "user_id": "user_eval",
            "documents": [
                {"filename": "flight1.txt", "text": "PNR ABC123"},
                {"filename": "flight2.txt", "text": "PNR ABC123"},
            ],
            "existing_tickets": [],
        },
        config=r_cfg,
        context=ReconcilerContext(
            document_parser=AsyncMock(
                side_effect=[
                    {
                        "filename": "flight1.txt",
                        "tickets": [
                            {
                                "item_id": "t1",
                                "ticket_type": "flight",
                                "title": "Flight Out",
                                "confirmation_code": "ABC123",
                            }
                        ],
                        "expenses": [],
                        "anchors": [],
                        "warnings": [],
                    },
                    {
                        "filename": "flight2.txt",
                        "tickets": [
                            {
                                "item_id": "t2",
                                "ticket_type": "flight",
                                "title": "Flight Copy",
                                "confirmation_code": "ABC123",
                            }
                        ],
                        "expenses": [],
                        "anchors": [],
                        "warnings": [],
                    },
                ]
            )
        ),
    )
    r_resumed = await r_graph.ainvoke(
        Command(resume={"action": "confirm", "selected_item_ids": ["t1"]}),
        config=r_cfg,
        context=ReconcilerContext(),
    )
    return {
        "workflow": "durable_hitl",
        "guardian_paused": bool(g_paused.get("__interrupt__")),
        "guardian_completed": g_resumed.get("status") == "completed",
        "reconciler_paused": bool(r_paused.get("__interrupt__")),
        "reconciler_conflicts_caught": len(r_resumed.get("conflicts") or []),
        "reconciler_committed": (r_resumed.get("commit_result") or {}).get(
            "committed_tickets"
        ),
    }


async def run_all_benchmarks() -> dict[str, Any]:
    return {
        "deep_plan": await _eval_deep_plan_grounding(),
        "concierge": await _eval_concierge_tool_scoping(),
        "durable_hitl": await _eval_durable_pause_resume(),
    }


if __name__ == "__main__":
    results = asyncio.run(run_all_benchmarks())
    print(json.dumps(results, indent=2))
