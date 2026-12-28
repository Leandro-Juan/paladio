from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from app.mcp.tools.transit import get_transit_pass_advice
from app.services.transit_fare_service import (
    CityTransitFare,
    TransitFareService,
    TransitRecommendation,
)


def _make_fare() -> CityTransitFare:
    return CityTransitFare(
        city="Tokyo",
        single_fare=2.0,
        pass_24h_price=6.0,
        pass_24h_name="Tokyo 24h Ticket",
        pass_24h_includes_airport=False,
        currency="EUR",
    )


def _make_user_ctx(session: AsyncMock):
    u_ctx = MagicMock()
    u_ctx.user = SimpleNamespace(id="u1")
    u_ctx.session = session
    u_ctx.check_access = AsyncMock()
    return u_ctx


@pytest.mark.asyncio
async def test_get_transit_pass_advice_calls_service_with_valid_signature():
    trip = SimpleNamespace(id="trip-1", destination="Tokyo", revision=3)
    doc = MagicMock()
    doc.to_dict.return_value = {
        "days": [
            {
                "day": 1,
                "itinerary": {
                    "path": [
                        {"poi": {"name": "Hotel", "category": "HOTEL"}},
                        {
                            "poi": {"name": "Museum", "category": "MUSEUM"},
                            "transit_from_previous": {
                                "cost_eur": 3.5,
                                "airport_surcharge_eur": 0.0,
                            },
                        },
                        {
                            "poi": {"name": "Tower", "category": "LANDMARK"},
                            "transit_from_previous": {
                                "cost_eur": 4.0,
                                "airport_surcharge_eur": 0.0,
                            },
                        },
                    ]
                },
            },
            {
                "day": 2,
                "itinerary": {
                    "path": [
                        {"poi": {"name": "Narita", "category": "AIRPORT"}},
                        {
                            "poi": {"name": "Station", "category": "TRANSIT"},
                            "transit_from_previous": {
                                "cost_eur": 2.0,
                                "airport_surcharge_eur": 5.0,
                            },
                        },
                    ]
                },
            },
        ]
    }
    session = AsyncMock()
    fare = _make_fare()

    with (
        patch(
            "app.mcp.tools.transit.get_user_context",
            AsyncMock(return_value=_make_user_ctx(session)),
        ),
        patch(
            "app.mcp.tools.transit.TripService.get_trip",
            AsyncMock(return_value=trip),
        ),
        patch(
            "app.mcp.tools.transit.TripService.get_document",
            return_value=doc,
        ),
        patch(
            "app.mcp.tools.transit.TransitFareService.get_city_transit_fare_async",
            AsyncMock(return_value=fare),
        ),
        patch.object(
            TransitFareService,
            "evaluate_daily_transit_savings",
            autospec=True,
            wraps=TransitFareService.evaluate_daily_transit_savings,
        ) as mock_eval,
        patch("app.mcp.tools.transit.log_agent_action", AsyncMock()),
    ):
        result = await get_transit_pass_advice("trip-1")

    assert result.ok is True
    assert mock_eval.call_count == 2
    first_call = mock_eval.call_args_list[0].kwargs
    assert first_call["city"] == "Tokyo"
    assert first_call["leg_costs"] == [3.5, 4.0]
    assert first_call["has_airport_leg"] is False
    assert first_call["fare"] is fare

    second_call = mock_eval.call_args_list[1].kwargs
    assert second_call["leg_costs"] == [2.0]
    assert second_call["has_airport_leg"] is True

    assert "day(s) 1" in result.summary
    assert len(result.data["daily_analysis"]) == 2
    assert result.data["daily_analysis"][0]["type"] == "24H_PASS_RECOMMENDED"
    assert result.data["daily_analysis"][1]["type"] == "SINGLE_TICKETS_OPTIMAL"


@pytest.mark.asyncio
async def test_get_transit_pass_advice_handles_empty_itinerary():
    trip = SimpleNamespace(id="trip-empty", destination="Tokyo", revision=1)
    doc = MagicMock()
    doc.to_dict.return_value = {"days": []}
    session = AsyncMock()
    fare = _make_fare()

    with (
        patch(
            "app.mcp.tools.transit.get_user_context",
            AsyncMock(return_value=_make_user_ctx(session)),
        ),
        patch(
            "app.mcp.tools.transit.TripService.get_trip",
            AsyncMock(return_value=trip),
        ),
        patch(
            "app.mcp.tools.transit.TripService.get_document",
            return_value=doc,
        ),
        patch(
            "app.mcp.tools.transit.TransitFareService.get_city_transit_fare_async",
            AsyncMock(return_value=fare),
        ),
        patch.object(
            TransitFareService,
            "evaluate_daily_transit_savings",
            autospec=True,
            return_value=TransitRecommendation(
                type="SINGLE_TICKETS_OPTIMAL",
                single_tickets_total_eur=0.0,
                pass_name=fare.pass_24h_name,
                pass_price_eur=fare.pass_24h_price,
                savings_eur=0.0,
                includes_airport=False,
                message="Individual single tickets (0.00 EUR) are more cost-effective than a day pass.",
            ),
        ) as mock_eval,
        patch("app.mcp.tools.transit.log_agent_action", AsyncMock()),
    ):
        result = await get_transit_pass_advice("trip-empty")

    assert result.ok is True
    assert mock_eval.call_count == 1
    assert mock_eval.call_args.kwargs["leg_costs"] == []
    assert result.data["daily_analysis"] == []
    assert result.data["analysis"]["type"] == "SINGLE_TICKETS_OPTIMAL"
