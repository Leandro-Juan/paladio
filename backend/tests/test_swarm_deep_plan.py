"""Phase 1 tests: AI Deep Plan branch (Send() semantic critic, grounding, narrator, HITL)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from app.swarm.agents.day_narrator import (
    DayNarrative,
    dispatch_narrator,
    merge_narratives_node,
    narrate_day_node,
    narrator_gate_node,
)
from app.swarm.agents.llm_prompt_analyzer import (
    LLMIntentRefinement,
    llm_prompt_analyzer_node,
)
from app.swarm.agents.semantic_critic import (
    DaySemanticAuditResult,
    SemanticDayIssue,
    apply_semantic_repairs_node,
    dispatch_semantic_critic,
    merge_semantic_critique_node,
    semantic_critic_day_node,
    semantic_critic_gate_node,
)
from app.swarm.state import SwarmContext, SwarmState


@pytest.mark.asyncio
async def test_llm_prompt_analyzer_skips_when_disabled():
    res = await llm_prompt_analyzer_node(
        {"ai_deep_plan": False, "prompt": "3 days in Kyoto"}
    )
    assert res == {"ai_deep_plan_active": False}


@pytest.mark.asyncio
async def test_llm_prompt_analyzer_clarification_interrupt_and_resume():
    wf = StateGraph(SwarmState, context_schema=SwarmContext)
    wf.add_node("llm_prompt_analyzer", llm_prompt_analyzer_node)
    wf.add_edge(START, "llm_prompt_analyzer")
    wf.add_edge("llm_prompt_analyzer", END)
    graph = wf.compile(checkpointer=MemorySaver())

    mocked = LLMIntentRefinement(
        contradictions=["Requested both 'intense packed' and 'slow relaxing' pace"],
        clarifying_question="Do you prefer a relaxed or packed pace?",
        clarifying_options=["Relaxed", "Balanced", "Packed"],
    )
    cfg = {"configurable": {"thread_id": "deep-plan-clarify-1"}}
    ctx = SwarmContext(ai_deep_plan=True, llm_available=True, auto_verify=False)

    with patch(
        "app.swarm.agents.llm_prompt_analyzer.LLMService.run_structured_extraction",
        new=AsyncMock(return_value=mocked),
    ):
        paused = await graph.ainvoke(
            {
                "prompt": "Intense packed yet slow relaxing trip to Lisbon",
                "validated_itinerary": {"destination_city": "Lisbon"},
            },
            config=cfg,
            context=ctx,
        )
        assert "__interrupt__" in paused
        assert paused["__interrupt__"][0].value["type"] == "CLARIFICATION_REQUIRED"

        resumed = await graph.ainvoke(
            Command(resume={"answer": "Balanced"}),
            config=cfg,
            context=ctx,
        )
    assert resumed["clarification_asked"] is True
    assert "Balanced" in resumed["prompt"]


@pytest.mark.asyncio
async def test_semantic_critic_send_fanout_and_grounding_filter():
    wf = StateGraph(SwarmState, context_schema=SwarmContext)
    wf.add_node("semantic_critic_gate", semantic_critic_gate_node)
    wf.add_node("semantic_critic_day", semantic_critic_day_node)
    wf.add_node("merge_semantic_critique", merge_semantic_critique_node)
    wf.add_node("apply_semantic_repairs", apply_semantic_repairs_node)
    wf.add_node("narrator_gate", narrator_gate_node)
    wf.add_node("narrate_day", narrate_day_node)
    wf.add_node("merge_narratives", merge_narratives_node)

    async def stub_opt(state):
        # Stop refinement loop on second optimize call.
        return {"final_itinerary": state["final_itinerary"]}

    wf.add_node("planner_optimize", stub_opt)
    wf.add_edge(START, "semantic_critic_gate")
    wf.add_conditional_edges(
        "semantic_critic_gate",
        dispatch_semantic_critic,
        ["semantic_critic_day", "narrator_gate", END],
    )
    wf.add_edge("semantic_critic_day", "merge_semantic_critique")
    wf.add_edge("planner_optimize", "narrator_gate")
    wf.add_conditional_edges(
        "narrator_gate",
        dispatch_narrator,
        ["narrate_day", "merge_narratives"],
    )
    wf.add_edge("narrate_day", "merge_narratives")
    wf.add_edge("merge_narratives", END)
    graph = wf.compile(checkpointer=MemorySaver())

    audit_day0 = DaySemanticAuditResult(
        day_index=0,
        day_coherence_score=5.5,
        issues=[
            SemanticDayIssue(
                day_index=0,
                issue_kind="CATEGORY_FATIGUE",
                stop_poi_id="m2",
                stop_name="Museum 2",
                severity="high",
                reason="Back-to-back museums",
                suggested_replacement_poi_id="park_1",
            ),
            SemanticDayIssue(
                day_index=0,
                issue_kind="VIBE_MISMATCH",
                stop_poi_id="m1",
                stop_name="Museum 1",
                severity="medium",
                reason="Bad fake ID test",
                suggested_replacement_poi_id="FAKE_ID_DO_NOT_ALLOW",
            ),
        ],
    )
    narrative_day0 = DayNarrative(
        day_index=0,
        theme_title="Museums & Garden Escape",
        editorial_summary="A balanced architectural walk ending in green calm.",
        transition_tips=["Arrive early at Museum 1."],
    )

    async def dispatch_extraction(*, output_type, **_kwargs):
        if output_type is DaySemanticAuditResult:
            return audit_day0
        if output_type is DayNarrative:
            return narrative_day0
        return None

    with patch(
        "app.services.llm_service.LLMService.run_structured_extraction",
        new=AsyncMock(side_effect=dispatch_extraction),
    ):
        result = await graph.ainvoke(
            {
                "ai_deep_plan_active": True,
                "prompt": "Balanced art and nature",
                "user_language": "en",
                "semantic_refinement_iteration": 0,
                "daily_pois_data": [
                    [
                        {"id": "m1", "name": "Museum 1", "category": "MUSEUM"},
                        {"id": "m2", "name": "Museum 2", "category": "MUSEUM"},
                        {"id": "park_1", "name": "City Park", "category": "PARK"},
                    ]
                ],
                "final_itinerary": {
                    "days": [
                        {
                            "date": "2026-06-01",
                            "optimal_path": [
                                {
                                    "poi": {
                                        "id": "m1",
                                        "name": "Museum 1",
                                        "category": "MUSEUM",
                                    }
                                },
                                {
                                    "poi": {
                                        "id": "m2",
                                        "name": "Museum 2",
                                        "category": "MUSEUM",
                                    }
                                },
                            ],
                        }
                    ]
                },
            },
            config={"configurable": {"thread_id": "deep-plan-send-1"}},
            context=SwarmContext(ai_deep_plan=True, llm_available=True),
        )

    # Hallucinated ID was rejected; grounded swap applied; narrative attached.
    issues = result["semantic_critic_findings"][0]["issues"]
    assert all(
        i["suggested_replacement_poi_id"] != "FAKE_ID_DO_NOT_ALLOW" for i in issues
    )
    assert result["daily_pois_data"][0][1]["id"] == "park_1"
    assert (
        result["final_itinerary"]["days"][0]["narrative"]["theme_title"]
        == "Museums & Garden Escape"
    )
