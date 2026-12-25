"""CRUD service for durable LangGraph agent workflow runs."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentWorkflowRunModel


def serialize_workflow_run(run: AgentWorkflowRunModel) -> dict[str, Any]:
    """Serialize an AgentWorkflowRunModel into an API-ready dictionary."""
    return {
        "id": run.id,
        "thread_id": run.thread_id,
        "trip_id": run.trip_id,
        "user_id": run.user_id,
        "workflow_type": run.workflow_type,
        "trigger_type": run.trigger_type,
        "status": run.status,
        "summary": run.summary,
        "interrupt_payload": run.interrupt_payload,
        "result_payload": run.result_payload,
        "error_message": run.error_message,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "updated_at": run.updated_at.isoformat() if run.updated_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
    }


class WorkflowRunService:
    """Manages lifecycle persistence for durable LangGraph workflow threads."""

    @staticmethod
    async def create_run(
        session: AsyncSession,
        *,
        trip_id: str,
        user_id: str,
        workflow_type: str,
        thread_id: str | None = None,
        trigger_type: str | None = None,
        summary: str | None = None,
        status: str = "running",
        run_id: str | None = None,
    ) -> AgentWorkflowRunModel:
        rid = run_id or f"wfr_{uuid.uuid4().hex[:12]}"
        tid = thread_id or f"{workflow_type}:{trip_id}:{rid}"
        run = AgentWorkflowRunModel(
            id=rid,
            thread_id=tid,
            trip_id=trip_id,
            user_id=user_id,
            workflow_type=workflow_type,
            trigger_type=trigger_type,
            status=status,
            summary=summary,
        )
        session.add(run)
        await session.commit()
        await session.refresh(run)
        return run

    @staticmethod
    async def get_run_for_trip(
        session: AsyncSession,
        run_id: str,
        trip_id: str,
    ) -> AgentWorkflowRunModel | None:
        result = await session.execute(
            select(AgentWorkflowRunModel).where(
                AgentWorkflowRunModel.id == run_id,
                AgentWorkflowRunModel.trip_id == trip_id,
            )
        )
        return result.scalars().first()

    @staticmethod
    async def list_trip_runs(
        session: AsyncSession,
        trip_id: str,
        *,
        workflow_type: str | None = None,
        status: str | None = None,
        limit: int = 25,
    ) -> list[AgentWorkflowRunModel]:
        stmt = select(AgentWorkflowRunModel).where(
            AgentWorkflowRunModel.trip_id == trip_id
        )
        if workflow_type:
            stmt = stmt.where(AgentWorkflowRunModel.workflow_type == workflow_type)
        if status:
            stmt = stmt.where(AgentWorkflowRunModel.status == status)
        stmt = stmt.order_by(desc(AgentWorkflowRunModel.updated_at)).limit(limit)
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    async def mark_awaiting_approval(
        session: AsyncSession,
        run_id: str,
        *,
        interrupt_payload: dict[str, Any],
        summary: str | None = None,
    ) -> AgentWorkflowRunModel | None:
        run = await session.get(AgentWorkflowRunModel, run_id)
        if run is None:
            return None
        run.status = "awaiting_approval"
        run.interrupt_payload = interrupt_payload
        if summary is not None:
            run.summary = summary
        run.updated_at = datetime.now(timezone.utc)
        await session.commit()
        await session.refresh(run)
        return run

    @staticmethod
    async def mark_completed(
        session: AsyncSession,
        run_id: str,
        *,
        result_payload: dict[str, Any] | None = None,
        summary: str | None = None,
    ) -> AgentWorkflowRunModel | None:
        run = await session.get(AgentWorkflowRunModel, run_id)
        if run is None:
            return None
        now = datetime.now(timezone.utc)
        run.status = "completed"
        run.interrupt_payload = None
        run.result_payload = result_payload
        if summary is not None:
            run.summary = summary
        run.updated_at = now
        run.completed_at = now
        await session.commit()
        await session.refresh(run)
        return run

    @staticmethod
    async def mark_dismissed(
        session: AsyncSession,
        run_id: str,
        *,
        summary: str | None = None,
    ) -> AgentWorkflowRunModel | None:
        run = await session.get(AgentWorkflowRunModel, run_id)
        if run is None:
            return None
        now = datetime.now(timezone.utc)
        run.status = "dismissed"
        run.interrupt_payload = None
        if summary is not None:
            run.summary = summary
        run.updated_at = now
        run.completed_at = now
        await session.commit()
        await session.refresh(run)
        return run

    @staticmethod
    async def mark_failed(
        session: AsyncSession,
        run_id: str,
        *,
        error_message: str,
    ) -> AgentWorkflowRunModel | None:
        run = await session.get(AgentWorkflowRunModel, run_id)
        if run is None:
            return None
        now = datetime.now(timezone.utc)
        run.status = "failed"
        run.error_message = error_message[:1000]
        run.updated_at = now
        run.completed_at = now
        await session.commit()
        await session.refresh(run)
        return run
