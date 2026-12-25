"""Phase 5 smoke test for the LangGraph evaluation benchmark harness."""

from __future__ import annotations

import pytest

from app.bench.langgraph_eval import run_all_benchmarks


@pytest.mark.asyncio
async def test_langgraph_eval_harness():
    results = await run_all_benchmarks()
    assert results["deep_plan"]["hallucinated_ids_leaked"] == 0
    assert results["deep_plan"]["hallucinated_ids_rejected"] == 1
    assert results["deep_plan"]["grounded_swaps_accepted"] == 1
    assert results["concierge"]["tool_surface_reduction_pct"] > 50.0
    assert results["concierge"]["validator_self_repair_triggered"] is True
    assert results["durable_hitl"]["guardian_completed"] is True
    assert results["durable_hitl"]["reconciler_conflicts_caught"] >= 1
    assert results["durable_hitl"]["reconciler_committed"] == 1
