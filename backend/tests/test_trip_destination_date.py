from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from app.agent.prompts import build_trip_digest
from app.application.trip_editing.expense_service import ExpenseService
from app.utils.timezone_utils import resolve_trip_today


def _mock_airport_service(
    tz_by_iata: dict[str, str] | None = None, city_tz: str | None = None
):
    svc = MagicMock()

    def _get_tz(iata):
        key = (tz_by_iata or {}).get(iata, "UTC")
        return ZoneInfo(key)

    svc.get_timezone_from_iata.side_effect = _get_tz
    if city_tz:
        svc.get_airports_for_city.return_value = [SimpleNamespace(timezone=city_tz)]
    else:
        svc.get_airports_for_city.return_value = []
    return svc


def test_resolve_trip_today_uses_destination_date_once_trip_started():
    trip = SimpleNamespace(
        destination="Tokyo",
        start_date="2026-05-02",
        itinerary_data={"travel_constraints": {"destination_iata": "HND"}},
    )
    now_utc = datetime(2026, 5, 1, 20, 30, tzinfo=timezone.utc)
    with patch(
        "app.utils.timezone_utils.get_airport_service",
        return_value=_mock_airport_service({"HND": "Asia/Tokyo"}),
    ):
        assert resolve_trip_today(trip, now_utc=now_utc) == (
            "2026-05-02",
            "Asia/Tokyo",
        )


def test_resolve_trip_today_falls_back_to_utc_before_trip_starts():
    trip = SimpleNamespace(
        destination="Tokyo",
        start_date="2026-05-05",
        itinerary_data={"travel_constraints": {"destination_iata": "HND"}},
    )
    now_utc = datetime(2026, 5, 1, 20, 30, tzinfo=timezone.utc)
    with patch(
        "app.utils.timezone_utils.get_airport_service",
        return_value=_mock_airport_service({"HND": "Asia/Tokyo"}),
    ):
        assert resolve_trip_today(trip, now_utc=now_utc) == ("2026-05-01", "UTC")


def test_resolve_trip_today_falls_back_to_utc_when_timezone_unknown():
    trip = SimpleNamespace(
        destination="Atlantis",
        start_date="2026-05-01",
        itinerary_data={},
    )
    now_utc = datetime(2026, 5, 1, 20, 30, tzinfo=timezone.utc)
    with patch(
        "app.utils.timezone_utils.get_airport_service",
        return_value=_mock_airport_service(),
    ):
        assert resolve_trip_today(trip, now_utc=now_utc) == ("2026-05-01", "UTC")


def test_build_trip_digest_includes_current_destination_date():
    trip = SimpleNamespace(
        id="trip-tokyo",
        title="Tokyo Trip",
        destination="Tokyo",
        start_date="2026-05-02",
        end_date="2026-05-09",
        revision=2,
        itinerary_data={"travel_constraints": {"destination_iata": "HND"}},
    )
    doc = SimpleNamespace(days=[], travel_constraints={})
    with patch(
        "app.agent.prompts.resolve_trip_today",
        return_value=("2026-05-02", "Asia/Tokyo"),
    ):
        digest = build_trip_digest(doc=doc, trip=trip)

    assert "Current date: 2026-05-02 (Asia/Tokyo)" in digest


@pytest.mark.asyncio
async def test_create_expense_uses_destination_date_when_omitted_and_preserves_explicit():
    trip = SimpleNamespace(
        id="trip-tokyo",
        destination="Tokyo",
        start_date="2026-05-02",
        itinerary_data={"travel_constraints": {"destination_iata": "HND"}},
    )
    payer = SimpleNamespace(id="p1", name="Alex")
    added: list = []

    def _make_session():
        session = AsyncMock()
        p_result = MagicMock()
        p_result.scalar_one_or_none.return_value = payer
        all_result = MagicMock()
        all_result.scalars.return_value.all.return_value = [payer]
        session.execute.side_effect = [p_result, all_result]
        session.add = MagicMock(side_effect=lambda obj: added.append(obj))
        session.commit = AsyncMock()
        session.refresh = AsyncMock()
        return session

    with (
        patch(
            "app.application.trip_editing.expense_service.assert_trip_access",
            AsyncMock(return_value=trip),
        ),
        patch(
            "app.application.trip_editing.expense_service.resolve_trip_today",
            return_value=("2026-05-02", "Asia/Tokyo"),
        ),
    ):
        await ExpenseService.add_expense(
            trip_id="trip-tokyo",
            user=SimpleNamespace(id="u1"),
            session=_make_session(),
            amount=1200.0,
            description="Lunch",
            payer_id="p1",
            currency="JPY",
            expense_date=None,
        )
        await ExpenseService.add_expense(
            trip_id="trip-tokyo",
            user=SimpleNamespace(id="u1"),
            session=_make_session(),
            amount=1500.0,
            description="Dinner",
            payer_id="p1",
            currency="JPY",
            expense_date="2026-05-01",
        )

    assert added[0].expense_date == "2026-05-02"
    assert added[1].expense_date == "2026-05-01"
