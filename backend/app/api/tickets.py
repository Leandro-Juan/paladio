import email.errors
import logging
import subprocess
import zipfile
from contextlib import suppress
from typing import Annotated, Any

import httpx
from anthropic import AnthropicError
from app.api.deps import get_optional_user
from app.db.models import UserModel
from app.db.session import get_db
from app.schemas.ticket import (
    AttractionSuggestion,
    ScanResponse,
    TripTicketAttachmentResponse,
    TripTicketCreate,
    TripTicketResponse,
    TripTicketScanUpdate,
    TripTicketsListResponse,
    TripTicketUpdate,
)
from app.services.settings_service import SettingsService
from app.services.travel_document_scanner import (
    MAX_FILE_SIZE,
    detect_magic_type,
    scan_travel_document,
    suggest_wallet_ticket_matches,
)
from app.services.wallet_storage import save_temp_upload, save_ticket_attachment
from app.wallet.seeding import extract_itinerary_seeds, sync_trip_tickets
from app.wallet.service import (
    apply_ticket_scan,
    check_trip_access,
    create_ticket,
    delete_attachment,
    delete_ticket,
    get_attachment_file,
    get_ticket,
    get_ticket_model,
    list_tickets,
    reject_duplicate_document,
    serialize_attachment,
    update_ticket,
)
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from google.genai.errors import APIError
from openai import OpenAIError
from pypdf.errors import PyPdfError
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

router = APIRouter()


async def read_wallet_upload(file: UploadFile) -> bytes:
    content = await file.read(MAX_FILE_SIZE + 1)
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=413, detail="File exceeds maximum size limit of 10 MB."
        )
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    return content


def attachment_media_type(content: bytes) -> str:
    mime_type = detect_magic_type(content)
    if mime_type is None:
        raise HTTPException(status_code=415, detail="Unsupported file format.")
    return mime_type


@router.get(
    "/{trip_id}/tickets",
    response_model=list[TripTicketResponse] | TripTicketsListResponse,
    summary="List tickets for a trip",
)
async def get_trip_tickets(
    trip_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    ticket_type: str | None = Query(None, alias="type"),
    status_filter: str | None = Query(None, alias="status"),
    include: str | None = Query(None),
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    tickets = await list_tickets(
        trip_id, current_user, ticket_type, status_filter, session
    )

    if include == "suggestions":
        trip, _ = await check_trip_access(
            trip_id, current_user, session, require_write=False
        )
        _, suggestions = extract_itinerary_seeds(trip)
        return TripTicketsListResponse(
            tickets=tickets,
            suggestions=suggestions,
            has_drift=any(t.drift for t in tickets),
        )

    return tickets


@router.get(
    "/{trip_id}/tickets/suggestions",
    response_model=list[AttractionSuggestion],
    summary="Get non-persisted attraction ticket suggestions from itinerary",
)
async def get_ticket_suggestions(
    trip_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    trip, _ = await check_trip_access(
        trip_id, current_user, session, require_write=False
    )
    _, suggestions = extract_itinerary_seeds(trip)
    return suggestions


@router.post(
    "/{trip_id}/tickets",
    response_model=TripTicketResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a ticket manually or from confirmed scan draft",
)
async def create_trip_ticket(
    trip_id: str,
    ticket_in: TripTicketCreate,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    return await create_ticket(trip_id, ticket_in, current_user, session)


@router.get(
    "/{trip_id}/tickets/{ticket_id}",
    response_model=TripTicketResponse,
    summary="Get single ticket",
)
async def get_single_ticket(
    trip_id: str,
    ticket_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    return await get_ticket(trip_id, ticket_id, current_user, session)


@router.put(
    "/{trip_id}/tickets/{ticket_id}",
    response_model=TripTicketResponse,
    summary="Update an existing ticket",
)
async def update_trip_ticket(
    trip_id: str,
    ticket_id: str,
    ticket_in: TripTicketUpdate,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    return await update_ticket(trip_id, ticket_id, ticket_in, current_user, session)


@router.post(
    "/{trip_id}/tickets/{ticket_id}/scan-update",
    response_model=TripTicketResponse,
    summary="Apply reviewed scan details and attach the source document",
)
async def update_ticket_from_scan(
    trip_id: str,
    ticket_id: str,
    ticket_in: TripTicketScanUpdate,
    current_user: Annotated[UserModel | None, Depends(get_optional_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
):
    return await apply_ticket_scan(trip_id, ticket_id, ticket_in, current_user, session)


@router.delete(
    "/{trip_id}/tickets/{ticket_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete ticket and associated attachment files",
)
async def delete_trip_ticket(
    trip_id: str,
    ticket_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    await delete_ticket(trip_id, ticket_id, current_user, session)
    return {"status": "success", "message": "Ticket deleted"}


@router.post(
    "/{trip_id}/tickets/sync",
    summary="Idempotently reconcile tickets with trip itinerary_data",
)
async def sync_tickets_from_itinerary(
    trip_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    trip, _ = await check_trip_access(
        trip_id, current_user, session, require_write=True
    )
    res = await sync_trip_tickets(trip, session)
    tickets = await list_tickets(trip_id, current_user, None, None, session)
    return {
        "status": "success",
        "created_count": res["created_count"],
        "updated_count": res["updated_count"],
        "has_drift": res["has_drift"],
        "tickets": tickets,
    }


@router.post(
    "/{trip_id}/tickets/scan",
    response_model=ScanResponse,
    summary="Scan document file or raw text to generate unpersisted ticket drafts",
)
async def scan_ticket(
    trip_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    file: Annotated[UploadFile | None, File()] = None,
    raw_text: str | None = Form(None),
    ticket_id: str | None = Form(None),
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    trip, _ = await check_trip_access(
        trip_id, current_user, session, require_write=True
    )
    if ticket_id is not None:
        await get_ticket_model(trip_id, ticket_id, current_user, session)

    content: bytes
    filename = "document.txt"
    mime_type = "text/plain"

    if file:
        content = await read_wallet_upload(file)
        filename = file.filename or "upload"
        mime_type = attachment_media_type(content)
    elif raw_text and raw_text.strip():
        content = raw_text.encode("utf-8")
        filename = "pasted_text.txt"
        mime_type = "text/plain"
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Must provide an uploaded file or raw text to scan",
        )

    await reject_duplicate_document(
        trip_id, current_user, content, session, ticket_id=ticket_id
    )

    # Resolve trip start year for Julian date resolution
    trip_year = 2026
    if trip.start_date:
        with suppress(ValueError, TypeError, IndexError):
            trip_year = int(trip.start_date[:4])

    try:
        settings = await SettingsService.get_domain_settings(session, "swarm")
        drafts, excerpt = await scan_travel_document(
            content,
            filename,
            trip_year,
            llm_session=session if settings["wallet_import_mode"] == "llm" else None,
        )
        ticket_suggestions = []
        if ticket_id is None and settings["wallet_import_mode"] == "llm":
            try:
                visible_tickets = await list_tickets(
                    trip_id, current_user, None, None, session
                )
                ticket_suggestions = await suggest_wallet_ticket_matches(
                    drafts, visible_tickets, session
                )
            except Exception:
                logger.exception("Could not generate advisory Wallet ticket matches")
    except ValueError as e:
        err_msg = str(e)
        if "maximum size limit" in err_msg:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=err_msg
            )
        if "Unsupported file format" in err_msg:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=err_msg
            )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=err_msg)
    except (
        PyPdfError,
        zipfile.BadZipFile,
        email.errors.MessageError,
        subprocess.SubprocessError,
        httpx.HTTPError,
        OpenAIError,
        AnthropicError,
        APIError,
        OSError,
        RuntimeError,
        TypeError,
        LookupError,
        AttributeError,
    ) as e:
        logger.error(f"Error scanning document: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to scan document: {e}",
        )

    # Stage upload in temp storage
    upload_id = await save_temp_upload(
        content, filename, mime_type, trip_id, current_user.id if current_user else None
    )

    return ScanResponse(
        drafts=drafts,
        upload_id=upload_id,
        raw_text_excerpt=excerpt,
        ticket_suggestions=ticket_suggestions,
    )


@router.post(
    "/{trip_id}/tickets/{ticket_id}/attachments",
    response_model=TripTicketAttachmentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload an attachment to an existing ticket",
)
async def upload_ticket_attachment(
    trip_id: str,
    ticket_id: str,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
):
    await get_ticket(trip_id, ticket_id, current_user, session, require_write=True)
    content = await read_wallet_upload(file)
    await reject_duplicate_document(
        trip_id, current_user, content, session, ticket_id=ticket_id
    )
    attachment = await save_ticket_attachment(
        ticket_id,
        content,
        file.filename or "upload",
        attachment_media_type(content),
        session,
    )
    return serialize_attachment(attachment)


@router.get(
    "/{trip_id}/tickets/{ticket_id}/attachments/{attachment_id}",
    summary="Download or stream an authenticated ticket attachment",
)
async def download_ticket_attachment(
    trip_id: str,
    ticket_id: str,
    attachment_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    file_path, filename, mime_type = await get_attachment_file(
        trip_id, ticket_id, attachment_id, current_user, session
    )

    response = FileResponse(
        path=str(file_path),
        filename=filename,
        media_type=mime_type,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return response


@router.delete(
    "/{trip_id}/tickets/{ticket_id}/attachments/{attachment_id}",
    summary="Delete an attachment from a ticket",
)
async def delete_ticket_attachment(
    trip_id: str,
    ticket_id: str,
    attachment_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    await delete_attachment(trip_id, ticket_id, attachment_id, current_user, session)
    return {"status": "success", "message": "Attachment deleted"}


@router.post(
    "/{trip_id}/documents/reconcile",
    summary="Batch-upload travel documents for parallel LangGraph reconciliation",
)
async def reconcile_trip_documents(
    trip_id: str,
    request: Request,
    files: Annotated[list[UploadFile], File(...)],
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    from app.core.access import TripAccessLevel, assert_trip_access
    from app.db.session import async_session
    from app.services.workflow_run_service import (
        WorkflowRunService,
        serialize_workflow_run,
    )
    from app.swarm.llm_gate import check_llm_agent_capability
    from app.swarm.reconciler.state import ReconcilerContext

    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    await assert_trip_access(current_user, trip_id, TripAccessLevel.EDITOR, session)

    if not files or len(files) > 10:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Upload between 1 and 10 documents per batch.",
        )

    docs_payload: list[dict[str, Any]] = []
    for f in files:
        content = await read_wallet_upload(f)
        fname = f.filename or "document"
        text_preview = ""
        try:
            text_preview = content.decode("utf-8", errors="ignore")
        except Exception:
            text_preview = ""
        docs_payload.append(
            {
                "filename": fname,
                "size": len(content),
                "text": text_preview[:16000],
            }
        )

    cap = await check_llm_agent_capability(session=session)
    if not cap.available:
        return {
            "mode": "deterministic_fallback",
            "reason": cap.reason,
            "documents": [
                {"filename": d["filename"], "size": d["size"]} for d in docs_payload
            ],
        }

    graph = getattr(request.app.state, "reconciler_graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document reconciler graph is not initialized.",
        )

    existing_rows = await list_tickets(trip_id, current_user, session)
    existing_dicts = [
        {
            "id": str(getattr(t, "id", "")),
            "confirmation_code": getattr(t, "confirmation_code", None),
        }
        for t in (existing_rows or [])
    ]

    run = await WorkflowRunService.create_run(
        session,
        trip_id=trip_id,
        user_id=current_user.id,
        workflow_type="reconciler",
        trigger_type="BATCH_UPLOAD",
        summary=f"Reconciling {len(docs_payload)} uploaded document(s)...",
    )
    cfg = {"configurable": {"thread_id": run.thread_id}}
    r_ctx = ReconcilerContext(session_factory=async_session, user=current_user)
    res = await graph.ainvoke(
        {
            "run_id": run.id,
            "trip_id": trip_id,
            "user_id": current_user.id,
            "documents": docs_payload,
            "existing_tickets": existing_dicts,
        },
        config=cfg,
        context=r_ctx,
    )
    diff = None
    if isinstance(res, dict) and res.get("__interrupt__"):
        diff = getattr(res["__interrupt__"][0], "value", None)
    updated = await WorkflowRunService.get_run_for_trip(session, run.id, trip_id)
    return {
        "mode": "langgraph_reconciler",
        "run": serialize_workflow_run(updated) if updated else {"id": run.id},
        "diff": diff,
    }


@router.post(
    "/{trip_id}/documents/reconcile/{run_id}/confirm",
    summary="Confirm or dismiss a paused batch document reconciliation diff",
)
async def confirm_reconciled_documents(
    trip_id: str,
    run_id: str,
    payload: dict[str, Any],
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[UserModel | None, Depends(get_optional_user)] = None,
):
    from langgraph.types import Command

    from app.core.access import TripAccessLevel, assert_trip_access
    from app.db.session import async_session
    from app.services.workflow_run_service import (
        WorkflowRunService,
        serialize_workflow_run,
    )
    from app.swarm.reconciler.state import ReconcilerContext

    if current_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    await assert_trip_access(current_user, trip_id, TripAccessLevel.EDITOR, session)

    run = await WorkflowRunService.get_run_for_trip(session, run_id, trip_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reconciler run not found for this trip.",
        )
    if run.status != "awaiting_approval":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Reconciler run is not awaiting approval (status={run.status}).",
        )

    graph = getattr(request.app.state, "reconciler_graph", None)
    if graph is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Document reconciler graph is not initialized.",
        )

    cfg = {"configurable": {"thread_id": run.thread_id}}
    r_ctx = ReconcilerContext(session_factory=async_session, user=current_user)
    resumed = await graph.ainvoke(
        Command(
            resume={
                "action": payload.get("action", "confirm"),
                "selected_item_ids": payload.get("selected_item_ids") or [],
            }
        ),
        config=cfg,
        context=r_ctx,
    )
    updated = await WorkflowRunService.get_run_for_trip(session, run_id, trip_id)
    return {
        "run": serialize_workflow_run(updated) if updated else {"id": run_id},
        "result": (resumed or {}).get("commit_result")
        if isinstance(resumed, dict)
        else None,
    }
