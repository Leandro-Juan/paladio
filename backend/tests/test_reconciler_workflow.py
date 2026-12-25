"""Phase 4 tests: Multi-Document Booking & Receipt Reconciler (Send() batch + conflicts + HITL)."""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.swarm.reconciler.graph import create_reconciler_graph
from app.swarm.reconciler.state import ReconcilerContext


@pytest.mark.asyncio
async def test_reconciler_parallel_extraction_conflicts_and_batch_commit():
    graph = create_reconciler_graph(checkpointer=MemorySaver())
    committed: dict = {}

    async def doc_parser(filename, _text):
        if filename == "outbound.pdf":
            return {
                "filename": filename,
                "tickets": [
                    {
                        "item_id": "t_out",
                        "ticket_type": "flight",
                        "title": "MAD -> NRT",
                        "confirmation_code": "XYZ789",
                        "end_time": "2026-07-01T10:00",
                    }
                ],
                "expenses": [],
                "anchors": [],
                "warnings": [],
            }
        if filename == "duplicate.pdf":
            return {
                "filename": filename,
                "tickets": [
                    {
                        "item_id": "t_dup",
                        "ticket_type": "flight",
                        "title": "MAD -> NRT (copy)",
                        "confirmation_code": "XYZ789",
                    }
                ],
                "expenses": [],
                "anchors": [],
                "warnings": [],
            }
        return {
            "filename": filename,
            "tickets": [
                {
                    "item_id": "t_hotel",
                    "ticket_type": "hotel",
                    "title": "Shinjuku Inn",
                    "start_time": "2026-07-02T15:00",
                }
            ],
            "expenses": [
                {
                    "item_id": "e_dinner",
                    "description": "Ramen Dinner",
                    "amount": 42.5,
                    "currency": "EUR",
                }
            ],
            "anchors": [],
            "warnings": [],
        }

    async def committer(_state, tickets, anchors, expenses):
        committed["tickets"] = [t["item_id"] for t in tickets]
        committed["expenses"] = [e["item_id"] for e in expenses]
        return {"committed_tickets": len(tickets), "committed_expenses": len(expenses)}

    cfg = {"configurable": {"thread_id": "reconciler-test-1"}}
    ctx = ReconcilerContext(document_parser=doc_parser, batch_committer=committer)

    paused = await graph.ainvoke(
        {
            "run_id": "r1",
            "trip_id": "trip_77",
            "user_id": "u_1",
            "documents": [
                {"filename": "outbound.pdf", "text": "flight"},
                {"filename": "duplicate.pdf", "text": "flight copy"},
                {"filename": "hotel_and_receipt.pdf", "text": "hotel + dinner"},
            ],
            "existing_tickets": [],
        },
        config=cfg,
        context=ctx,
    )
    assert "__interrupt__" in paused
    diff = paused["__interrupt__"][0].value
    conflict_types = {c["type"] for c in diff["conflicts"]}
    assert "DUPLICATE_IN_BATCH" in conflict_types
    assert "TRANSFER_DATE_MISMATCH" in conflict_types

    resumed = await graph.ainvoke(
        Command(
            resume={"action": "confirm", "selected_item_ids": ["t_out", "e_dinner"]}
        ),
        config=cfg,
        context=ctx,
    )
    assert resumed["status"] == "completed"
    assert committed == {"tickets": ["t_out"], "expenses": ["e_dinner"]}
