from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.domain.schemas.itinerary_document import (
    DayItinerary,
    DayPlan,
    ItineraryDocument,
    Stop,
)
from app.mcp.tools import engine as engine_tools


def _user_context():
    return SimpleNamespace(
        user=SimpleNamespace(id="user_1"),
        session=AsyncMock(),
        check_access=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_explain_schedule_reads_canonical_stop_poi_names(monkeypatch):
    """explain_schedule must read names from stop.poi['name'] on canonical Stop models."""
    stop_1 = Stop(stop_id="stop_1", poi={"name": "Prado Museum"})
    stop_2 = Stop(
        stop_id="stop_2",
        poi={"name": "Retiro Park"},
        scheduled_start="11:00",
        scheduled_end="12:30",
        duration=90,
        transit_from_previous={"duration_minutes": 12, "mode": "walking"},
    )
    stop_3 = Stop(stop_id="stop_3", poi={"name": "Puerta de Alcala"})
    doc = ItineraryDocument(
        days=[
            DayPlan(
                day=1,
                itinerary=DayItinerary(path=[stop_1, stop_2, stop_3]),
            )
        ]
    )

    monkeypatch.setattr(
        engine_tools,
        "get_user_context",
        AsyncMock(return_value=_user_context()),
    )
    monkeypatch.setattr(
        engine_tools.TripService,
        "get_trip",
        AsyncMock(return_value=SimpleNamespace(id="trip_1", revision=3)),
    )
    monkeypatch.setattr(
        engine_tools.TripService,
        "get_document",
        lambda _trip: doc,
    )
    monkeypatch.setattr(engine_tools, "log_agent_action", AsyncMock())

    result = await engine_tools.explain_schedule(trip_id="trip_1", stop_id="stop_2")

    assert result.ok is True
    assert result.data["name"] == "Retiro Park"
    assert "Preceded by 'Prado Museum' (12.0 min walking)." in result.summary
    assert "Followed by 'Puerta de Alcala'." in result.summary
