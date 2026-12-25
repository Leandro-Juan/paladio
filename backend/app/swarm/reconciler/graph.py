"""Compiled StateGraph for the Multi-Document Booking & Receipt Reconciler."""

from __future__ import annotations

from langgraph.graph import END, START, StateGraph

from app.swarm.reconciler.nodes import (
    commit_reconciled_batch_node,
    confirm_batch_diff_node,
    dispatch_documents,
    extract_single_document_node,
    intake_documents_node,
    reconcile_against_trip_node,
)
from app.swarm.reconciler.state import ReconcilerContext, ReconcilerState


def create_reconciler_graph(checkpointer=None):
    """Compile the durable batch document reconciler LangGraph."""
    workflow = StateGraph(ReconcilerState, context_schema=ReconcilerContext)

    workflow.add_node("intake_documents", intake_documents_node)
    workflow.add_node("extract_single_document", extract_single_document_node)
    workflow.add_node("reconcile_against_trip", reconcile_against_trip_node)
    workflow.add_node("confirm_batch_diff", confirm_batch_diff_node)
    workflow.add_node("commit_reconciled_batch", commit_reconciled_batch_node)

    workflow.add_edge(START, "intake_documents")
    workflow.add_conditional_edges(
        "intake_documents",
        dispatch_documents,
        ["extract_single_document", END],
    )
    workflow.add_edge("extract_single_document", "reconcile_against_trip")
    workflow.add_edge("reconcile_against_trip", "confirm_batch_diff")
    workflow.add_edge("confirm_batch_diff", "commit_reconciled_batch")
    workflow.add_edge("commit_reconciled_batch", END)

    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    return workflow.compile(checkpointer=checkpointer)
