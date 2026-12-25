"""REST API for the proactive Trip Guardian LangGraph workflow."""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from langgraph.types import Command
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.access import TripAccessLevel, assert_trip_access
from app.db.models import UserModel
from app.db.session import async_session, get_db
from app.services.workflow_run_service import (
    WorkflowRunService,
    serialize_workflow_run,
)
from app.swarm.guardian.state import GuardianContext
from app.swarm.llm_gate import check_llm_agent_capability

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Trip Guardian"])


class GuardianScanRequest(BaseModel):
    trigger_type: Literal[
        "WEATHER_STORM", "DEAL_DROP", "FLIGHT_SHIFT", "MANUAL_SCAN"
    ] = "MANUAL_SCAN"
    trigger_payload: dict[str, Any] = Field(default_factory=dict)


class GuardianResolveRequest(BaseModel):
    action: Literal["apply", "dismiss"]
    option_id: str | None = None


@router.post("/trips/{trip_id}/guardian/scan")
async def trigger_guardian_scan(
    trip_id: str,
    payload: GuardianScanRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserModel, Depends(get_current_user)],
) -> dict[str, Any]:
    """Start an on-demand proactive Trip Guardian scan for a trip."""
    trip = await assert_trip_access(user, trip_id, TripAccessLevel.EDITOR, session)

    cap = await check_llm_agent_capability(session=session)
    if not cap.available:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Trip Guardian requires a configured LLM ({cap.reason}).",
        )

    graph = getattr(request.app.state, "guardian_graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Trip Guardian graph is not initialized.",
        )

    run = await WorkflowRunService.create_run(
        session,
        trip_id=trip_id,
        user_id=user.id,
        workflow_type="guardian",
        trigger_type=payload.trigger_type,
        summary="Scanning trip for actionable recovery options...",
    )
    cfg = {"configurable": {"thread_id": run.thread_id}}
    g_ctx = GuardianContext(session_factory=async_session, user=user)

    result = await graph.ainvoke(
        {
            "run_id": run.id,
            "trip_id": trip_id,
            "user_id": user.id,
            "trigger_type": payload.trigger_type,
            "trigger_payload": payload.trigger_payload,
            "trip_destination": trip.destination,
            "base_revision": getattr(trip, "revision", None),
            "user_language": "en",
        },
        config=cfg,
        context=g_ctx,
    )

    if isinstance(result, dict) and not result.get("has_disruption"):
        await WorkflowRunService.mark_completed(
            session,
            run.id,
            result_payload={"has_disruption": False},
            summary=str(result.get("disruption_summary") or "No disruption detected."),
        )

    updated = await WorkflowRunService.get_run_for_trip(session, run.id, trip_id)
    return {
        "run": serialize_workflow_run(updated) if updated else {"id": run.id},
        "awaiting_approval": bool(
            isinstance(result, dict) and result.get("__interrupt__")
        ),
    }


@router.get("/trips/{trip_id}/guardian/runs")
async def list_guardian_runs(
    trip_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserModel, Depends(get_current_user)],
) -> dict[str, Any]:
    """List pending and recent Trip Guardian workflow runs for a trip."""
    await assert_trip_access(user, trip_id, TripAccessLevel.VIEWER, session)
    runs = await WorkflowRunService.list_trip_runs(
        session, trip_id, workflow_type="guardian", limit=20
    )
    return {"runs": [serialize_workflow_run(r) for r in runs]}


@router.post("/trips/{trip_id}/guardian/runs/{run_id}/resolve")
async def resolve_guardian_run(
    trip_id: str,
    run_id: str,
    payload: GuardianResolveRequest,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[UserModel, Depends(get_current_user)],
) -> dict[str, Any]:
    """Resume a durable paused Trip Guardian run with the user's decision."""
    await assert_trip_access(user, trip_id, TripAccessLevel.EDITOR, session)

    run = await WorkflowRunService.get_run_for_trip(session, run_id, trip_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Guardian run not found for this trip.",
        )
    if run.status != "awaiting_approval":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Guardian run is not awaiting approval (status={run.status}).",
        )

    graph = getattr(request.app.state, "guardian_graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Trip Guardian graph is not initialized.",
        )

    cfg = {"configurable": {"thread_id": run.thread_id}}
    g_ctx = GuardianContext(session_factory=async_session, user=user)
    resumed = await graph.ainvoke(
        Command(
            resume={
                "action": payload.action,
                "option_id": payload.option_id,
            }
        ),
        config=cfg,
        context=g_ctx,
    )
    updated = await WorkflowRunService.get_run_for_trip(session, run_id, trip_id)
    return {
        "run": serialize_workflow_run(updated) if updated else {"id": run_id},
        "result": (resumed or {}).get("applied_result")
        if isinstance(resumed, dict)
        else None,
    }
