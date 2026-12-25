"""State and runtime context for the Multi-Document Reconciler workflow."""

from __future__ import annotations

import operator
from dataclasses import dataclass, field
from typing import Annotated, Any, TypedDict

from langgraph.runtime import Runtime


@dataclass(slots=True)
class ReconcilerContext:
    """Non-checkpointed dependencies for batch document reconciliation runs."""

    session_factory: Any = None
    user: Any = None
    text_extractor: Any = None  # Optional test hook
    document_parser: Any = None  # Optional test hook
    batch_committer: Any = None  # Optional test hook
    extra: dict[str, Any] = field(default_factory=dict)


def resolve_reconciler_context(
    runtime: Runtime[ReconcilerContext] | None,
) -> ReconcilerContext:
    if runtime is not None and runtime.context is not None:
        return runtime.context
    return ReconcilerContext()


class ReconcilerState(TypedDict, total=False):
    run_id: str
    trip_id: str
    user_id: str
    documents: list[dict[str, Any]]
    intake_docs: list[dict[str, Any]]
    existing_tickets: list[dict[str, Any]]
    existing_participants: list[dict[str, Any]]
    extracted_items: Annotated[list[dict[str, Any]], operator.add]
    proposed_tickets: list[dict[str, Any]]
    proposed_anchors: list[dict[str, Any]]
    proposed_expenses: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    confirm_decision: dict[str, Any] | None
    commit_result: dict[str, Any] | None
    status: str
