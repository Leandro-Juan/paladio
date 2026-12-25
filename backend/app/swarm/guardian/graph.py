"""Compiled StateGraph for the proactive Trip Guardian workflow."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.swarm.guardian.scenarios import (
    apply_resolution_node,
    await_user_decision_node,
    detect_disruption_node,
    dispatch_guardian_scenarios,
    run_scenario_node,
    synthesize_options_node,
)
from app.swarm.guardian.state import GuardianContext, GuardianState


def create_guardian_graph(checkpointer=None):
    """Compile the durable proactive Trip Guardian graph."""
    workflow = StateGraph(GuardianState, context_schema=GuardianContext)

    workflow.add_node("detect_disruption", detect_disruption_node)
    workflow.add_node("run_scenario", run_scenario_node)
    workflow.add_node("synthesize_options", synthesize_options_node)
    workflow.add_node("await_user_decision", await_user_decision_node)
    workflow.add_node("apply_resolution", apply_resolution_node)

    workflow.add_edge(START, "detect_disruption")
    workflow.add_conditional_edges(
        "detect_disruption",
        dispatch_guardian_scenarios,
        ["run_scenario", END],
    )
    workflow.add_edge("run_scenario", "synthesize_options")
    workflow.add_edge("synthesize_options", "await_user_decision")
    workflow.add_edge("await_user_decision", "apply_resolution")
    workflow.add_edge("apply_resolution", END)

    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    return workflow.compile(checkpointer=checkpointer)
