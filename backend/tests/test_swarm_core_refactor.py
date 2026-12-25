import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from app.schemas.itinerary import (
    BookingAnchors,
    FlightSegment,
    HotelAnchor,
    TravelConstraints,
)
from app.swarm.critic import CriticIssue, CriticIssueType
from app.swarm.graph import IO_RETRY_POLICY, _is_transient_error, create_swarm
from app.swarm.nodes.guardrails import confirm_overlap_node, evaluate_guardrails_node
from app.swarm.state import SwarmContext, SwarmState
from app.use_cases.fetch_travel_context import FetchTravelContextUseCase
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from sqlalchemy.exc import OperationalError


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


@pytest.mark.asyncio
async def test_state_and_context_boundary_isolation():
    """SwarmOutput hides internal scratchpad, prompt survives ingress, taste_profile is not duplicated, and SwarmContext stays out of checkpoints."""
    graph = create_swarm(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "ctx-isolation"}}
    ctx = SwarmContext(
        user_id="user-boundary-1",
        engine=MagicMock(),
        travel_data_provider=MagicMock(),
        auto_verify=True,
        test_mode=True,
        test_data={"pois": []},
        existing_trips=[],
        force_ticket_parse=True,
    )

    state_input = {
        "prompt": "Explore museums and quiet parks in Paris",
        "booking_anchors": _sample_booking_anchors(),
        "manual_constraints": {
            "budget": 1200.0,
            "currency": "EUR",
            "meals": [
                {"meal_type": "LUNCH", "start_time": "12:30", "end_time": "14:00"},
                {"meal_type": "DINNER", "start_time": "19:30", "end_time": "21:30"},
            ],
        },
        "taste_profile": {
            "version": 3,
            "active_profile_count": 1,
            "embedding": [0.1] * 768,
            "tag_affinities": {"art_culture": 0.85},
        },
    }

    with (
        patch(
            "app.swarm.nodes.guardrails._find_overlapping_trip",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.swarm.graph.FetchTravelContextUseCase.execute",
            new_callable=AsyncMock,
            return_value={"daily_pois_data": [[], [], []]},
        ),
        patch(
            "app.swarm.graph.OptimizeDailyItineraryUseCase.execute",
            new_callable=AsyncMock,
            return_value={"days": [{"day": 1, "itinerary": {"path": []}}]},
        ),
    ):
        output = await graph.ainvoke(state_input, config=config, context=ctx)

    for hidden_key in (
        "daily_pois_data",
        "overlapping_trip",
        "best_itinerary",
        "requires_human_approval",
        "error_count",
    ):
        assert hidden_key not in output

    assert output["validated_itinerary"]["prompt"] == (
        "Explore museums and quiet parks in Paris"
    )
    assert output["validated_itinerary"]["taste_profile"]["version"] == 3

    saved_values = graph.get_state(config).values
    assert saved_values["taste_profile"] is None
    for ctx_key in (
        "engine",
        "travel_data_provider",
        "ml_scorer",
        "user_id",
        "auto_verify",
        "test_mode",
        "test_data",
        "existing_trips",
        "force_ticket_parse",
    ):
        assert ctx_key not in saved_values


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "resume_payload,expected_status,expected_next",
    [
        ({"approved": False, "abort": True}, "ABORT", END),
        ({"approved": True, "proceed": True}, "PROCEED", "prompt_analyzer"),
    ],
)
async def test_guardrails_confirm_overlap_does_not_replay_db_query(
    resume_payload, expected_status, expected_next
):
    """Deleting/mutating the overlapping trip while paused must not re-run _find_overlapping_trip or skip abort/proceed."""
    overlap_calls = 0
    overlap_exists = True

    async def fake_find_overlap(*args, **kwargs):
        nonlocal overlap_calls
        overlap_calls += 1
        if overlap_exists:
            return {
                "id": "trip-existing",
                "destination": "Rome",
                "start_date": "2027-01-01",
                "end_date": "2027-01-05",
            }
        return None

    reached_prompt = False

    async def stub_prompt(state: SwarmState) -> dict:
        nonlocal reached_prompt
        reached_prompt = True
        return {}

    wf = StateGraph(SwarmState, context_schema=SwarmContext)
    wf.add_node("evaluate_guardrails", evaluate_guardrails_node)
    wf.add_node("confirm_overlap", confirm_overlap_node)
    wf.add_node("prompt_analyzer", stub_prompt)
    wf.add_edge(START, "evaluate_guardrails")
    wf.add_edge("prompt_analyzer", END)
    compiled = wf.compile(checkpointer=MemorySaver())

    cfg = {"configurable": {"thread_id": f"overlap-{expected_status}"}}
    ctx = SwarmContext(user_id="user-overlap-1")

    with patch(
        "app.swarm.nodes.guardrails._find_overlapping_trip",
        side_effect=fake_find_overlap,
    ):
        paused = await compiled.ainvoke(
            {"validated_itinerary": _future_constraints()}, config=cfg, context=ctx
        )
        assert "__interrupt__" in paused
        assert overlap_calls == 1

        # Simulate overlapping trip being deleted while user is deciding
        overlap_exists = False

        resumed = await compiled.ainvoke(
            Command(resume=resume_payload), config=cfg, context=ctx
        )

    assert overlap_calls == 1
    assert resumed["guardrail_status"] == expected_status
    if expected_next == "prompt_analyzer":
        assert reached_prompt is True
    else:
        assert reached_prompt is False


@pytest.mark.asyncio
async def test_critic_repair_short_circuits_when_unmodified():
    """When apply_repairs returns modified=False, planner_optimize runs exactly once and the graph exits to END."""
    graph = create_swarm(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "repair-short-circuit"}}
    ctx = SwarmContext(
        user_id="u-repair",
        engine=MagicMock(),
        travel_data_provider=MagicMock(),
        auto_verify=True,
    )

    sample_issue = CriticIssue(
        issue_type=CriticIssueType.DAY_OVERLOADED,
        day_index=0,
        severity=2.0,
        details="Too many sights",
    )
    optimize_mock = AsyncMock(
        return_value={"days": [{"day": 1, "itinerary": {"path": []}}]}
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
            return_value={"daily_pois_data": [[]]},
        ),
        patch(
            "app.swarm.graph.OptimizeDailyItineraryUseCase.execute",
            optimize_mock,
        ),
        patch(
            "app.swarm.critic.evaluate_itinerary_quality",
            return_value=([sample_issue], 350.0),
        ),
        patch(
            "app.swarm.repair.apply_repairs",
            return_value=([[]], False),
        ),
    ):
        output = await graph.ainvoke(
            {
                "booking_anchors": _sample_booking_anchors(),
                "manual_constraints": {
                    "budget": 1000.0,
                    "currency": "EUR",
                    "meals": [
                        {
                            "meal_type": "LUNCH",
                            "start_time": "12:30",
                            "end_time": "14:00",
                        },
                        {
                            "meal_type": "DINNER",
                            "start_time": "19:30",
                            "end_time": "21:30",
                        },
                    ],
                },
            },
            config=config,
            context=ctx,
        )

    assert optimize_mock.await_count == 1
    assert output["refinement_iteration"] == 1
    assert output["best_objective_j"] == 350.0
    assert output["final_itinerary"] == {
        "days": [{"day": 1, "itinerary": {"path": []}}]
    }


@pytest.mark.asyncio
async def test_critic_restores_best_itinerary_on_score_regression():
    """If iteration 2 scores worse than iteration 1 (400 -> 320), final_itinerary restores iteration 1."""
    graph = create_swarm(checkpointer=MemorySaver())
    config = {"configurable": {"thread_id": "critic-regression"}}
    ctx = SwarmContext(
        user_id="u-regress",
        engine=MagicMock(),
        travel_data_provider=MagicMock(),
        auto_verify=True,
    )

    itin_v1 = {"days": [{"day": 1, "version": "best_v1", "itinerary": {"path": []}}]}
    itin_v2 = {"days": [{"day": 1, "version": "worse_v2", "itinerary": {"path": []}}]}
    issue = CriticIssue(
        issue_type=CriticIssueType.DAY_OVERLOADED,
        day_index=0,
        severity=1.0,
        details="Minor overload",
    )

    optimize_mock = AsyncMock(side_effect=[itin_v1, itin_v2])
    critic_mock = MagicMock(side_effect=[([issue], 400.0), ([], 320.0)])

    with (
        patch(
            "app.swarm.nodes.guardrails._find_overlapping_trip",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch(
            "app.swarm.graph.FetchTravelContextUseCase.execute",
            new_callable=AsyncMock,
            return_value={"daily_pois_data": [[]]},
        ),
        patch(
            "app.swarm.graph.OptimizeDailyItineraryUseCase.execute",
            optimize_mock,
        ),
        patch("app.swarm.critic.evaluate_itinerary_quality", critic_mock),
        patch("app.swarm.repair.apply_repairs", return_value=([[{"name": "X"}]], True)),
    ):
        output = await graph.ainvoke(
            {
                "booking_anchors": _sample_booking_anchors(),
                "manual_constraints": {
                    "budget": 1000.0,
                    "currency": "EUR",
                    "meals": [
                        {
                            "meal_type": "LUNCH",
                            "start_time": "12:30",
                            "end_time": "14:00",
                        },
                        {
                            "meal_type": "DINNER",
                            "start_time": "19:30",
                            "end_time": "21:30",
                        },
                    ],
                },
            },
            config=config,
            context=ctx,
        )

    assert optimize_mock.await_count == 2
    assert output["best_objective_j"] == 400.0
    assert output["current_objective_j"] == 320.0
    assert output["final_itinerary"] == itin_v1


@pytest.mark.asyncio
async def test_fetch_travel_context_runs_independent_io_concurrently():
    """All 4 independent I/O calls overlap via asyncio.gather, and best-effort failures do not abort required fetches."""
    arrived = 0
    all_arrived = asyncio.Event()

    async def arrive_and_wait():
        nonlocal arrived
        arrived += 1
        if arrived == 4:
            all_arrived.set()
        await asyncio.wait_for(all_arrived.wait(), timeout=2.0)

    provider = MagicMock()

    async def fake_pois(city, mandatory):
        await arrive_and_wait()
        return [
            {
                "id": "p1",
                "name": "Louvre",
                "city": city,
                "category": "MUSEUM",
                "location": {"latitude": 48.8606, "longitude": 2.3376},
                "financials": {"estimated_cost": 17.0},
                "schedule": {"recommended_duration_minutes": 90},
            }
        ]

    async def fake_restaurants(city, preferred_cuisines=None, target_frequency=1):
        await arrive_and_wait()
        return [
            {
                "id": "r1",
                "name": "Cafe Flore",
                "city": city,
                "category": "RESTAURANT",
                "location": {"latitude": 48.8540, "longitude": 2.3326},
                "financials": {"estimated_cost": 25.0},
                "schedule": {"recommended_duration_minutes": 60},
            }
        ]

    provider.get_pois = AsyncMock(side_effect=fake_pois)
    provider.get_restaurants = AsyncMock(side_effect=fake_restaurants)

    uc = FetchTravelContextUseCase(data_provider=provider, ml_scorer=None)

    async def fake_prewarm_service(city):
        await arrive_and_wait()
        raise TimeoutError("transit fare cache timed out")

    async def fake_geocode(hotel_anchor, city):
        await arrive_and_wait()
        return None

    uc._geocode_hotel_if_needed = AsyncMock(side_effect=fake_geocode)

    start_dt = datetime.now(timezone.utc).date() + timedelta(days=10)
    constraints = TravelConstraints(
        origin_city="London",
        destination_city="Paris",
        budget=1000.0,
        currency="EUR",
        start_date=start_dt,
        end_date=start_dt + timedelta(days=1),
        booking_anchors=BookingAnchors(**_sample_booking_anchors()),
        meals=[
            {"meal_type": "LUNCH", "start_time": "12:30", "end_time": "14:00"},
            {"meal_type": "DINNER", "start_time": "19:30", "end_time": "21:30"},
        ],
    )

    with patch(
        "app.services.transit_fare_service.TransitFareService.prewarm_city_fare",
        new_callable=AsyncMock,
        side_effect=fake_prewarm_service,
    ):
        result = await uc.execute(constraints)
    assert arrived == 4
    assert len(result["daily_pois_data"]) == 2


def test_is_transient_error_predicate():
    assert _is_transient_error(TimeoutError("boom")) is True
    assert _is_transient_error(ConnectionError("reset")) is True
    assert (
        _is_transient_error(OperationalError("SELECT 1", {}, Exception("down"))) is True
    )
    assert _is_transient_error(ValueError("bad input")) is False
    assert _is_transient_error(RuntimeError("domain error")) is False


@pytest.mark.asyncio
async def test_retry_policy_retries_transient_errors_and_fails_fast_on_permanent():
    """Transient TimeoutError retries and succeeds on attempt 3; permanent ValueError fails on attempt 1."""
    graph = create_swarm(checkpointer=MemorySaver())
    assert IO_RETRY_POLICY.max_attempts == 3

    attempts_transient = 0

    async def flaky_fetch(self, constraints, test_data=None, user_id="default_user"):
        nonlocal attempts_transient
        attempts_transient += 1
        if attempts_transient < 3:
            raise TimeoutError(f"transient timeout #{attempts_transient}")
        return {"daily_pois_data": [[]]}

    ctx = SwarmContext(
        user_id="u-retry",
        engine=MagicMock(),
        travel_data_provider=MagicMock(),
        auto_verify=True,
    )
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

    with (
        patch(
            "app.swarm.nodes.guardrails._find_overlapping_trip",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch.object(FetchTravelContextUseCase, "execute", flaky_fetch),
        patch(
            "app.swarm.graph.OptimizeDailyItineraryUseCase.execute",
            new_callable=AsyncMock,
            return_value={"days": [{"day": 1, "itinerary": {"path": []}}]},
        ),
    ):
        res = await graph.ainvoke(
            base_input,
            config={"configurable": {"thread_id": "retry-transient"}},
            context=ctx,
        )

    assert attempts_transient == 3
    assert res["final_itinerary"] is not None

    attempts_permanent = 0

    async def permanent_fetch(
        self, constraints, test_data=None, user_id="default_user"
    ):
        nonlocal attempts_permanent
        attempts_permanent += 1
        raise ValueError("invalid constraints")

    with (
        patch(
            "app.swarm.nodes.guardrails._find_overlapping_trip",
            new_callable=AsyncMock,
            return_value=None,
        ),
        patch.object(FetchTravelContextUseCase, "execute", permanent_fetch),
        pytest.raises(ValueError, match="invalid constraints"),
    ):
        await graph.ainvoke(
            base_input,
            config={"configurable": {"thread_id": "retry-permanent"}},
            context=ctx,
        )

    assert attempts_permanent == 1
