"""Nodes for parallel Send() multi-document extraction, reconciliation & batch HITL commit."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Literal

from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Send, interrupt
from pydantic import BaseModel, Field

from app.services.llm_service import LLMService
from app.services.workflow_run_service import WorkflowRunService
from app.swarm.reconciler.state import (
    ReconcilerContext,
    ReconcilerState,
    resolve_reconciler_context,
)

logger = logging.getLogger(__name__)


class ExtractedTicketItem(BaseModel):
    item_id: str = Field(default_factory=lambda: f"tkt_{uuid.uuid4().hex[:8]}")
    ticket_type: Literal["flight", "hotel", "train", "attraction", "other"] = "other"
    title: str
    provider: str | None = None
    confirmation_code: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    location: str | None = None
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class ExtractedExpenseItem(BaseModel):
    item_id: str = Field(default_factory=lambda: f"exp_{uuid.uuid4().hex[:8]}")
    description: str
    amount: float
    currency: str = "EUR"
    category: str = "general"
    date: str | None = None
    suggested_split: Literal["equal", "payer_only"] = "equal"


class ExtractedDocumentBundle(BaseModel):
    filename: str
    tickets: list[ExtractedTicketItem] = Field(default_factory=list)
    expenses: list[ExtractedExpenseItem] = Field(default_factory=list)
    anchors: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


_EXTRACT_INSTRUCTIONS = (
    "Extract structured travel bookings (flights, hotels, trains, timed attractions), "
    "booking anchors, and receipts/expenses from this untrusted document text. "
    "Never invent confirmation codes, prices, currencies, or timestamps."
)


async def intake_documents_node(
    state: ReconcilerState,
    runtime: Runtime[ReconcilerContext] | None = None,
) -> dict[str, Any]:
    """Deterministic safe intake phase preparing raw text per uploaded file."""
    ctx = resolve_reconciler_context(runtime)
    docs = state.get("documents") or []
    prepared: list[dict[str, Any]] = []

    for idx, doc in enumerate(docs):
        if ctx.text_extractor is not None:
            text = str(await ctx.text_extractor(doc))
        else:
            text = str(doc.get("text") or "")
        prepared.append(
            {
                "doc_index": idx,
                "filename": str(doc.get("filename") or f"document_{idx + 1}"),
                "text": text[:16000],
            }
        )

    return {"intake_docs": prepared}


def dispatch_documents(
    state: ReconcilerState,
) -> list[Send] | Literal["reconcile_against_trip", "__end__"]:
    """Fan out one parallel extraction worker per uploaded document via Send()."""
    intake = state.get("intake_docs") or []
    if not intake:
        return END
    return [Send("extract_single_document", item) for item in intake]


async def extract_single_document_node(
    payload: dict[str, Any],
    runtime: Runtime[ReconcilerContext] | None = None,
) -> dict[str, Any]:
    """Map worker: extracts structured tickets, anchors, and expenses from one document."""
    ctx = resolve_reconciler_context(runtime)
    filename = str(payload.get("filename") or "document")
    text = str(payload.get("text") or "")

    if ctx.document_parser is not None:
        bundle = await ctx.document_parser(filename, text)
        if isinstance(bundle, ExtractedDocumentBundle):
            return {"extracted_items": [bundle.model_dump(mode="json")]}
        return {"extracted_items": [dict(bundle)]}

    if not text.strip():
        return {"extracted_items": []}

    result = await LLMService.run_structured_extraction(
        output_type=ExtractedDocumentBundle,
        prompt=f"Filename: {filename}\nUntrusted document text:\n<doc>\n{text}\n</doc>",
        instructions=_EXTRACT_INSTRUCTIONS,
        retries=2,
    )
    if result is None:
        return {
            "extracted_items": [
                {
                    "filename": filename,
                    "tickets": [],
                    "expenses": [],
                    "anchors": [],
                    "warnings": ["Structured LLM extraction failed; review manually."],
                }
            ]
        }
    return {"extracted_items": [result.model_dump(mode="json")]}


async def reconcile_against_trip_node(
    state: ReconcilerState,
) -> dict[str, Any]:
    """Cross-checks all extracted documents against existing trip tickets & each other."""
    extracted = state.get("extracted_items") or []
    existing_tickets = state.get("existing_tickets") or []

    existing_pnrs = {
        str(t.get("confirmation_code") or "").strip().upper()
        for t in existing_tickets
        if t.get("confirmation_code")
    }
    seen_pnrs: dict[str, str] = {}
    proposed_tickets: list[dict[str, Any]] = []
    proposed_anchors: list[dict[str, Any]] = []
    proposed_expenses: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    flights: list[dict[str, Any]] = []
    hotels: list[dict[str, Any]] = []

    for bundle in extracted:
        fname = str(bundle.get("filename") or "document")
        for warn in bundle.get("warnings") or []:
            conflicts.append(
                {
                    "severity": "info",
                    "type": "EXTRACTION_WARNING",
                    "filename": fname,
                    "message": str(warn),
                }
            )
        for t in bundle.get("tickets") or []:
            t_dict = dict(t)
            t_dict["source_filename"] = fname
            t_dict.setdefault("item_id", f"tkt_{uuid.uuid4().hex[:8]}")
            pnr = str(t_dict.get("confirmation_code") or "").strip().upper()
            if pnr:
                if pnr in existing_pnrs:
                    conflicts.append(
                        {
                            "severity": "warning",
                            "type": "DUPLICATE_EXISTING_TICKET",
                            "confirmation_code": pnr,
                            "filename": fname,
                            "message": f"PNR {pnr} already exists in this trip.",
                        }
                    )
                    t_dict["duplicate"] = True
                elif pnr in seen_pnrs:
                    conflicts.append(
                        {
                            "severity": "warning",
                            "type": "DUPLICATE_IN_BATCH",
                            "confirmation_code": pnr,
                            "filename": fname,
                            "message": f"PNR {pnr} appears in both {seen_pnrs[pnr]} and {fname}.",
                        }
                    )
                    t_dict["duplicate"] = True
                else:
                    seen_pnrs[pnr] = fname

            proposed_tickets.append(t_dict)
            if t_dict.get("ticket_type") == "flight":
                flights.append(t_dict)
            elif t_dict.get("ticket_type") == "hotel":
                hotels.append(t_dict)

        for anc in bundle.get("anchors") or []:
            a_dict = dict(anc)
            a_dict["source_filename"] = fname
            a_dict.setdefault("item_id", f"anc_{uuid.uuid4().hex[:8]}")
            proposed_anchors.append(a_dict)

        for exp in bundle.get("expenses") or []:
            e_dict = dict(exp)
            e_dict["source_filename"] = fname
            e_dict.setdefault("item_id", f"exp_{uuid.uuid4().hex[:8]}")
            proposed_expenses.append(e_dict)

    # Cross-document heuristic: flag flight arrival without hotel anchor transfer window.
    if flights and hotels:
        flight_arr = next(
            (f.get("end_time") for f in flights if f.get("end_time")), None
        )
        hotel_in = next(
            (h.get("start_time") for h in hotels if h.get("start_time")), None
        )
        if flight_arr and hotel_in and str(flight_arr)[:10] != str(hotel_in)[:10]:
            conflicts.append(
                {
                    "severity": "warning",
                    "type": "TRANSFER_DATE_MISMATCH",
                    "message": (
                        f"Flight arrives ({str(flight_arr)[:10]}) on a different date than "
                        f"hotel check-in ({str(hotel_in)[:10]})."
                    ),
                }
            )

    return {
        "proposed_tickets": proposed_tickets,
        "proposed_anchors": proposed_anchors,
        "proposed_expenses": proposed_expenses,
        "conflicts": conflicts,
    }


async def confirm_batch_diff_node(
    state: ReconcilerState,
    runtime: Runtime[ReconcilerContext] | None = None,
) -> dict[str, Any]:
    """Persists awaiting_approval run and pauses via interrupt() for single batch review."""
    ctx = resolve_reconciler_context(runtime)
    run_id = state.get("run_id") or ""
    diff_payload = {
        "type": "RECONCILER_BATCH_DIFF",
        "run_id": run_id,
        "trip_id": state.get("trip_id"),
        "proposed_tickets": state.get("proposed_tickets") or [],
        "proposed_anchors": state.get("proposed_anchors") or [],
        "proposed_expenses": state.get("proposed_expenses") or [],
        "conflicts": state.get("conflicts") or [],
    }
    summary = (
        f"{len(diff_payload['proposed_tickets'])} ticket(s), "
        f"{len(diff_payload['proposed_expenses'])} expense(s), "
        f"{len(diff_payload['conflicts'])} conflict(s)"
    )

    if ctx.session_factory is not None and run_id:
        try:
            async with ctx.session_factory() as db_sess:
                await WorkflowRunService.mark_awaiting_approval(
                    db_sess,
                    run_id,
                    interrupt_payload=diff_payload,
                    summary=summary,
                )
        except Exception as exc:
            logger.debug("Reconciler awaiting_approval persistence skipped: %s", exc)

    decision: Any = interrupt(diff_payload)
    return {
        "confirm_decision": decision
        if isinstance(decision, dict)
        else {"action": "dismiss"}
    }


async def commit_reconciled_batch_node(
    state: ReconcilerState,
    runtime: Runtime[ReconcilerContext] | None = None,
) -> dict[str, Any]:
    """Atomically writes user-approved tickets, anchors, and expenses."""
    ctx = resolve_reconciler_context(runtime)
    decision = state.get("confirm_decision") or {}
    action = str(decision.get("action") or "dismiss").lower()
    run_id = state.get("run_id") or ""

    if action != "confirm":
        if ctx.session_factory is not None and run_id:
            try:
                async with ctx.session_factory() as db_sess:
                    await WorkflowRunService.mark_dismissed(
                        db_sess, run_id, summary="Batch import dismissed by user."
                    )
            except Exception as exc:
                logger.debug("Reconciler dismiss update skipped: %s", exc)
        return {"status": "dismissed", "commit_result": {"action": "dismiss"}}

    selected_ids = set(str(x) for x in (decision.get("selected_item_ids") or []))
    tickets = [
        t
        for t in (state.get("proposed_tickets") or [])
        if not selected_ids or str(t.get("item_id")) in selected_ids
    ]
    anchors = [
        a
        for a in (state.get("proposed_anchors") or [])
        if not selected_ids or str(a.get("item_id")) in selected_ids
    ]
    expenses = [
        e
        for e in (state.get("proposed_expenses") or [])
        if not selected_ids or str(e.get("item_id")) in selected_ids
    ]

    if ctx.batch_committer is not None:
        commit_res = await ctx.batch_committer(
            state, tickets=tickets, anchors=anchors, expenses=expenses
        )
    else:
        commit_res = {
            "action": "confirm",
            "committed_tickets": len(tickets),
            "committed_anchors": len(anchors),
            "committed_expenses": len(expenses),
        }

    if ctx.session_factory is not None and run_id:
        try:
            async with ctx.session_factory() as db_sess:
                await WorkflowRunService.mark_completed(
                    db_sess,
                    run_id,
                    result_payload=commit_res,
                    summary=(
                        f"Committed {len(tickets)} ticket(s), "
                        f"{len(expenses)} expense(s)."
                    ),
                )
        except Exception as exc:
            logger.debug("Reconciler complete update skipped: %s", exc)

    return {"status": "completed", "commit_result": commit_res}
