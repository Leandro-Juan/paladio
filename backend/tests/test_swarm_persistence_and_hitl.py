import os
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from app.db.models import TripGenerationJobModel, UserModel
from app.infrastructure.swarm.swarm_session_adapter import SwarmSessionAdapter
from app.infrastructure.swarm.swarm_session_manager import SwarmSessionManager
from app.services.trip_generation_manager import TripGenerationManager
from app.swarm.checkpoint import (
    delete_thread_checkpoints,
    normalize_postgres_checkpoint_url,
    swarm_persistence_lifespan,
)
from app.swarm.critic import CriticIssue, CriticIssueType
from app.swarm.graph import create_swarm
from app.swarm.nodes.guardrails import confirm_overlap_node, evaluate_guardrails_node
from app.swarm.state import SwarmContext, SwarmState
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from sqlalchemy import delete, select


def _future_constraints() -> dict:
    start_dt = datetime.now(timezone.utc).date() + timedelta(days=10)
    end_dt = start_dt + timedelta(days=2)
    return {
        "origin_city": "London",
        "destination_city": "Paris",
        "start_date": start_dt.isoformat(),
        "end_date": end_dt.isoformat(),
        "budget": 1000.0,
        "currency": "EUR",
        "meals": [
            {"meal_type": "LUNCH", "start_time": "12:30", "end_time": "14:00"},
            {"meal_type": "DINNER", "start_time": "19:30", "end_time": "21:30"},
        ],
    }


def _sample_booking_anchors() -> dict:
    from app.schemas.itinerary import BookingAnchors, FlightSegment, HotelAnchor

    start_dt = datetime.now(timezone.utc).date() + timedelta(days=10)
    end_dt = start_dt + timedelta(days=2)
    return BookingAnchors(
        outbound_flight=FlightSegment(
            origin_iata="LHR",
            destination_iata="CDG",
            departure_time=f"{start_dt.isoformat()} 09:00",
            flight_duration_minutes=75,
        ),
        return_flight=FlightSegment(
            origin_iata="CDG",
            destination_iata="LHR",
            departure_time=f"{end_dt.isoformat()} 18:00",
            flight_duration_minutes=75,
        ),
        hotel=HotelAnchor(
            name="Hotel Lutetia",
            city="Paris",
            check_in_date=start_dt.isoformat(),
            check_out_date=end_dt.isoformat(),
        ),
    ).model_dump(mode="json")


def test_normalize_postgres_checkpoint_url():
    assert (
        normalize_postgres_checkpoint_url(
            "postgresql+asyncpg://user:pw@db:5432/paladio"
        )
        == "postgresql://user:pw@db:5432/paladio"
    )
    assert (
        normalize_postgres_checkpoint_url(
            "postgresql+psycopg://user:pw@db:5432/paladio"
        )
        == "postgresql://user:pw@db:5432/paladio"
    )
    assert (
        normalize_postgres_checkpoint_url("postgresql://user:pw@db:5432/paladio")
        == "postgresql://user:pw@db:5432/paladio"
    )


@pytest.mark.asyncio
async def test_async_postgres_saver_persists_interrupt_across_graph_instances():
    """Interrupt saved on graph #1 resumes cleanly on a brand-new graph #2 and deletes cleanly."""
    pg_host = os.getenv("POSTGRES_HOST", "127.0.0.1")
    dsn = f"postgresql://postgres:postgres@{pg_host}:5432/paladio_test"
    thread_id = f"pg-persist-{uuid.uuid4().hex[:8]}"

    def _build_overlap_graph(checkpointer):
        async def stub_prompt(state: SwarmState) -> dict:
            return {"prompt_analysis": {"ok": True}}

        wf = StateGraph(SwarmState, context_schema=SwarmContext)
        wf.add_node("evaluate_guardrails", evaluate_guardrails_node)
        wf.add_node("confirm_overlap", confirm_overlap_node)
        wf.add_node("prompt_analyzer", stub_prompt)
        wf.add_edge(START, "evaluate_guardrails")
        wf.add_edge("prompt_analyzer", END)
        return wf.compile(checkpointer=checkpointer)

    async with swarm_persistence_lifespan(dsn) as (saver, _store, is_durable):
        if not is_durable:
            pytest.skip(f"PostgreSQL not reachable at {pg_host}:5432")

        cfg = {"configurable": {"thread_id": thread_id}}
        ctx = SwarmContext(
            user_id="pg-user-1",
            existing_trips=[
                {
                    "id": "existing-1",
                    "destination": "Rome",
                    "start_date": (
                        datetime.now(timezone.utc).date() + timedelta(days=9)
                    ).isoformat(),
                    "end_date": (
                        datetime.now(timezone.utc).date() + timedelta(days=12)
                    ).isoformat(),
                    "status": "active",
                }
            ],
        )

        # Graph instance #1 hits overlap interrupt and writes checkpoint to Postgres
        graph1 = _build_overlap_graph(saver)
        paused = await graph1.ainvoke(
            {"validated_itinerary": _future_constraints()}, config=cfg, context=ctx
        )
        assert "__interrupt__" in paused

        # Brand-new graph instance #2 resumes the persisted thread from Postgres
        graph2 = _build_overlap_graph(saver)
        resumed = await graph2.ainvoke(
            Command(resume={"approved": True, "proceed": True}),
            config=cfg,
            context=ctx,
        )
        assert resumed["guardrail_status"] == "PROCEED"
        assert resumed["prompt_analysis"] == {"ok": True}

        await delete_thread_checkpoints(saver, thread_id)
        after = await graph2.aget_state(cfg)
        assert not after.values


@pytest.mark.asyncio
async def test_reconcile_preserves_durable_awaiting_input_and_cleans_stale(db_session):
    uid = str(uuid.uuid4())
    db_session.add(
        UserModel(
            id=uid,
            username=f"rec_{uid[:6]}",
            email=f"rec_{uid[:6]}@example.com",
            hashed_password="x",
            is_active=True,
        )
    )
    await db_session.flush()
    running_id = str(uuid.uuid4())
    awaiting_live_id = str(uuid.uuid4())
    awaiting_missing_id = str(uuid.uuid4())
    for jid, status in (
        (running_id, "running"),
        (awaiting_live_id, "awaiting_input"),
        (awaiting_missing_id, "awaiting_input"),
    ):
        db_session.add(
            TripGenerationJobModel(
                id=jid,
                user_id=uid,
                thread_id=f"paladio_{jid}",
                destination="Tokyo",
                status=status,
                stage="VERIFYING_CONSTRAINTS"
                if status == "awaiting_input"
                else "SCRAPING_DYNAMIC_DATA",
                prompt="Trip",
                request_payload={},
                acknowledged=False,
            )
        )
    await db_session.commit()

    checkpointer = MagicMock()
    checkpointer.adelete_thread = AsyncMock()
    graph = MagicMock()

    async def fake_aget_state(config):
        tid = config["configurable"]["thread_id"]
        if tid == f"paladio_{awaiting_live_id}":
            return SimpleNamespace(next=("confirm_overlap",), tasks=(object(),))
        return SimpleNamespace(next=(), tasks=())

    graph.aget_state = AsyncMock(side_effect=fake_aget_state)
    fake_app = SimpleNamespace(
        state=SimpleNamespace(
            swarm_checkpointer=checkpointer,
            swarm_checkpointer_durable=True,
            graph=graph,
        )
    )
    manager = TripGenerationManager(fake_app)

    try:
        reconciled = await manager.reconcile_interrupted_jobs()
        assert reconciled >= 2

        rows = (
            (
                await db_session.execute(
                    select(TripGenerationJobModel).where(
                        TripGenerationJobModel.id.in_(
                            [running_id, awaiting_live_id, awaiting_missing_id]
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        by_id = {r.id: r for r in rows}
        assert by_id[running_id].status == "failed"
        assert by_id[awaiting_missing_id].status == "failed"
        assert by_id[awaiting_live_id].status == "awaiting_input"

        deleted_threads = [
            c.args[0] for c in checkpointer.adelete_thread.await_args_list
        ]
        assert f"paladio_{running_id}" in deleted_threads
        assert f"paladio_{awaiting_missing_id}" in deleted_threads
        assert f"paladio_{awaiting_live_id}" not in deleted_threads
    finally:
        await db_session.execute(
            delete(TripGenerationJobModel).where(TripGenerationJobModel.user_id == uid)
        )
        await db_session.execute(delete(UserModel).where(UserModel.id == uid))
        await db_session.commit()


@pytest.mark.asyncio
async def test_repair_approval_hitl_reject_and_approve():
    """With require_human_approval_on_repair=True and auto_verify=False, repair pauses at confirm_repair."""
    issue = CriticIssue(
        issue_type=CriticIssueType.DAY_OVERLOADED,
        day_index=0,
        severity=2.0,
        details="Day 1 has too many sights",
    )
    itin_v1 = {"days": [{"day": 1, "version": "v1", "itinerary": {"path": []}}]}
    itin_v2 = {"days": [{"day": 1, "version": "v2", "itinerary": {"path": []}}]}

    base_input = {
        "booking_anchors": _sample_booking_anchors(),
        "manual_constraints": {
            "budget": 1000.0,
            "currency": "EUR",
            "meals": [
                {"meal_type": "LUNCH", "start_time": "12:30", "end_time": "14:00"},
                {"meal_type": "DINNER", "start_time": "19:30", "end_time": "21:30"},
            ],
        },
    }

    async def fake_settings(domain):
        if domain == "swarm":
            return {"require_human_approval_on_repair": True, "critic_strictness": 0.75}
        return {}

    # Case 1: User declines repair -> keeps best_itinerary without re-running optimize
    graph_reject = create_swarm(checkpointer=MemorySaver())
    opt_reject = AsyncMock(return_value=itin_v1)
    cfg_reject = {"configurable": {"thread_id": "repair-hitl-reject"}}
    ctx = SwarmContext(
        user_id="u-hitl",
        engine=MagicMock(),
        travel_data_provider=MagicMock(),
        auto_verify=False,
    )

    with (
        patch(
            "app.swarm.nodes.guardrails._find_overlapping_trip",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.swarm.graph.FetchTravelContextUseCase.execute",
            new_callable=AsyncMock,
            return_value={"daily_pois_data": [[{"name": "A"}]]},
        ),
        patch(
            "app.swarm.graph.OptimizeDailyItineraryUseCase.execute",
            opt_reject,
        ),
        patch(
            "app.swarm.critic.evaluate_itinerary_quality",
            return_value=([issue], 300.0),
        ),
        patch(
            "app.swarm.repair.apply_repairs",
            return_value=([[{"name": "B"}]], True),
        ),
        patch(
            "app.services.settings_service.SettingsService.get_domain_settings_safe",
            side_effect=fake_settings,
        ),
    ):
        paused_v = await graph_reject.ainvoke(
            base_input, config=cfg_reject, context=ctx
        )
        assert paused_v["__interrupt__"][0].value["type"] == "VERIFICATION_REQUIRED"

        paused_r = await graph_reject.ainvoke(
            Command(resume={"approved": True}), config=cfg_reject, context=ctx
        )
        assert paused_r["__interrupt__"][0].value["type"] == "REPAIR_APPROVAL_REQUIRED"

        finished_reject = await graph_reject.ainvoke(
            Command(resume={"approved": False, "skip_repair": True}),
            config=cfg_reject,
            context=ctx,
        )

    assert opt_reject.await_count == 1
    assert finished_reject["final_itinerary"] == itin_v1

    # Case 2: User approves repair -> applies pending_repaired_pois and re-runs optimize
    graph_approve = create_swarm(checkpointer=MemorySaver())
    opt_approve = AsyncMock(side_effect=[itin_v1, itin_v2])
    critic_approve = MagicMock(side_effect=[([issue], 300.0), ([], 420.0)])
    cfg_approve = {"configurable": {"thread_id": "repair-hitl-approve"}}

    with (
        patch(
            "app.swarm.nodes.guardrails._find_overlapping_trip",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.swarm.graph.FetchTravelContextUseCase.execute",
            new_callable=AsyncMock,
            return_value={"daily_pois_data": [[{"name": "A"}]]},
        ),
        patch(
            "app.swarm.graph.OptimizeDailyItineraryUseCase.execute",
            opt_approve,
        ),
        patch("app.swarm.critic.evaluate_itinerary_quality", critic_approve),
        patch(
            "app.swarm.repair.apply_repairs",
            return_value=([[{"name": "B"}]], True),
        ),
        patch(
            "app.services.settings_service.SettingsService.get_domain_settings_safe",
            side_effect=fake_settings,
        ),
    ):
        await graph_approve.ainvoke(base_input, config=cfg_approve, context=ctx)
        paused_r2 = await graph_approve.ainvoke(
            Command(resume={"approved": True}), config=cfg_approve, context=ctx
        )
        assert paused_r2["__interrupt__"][0].value["type"] == "REPAIR_APPROVAL_REQUIRED"
        finished_approve = await graph_approve.ainvoke(
            Command(resume={"approved": True, "proceed": True}),
            config=cfg_approve,
            context=ctx,
        )

    assert opt_approve.await_count == 2
    assert finished_approve["best_objective_j"] == 420.0
    assert finished_approve["final_itinerary"] == itin_v2


@pytest.mark.asyncio
async def test_adapter_clean_resume_and_custom_stream_forwarding():
    mock_graph = AsyncMock()
    captured_stream_mode = None
    captured_input = None

    async def mock_astream(stream_input, *args, **kwargs):
        nonlocal captured_stream_mode, captured_input
        captured_input = stream_input
        captured_stream_mode = kwargs.get("stream_mode")
        yield (
            "custom",
            {
                "event": "SCRAPING_DYNAMIC_DATA",
                "status": "running",
                "data": "Scoring 42 candidate places...",
            },
        )
        yield (
            "updates",
            {"confirm_repair": {"final_itinerary": {"days": [{"day": 1}]}}},
        )

    mock_graph.astream = mock_astream
    adapter = SwarmSessionAdapter(
        graph=mock_graph,
        engine=MagicMock(),
        ml_model=MagicMock(),
        ml_params=MagicMock(),
        user_repo=MagicMock(),
        travel_data_provider=MagicMock(),
    )

    events = [
        ev
        async for ev in adapter.process_message(
            "resume", {"approved": False, "skip_repair": True}, "", "thread-resume-1"
        )
    ]
    event_names = [e["event"] for e in events]
    assert captured_stream_mode == ["updates", "custom"]
    assert isinstance(captured_input, Command)
    assert "STARTING_INFERENCE" not in event_names
    assert "PARSING_TICKETS" not in event_names
    assert events[0] == {
        "event": "SCRAPING_DYNAMIC_DATA",
        "status": "running",
        "data": "Scoring 42 candidate places...",
    }
    assert events[-1]["event"] == "DONE"
    assert any(
        e["event"] == "EVALUATING_ROUTES"
        and e["status"] == "completed"
        and e["data"] == {"days": [{"day": 1}]}
        for e in events
    )


@pytest.mark.asyncio
async def test_trip_generation_manager_uses_pooled_redis():
    pooled_client = AsyncMock()
    manager = TripGenerationManager(SimpleNamespace(state=SimpleNamespace()))

    with (
        patch(
            "app.core.redis.get_redis",
            new_callable=AsyncMock,
            return_value=pooled_client,
        ) as get_redis_mock,
        patch("redis.asyncio.from_url") as from_url_mock,
    ):
        await manager._publish_event({"event": "TRIP_JOB_PROGRESS", "user_id": "u1"})

    get_redis_mock.assert_awaited_once()
    pooled_client.publish.assert_awaited_once()
    from_url_mock.assert_not_called()


@pytest.mark.asyncio
async def test_swarm_session_manager_removed_dead_attach_action():
    adapter = MagicMock()
    adapter.graph.get_state = MagicMock()
    manager = SwarmSessionManager(adapter)

    events = [
        ev async for ev in manager.process_message("attach", {}, "", "thread-dead")
    ]
    assert events == []
    adapter.graph.get_state.assert_not_called()
