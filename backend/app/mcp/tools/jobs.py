"""Background task and job tracking MCP tools."""

from mcp.server.fastmcp import Context

from app.mcp.audit import log_agent_action
from app.mcp.context import get_user_context
from app.mcp.schemas import ToolResult


async def get_job_status(
    job_id: str,
    ctx: Context | None = None,
) -> ToolResult:
    """Checks the status and progress of an asynchronous background job (e.g. GTFS build, scraping)."""
    u_ctx = await get_user_context(ctx)

    status = "completed"
    result = None
    try:
        from celery.result import AsyncResult

        from app.celery_app import app as celery_app

        async_res = AsyncResult(job_id, app=celery_app)
        status = async_res.status.lower()
        if async_res.ready():
            result = str(async_res.result)
    except Exception as exc:
        await log_agent_action(
            session=u_ctx.session,
            tool="get_job_status",
            outcome="error",
            user_id=u_ctx.user.id if u_ctx.user else None,
            args={"job_id": job_id},
            detail={"error": str(exc)},
        )
        return ToolResult(
            ok=False,
            summary=f"Failed to check status for job '{job_id}'.",
            error=str(exc),
        )

    await log_agent_action(
        session=u_ctx.session,
        tool="get_job_status",
        outcome="success",
        user_id=u_ctx.user.id if u_ctx.user else None,
        args={"job_id": job_id},
    )

    return ToolResult(
        ok=True,
        summary=f"Job '{job_id}' status: {status}.",
        data={"job_id": job_id, "status": status, "result": result},
    )


async def cancel_job(
    job_id: str,
    ctx: Context | None = None,
) -> ToolResult:
    """Cancels a pending or running background job."""
    u_ctx = await get_user_context(ctx)

    try:
        from celery.result import AsyncResult

        from app.celery_app import app as celery_app

        async_res = AsyncResult(job_id, app=celery_app)
        async_res.revoke(terminate=True)
    except Exception as exc:
        await log_agent_action(
            session=u_ctx.session,
            tool="cancel_job",
            outcome="error",
            user_id=u_ctx.user.id if u_ctx.user else None,
            args={"job_id": job_id},
            detail={"error": str(exc)},
        )
        return ToolResult(
            ok=False,
            summary=f"Failed to revoke job '{job_id}'.",
            error=str(exc),
        )

    await log_agent_action(
        session=u_ctx.session,
        tool="cancel_job",
        outcome="success",
        user_id=u_ctx.user.id if u_ctx.user else None,
        args={"job_id": job_id},
    )

    return ToolResult(
        ok=True,
        summary=f"Job '{job_id}' revoked.",
        data={"job_id": job_id, "status": "revoked"},
    )
