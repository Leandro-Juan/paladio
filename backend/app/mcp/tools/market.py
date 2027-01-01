"""Market, weather, and external context MCP tools."""

from datetime import date, datetime, timezone
from typing import Any

from mcp.server.fastmcp import Context
from sqlalchemy import desc, select

from app.api.pois import search_pois as api_search_pois
from app.api.weather import get_weather_forecast as api_get_weather
from app.application.trip_editing.recompute import RecomputeService
from app.application.trip_editing.schemas import Change, ChangeSet
from app.application.trip_editing.trip_service import TripService
from app.core.access import TripAccessLevel
from app.db.models import (
    DealWatchAlertModel,
    MarketPriceTickModel,
    RouteBaselineModel,
)
from app.engine.market.baselines import resolve_route_baseline_quantiles
from app.mcp.audit import log_agent_action
from app.mcp.context import get_user_context
from app.mcp.proposals import create_proposal
from app.mcp.schemas import ToolResult
from app.mcp.tools.pois import _extract_poi_items


async def get_weather_forecast(
    trip_id: str,
    ctx: Context | None = None,
) -> ToolResult:
    """Retrieves live multi-day weather forecast and environmental telemetry for the trip destination."""
    u_ctx = await get_user_context(ctx)
    await u_ctx.check_access(trip_id, TripAccessLevel.VIEWER)

    trip = await TripService.get_trip(trip_id, u_ctx.user, u_ctx.session)

    try:
        forecast = await api_get_weather(
            city=trip.destination,
            start_date=str(trip.start_date) if trip.start_date else None,
            end_date=str(trip.end_date) if trip.end_date else None,
        )
        data = (
            forecast.model_dump() if hasattr(forecast, "model_dump") else dict(forecast)
        )
    except Exception as exc:
        return ToolResult(
            ok=False,
            summary=f"Could not retrieve weather forecast for {trip.destination}",
            error=str(exc),
        )

    await log_agent_action(
        session=u_ctx.session,
        tool="get_weather_forecast",
        outcome="success",
        user_id=u_ctx.user.id if u_ctx.user else None,
        trip_id=trip_id,
        args={"trip_id": trip_id, "city": trip.destination},
        revision=trip.revision,
    )

    days_f = data.get("days", [])
    return ToolResult(
        ok=True,
        summary=f"Retrieved weather forecast for {trip.destination} ({len(days_f)} days).",
        data=data,
    )


async def suggest_weather_swaps(
    trip_id: str,
    day: int,
    ctx: Context | None = None,
) -> ToolResult:
    """Suggests indoor alternatives (museums, indoor markets, art galleries) for a rainy or stormy day."""
    u_ctx = await get_user_context(ctx)
    await u_ctx.check_access(trip_id, TripAccessLevel.VIEWER)

    trip = await TripService.get_trip(trip_id, u_ctx.user, u_ctx.session)

    # Search indoor POIs (museums, galleries, indoor markets)
    indoor_res = await api_search_pois(
        city=trip.destination,
        query="indoor museum gallery",
        category="museum",
        day=day,
        limit=10,
        session=u_ctx.session,
        current_user=u_ctx.user,
    )
    raw_items = _extract_poi_items(indoor_res)

    items = [
        {
            "poi_id": it.get("poi_id") or it.get("id"),
            "name": it.get("name"),
            "category": it.get("category"),
            "score": it.get("score"),
            "indoor": True,
        }
        for it in raw_items
    ]

    await log_agent_action(
        session=u_ctx.session,
        tool="suggest_weather_swaps",
        outcome="success",
        user_id=u_ctx.user.id if u_ctx.user else None,
        trip_id=trip_id,
        args={"trip_id": trip_id, "day": day},
        revision=trip.revision,
    )

    return ToolResult(
        ok=True,
        summary=f"Found {len(items)} indoor alternative(s) for Day {day}.",
        data={"day": day, "indoor_alternatives": items},
    )


def _parse_trip_depart_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _rate_price(
    latest: float | None, p10: float | None, p25: float | None, p75: float | None
) -> str | None:
    if latest is None or p10 is None or p25 is None or p75 is None:
        return None
    if latest <= p10:
        return "great"
    if latest <= p25:
        return "good"
    if latest <= p75:
        return "fair"
    return "high"


async def get_route_price_history(
    trip_id: str,
    corridor: str | None = None,
    ctx: Context | None = None,
) -> ToolResult:
    """Retrieves monitored flight or transit corridor price statistics from PostgreSQL/TimescaleDB."""
    u_ctx = await get_user_context(ctx)
    await u_ctx.check_access(trip_id, TripAccessLevel.VIEWER)

    trip = await TripService.get_trip(trip_id, u_ctx.user, u_ctx.session)

    origin_token: str | None = None
    dest_tokens: list[str] = []

    if corridor and corridor.strip():
        raw_corridor = corridor.strip()
        if "-" in raw_corridor:
            parts = [p.strip().upper() for p in raw_corridor.split("-", 1) if p.strip()]
            if len(parts) == 2:
                origin_token, dest_tok = parts
                dest_tokens.append(dest_tok)
        else:
            dest_tokens.append(raw_corridor.upper())

    itin = trip.itinerary_data if isinstance(trip.itinerary_data, dict) else {}
    outbound = (
        itin.get("outbound_flight")
        if isinstance(itin.get("outbound_flight"), dict)
        else {}
    )
    if not origin_token and outbound.get("origin_iata"):
        origin_token = str(outbound["origin_iata"]).strip().upper() or None
    if outbound.get("destination_iata"):
        flight_dest = str(outbound["destination_iata"]).strip().upper()
        if flight_dest and flight_dest not in dest_tokens:
            dest_tokens.append(flight_dest)
    if trip.destination:
        dest_raw = trip.destination.strip()
        for candidate in (dest_raw, dest_raw.upper(), dest_raw.lower()):
            if candidate and candidate not in dest_tokens:
                dest_tokens.append(candidate)

    # Find a matching active deal watch alert (prefer current user's alert first)
    alert_stmt = select(DealWatchAlertModel).where(
        DealWatchAlertModel.is_active.is_(True)
    )
    if origin_token:
        alert_stmt = alert_stmt.where(DealWatchAlertModel.origin_iata == origin_token)
    alerts = list((await u_ctx.session.execute(alert_stmt)).scalars().all())
    if u_ctx.user:
        alerts.sort(key=lambda a: 0 if a.user_id == u_ctx.user.id else 1)

    lower_tokens = {t.lower() for t in dest_tokens}
    matched_alert: DealWatchAlertModel | None = None
    matched_dest_code: str | None = None
    for alert in alerts:
        dest_list = alert.destinations or []
        for dest in dest_list:
            if isinstance(dest, str) and dest.lower() in lower_tokens:
                matched_alert = alert
                matched_dest_code = dest
                break
        if matched_alert:
            break

    origin_iata = matched_alert.origin_iata if matched_alert else origin_token
    destination_code = matched_dest_code or (dest_tokens[0] if dest_tokens else "")
    currency = (
        matched_alert.currency if matched_alert and matched_alert.currency else "EUR"
    )

    depart_date = (
        _parse_trip_depart_date(trip.start_date)
        or (matched_alert.earliest_date if matched_alert else None)
        or datetime.now(timezone.utc).date()
    )
    today = datetime.now(timezone.utc).date()

    quantiles: dict[str, int] | None = None
    b_conf: str | None = None
    if origin_iata and destination_code:
        quantiles, _b_level, b_conf = await resolve_route_baseline_quantiles(
            session=u_ctx.session,
            origin_iata=origin_iata,
            destination_code=destination_code,
            depart_date=depart_date,
            observation_date=today,
            currency=currency,
        )

    if not quantiles and dest_tokens:
        base_filters = [
            RouteBaselineModel.asset_type == "flight",
            RouteBaselineModel.destination_code.in_(dest_tokens),
        ]
        if origin_iata:
            base_filters.append(RouteBaselineModel.origin_iata == origin_iata)
        base_stmt = (
            select(RouteBaselineModel)
            .where(*base_filters)
            .order_by(RouteBaselineModel.n_rows.desc())
            .limit(1)
        )
        base_row = (await u_ctx.session.execute(base_stmt)).scalars().first()
        if base_row:
            origin_iata = base_row.origin_iata or origin_iata
            destination_code = base_row.destination_code
            currency = base_row.currency or currency
            b_conf = base_row.confidence
            quantiles = {
                "q10": base_row.q10,
                "q25": base_row.q25,
                "q50": base_row.q50,
                "q75": base_row.q75,
                "q90": base_row.q90,
            }

    tick_filters = (
        [MarketPriceTickModel.destination_code.in_(dest_tokens)] if dest_tokens else []
    )
    if origin_iata:
        tick_filters.append(MarketPriceTickModel.origin_iata == origin_iata)
    if matched_dest_code:
        tick_filters = [MarketPriceTickModel.destination_code == matched_dest_code]
        if origin_iata:
            tick_filters.append(MarketPriceTickModel.origin_iata == origin_iata)

    latest_tick = None
    lowest_tick = None
    if tick_filters:
        latest_tick = (
            (
                await u_ctx.session.execute(
                    select(MarketPriceTickModel)
                    .where(*tick_filters)
                    .order_by(desc(MarketPriceTickModel.observed_at))
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )
        lowest_tick = (
            (
                await u_ctx.session.execute(
                    select(MarketPriceTickModel)
                    .where(*tick_filters)
                    .order_by(MarketPriceTickModel.base_price_cents.asc())
                    .limit(1)
                )
            )
            .scalars()
            .first()
        )

    if not quantiles and not latest_tick and not lowest_tick:
        await log_agent_action(
            session=u_ctx.session,
            tool="get_route_price_history",
            outcome="not_found",
            user_id=u_ctx.user.id if u_ctx.user else None,
            trip_id=trip_id,
            args={"trip_id": trip_id, "corridor": corridor},
            revision=trip.revision,
        )
        return ToolResult(
            ok=False,
            summary=f"No monitored route price history found for {trip.destination}.",
            data={
                "destination": trip.destination,
                "corridor": corridor,
                "monitored": False,
            },
        )

    if latest_tick and not matched_alert and latest_tick.currency:
        currency = latest_tick.currency
    if latest_tick and latest_tick.destination_code:
        destination_code = latest_tick.destination_code
    if latest_tick and latest_tick.origin_iata and not origin_iata:
        origin_iata = latest_tick.origin_iata

    def _to_major(cents: int | None) -> float | None:
        return round(cents / 100.0, 2) if cents is not None else None

    p10 = _to_major(quantiles.get("q10") if quantiles else None)
    p25 = _to_major(quantiles.get("q25") if quantiles else None)
    p50 = _to_major(quantiles.get("q50") if quantiles else None)
    p75 = _to_major(quantiles.get("q75") if quantiles else None)
    p90 = _to_major(quantiles.get("q90") if quantiles else None)
    latest_price = _to_major(latest_tick.base_price_cents) if latest_tick else None
    lowest_price = (
        _to_major(lowest_tick.base_price_cents) if lowest_tick else latest_price
    )
    lowest_date = (
        lowest_tick.depart_date.isoformat()
        if lowest_tick and lowest_tick.depart_date
        else None
    )

    history = {
        "destination": trip.destination,
        "corridor": corridor
        or (f"{origin_iata}-{destination_code}" if origin_iata else destination_code),
        "origin_iata": origin_iata,
        "destination_code": destination_code,
        "currency": currency,
        "monitored": True,
        "latest_price": latest_price,
        "lowest_price": lowest_price,
        "lowest_date": lowest_date,
        "p10": p10,
        "p25": p25,
        "p50": p50,
        "p75": p75,
        "p90": p90,
        "baseline_confidence": b_conf,
        "deal_rating": _rate_price(latest_price, p10, p25, p75),
    }

    await log_agent_action(
        session=u_ctx.session,
        tool="get_route_price_history",
        outcome="success",
        user_id=u_ctx.user.id if u_ctx.user else None,
        trip_id=trip_id,
        args={"trip_id": trip_id, "corridor": corridor},
        revision=trip.revision,
    )

    return ToolResult(
        ok=True,
        summary=f"Retrieved price history for {history['corridor']} corridor.",
        data=history,
    )


async def change_hotel_anchor(
    trip_id: str,
    hotel_name: str,
    lat: float,
    lon: float,
    confirmed: bool = False,
    ctx: Context | None = None,
) -> ToolResult:
    """
    Updates the lodging hotel depot across all trip days and re-optimizes the itinerary.
    Tier C: requires user confirmation.
    """
    u_ctx = await get_user_context(ctx)
    await u_ctx.check_access(trip_id, TripAccessLevel.EDITOR)

    trip = await TripService.get_trip(trip_id, u_ctx.user, u_ctx.session)

    if not confirmed:
        summary = (
            f"Changing hotel anchor to '{hotel_name}' at ({lat:.4f}, {lon:.4f}) will "
            "shift daily start and end depots. Please confirm."
        )
        proposal = await create_proposal(
            trip_id=trip_id,
            tool="change_hotel_anchor",
            summary=summary,
            arguments={
                "trip_id": trip_id,
                "hotel_name": hotel_name,
                "lat": lat,
                "lon": lon,
            },
            diff={"new_hotel": {"name": hotel_name, "lat": lat, "lon": lon}},
        )
        return ToolResult(
            ok=False,
            requires_confirmation=True,
            summary=summary,
            proposal=proposal,
        )

    async def _mutation(d):
        for day_plan in d.days:
            day_plan.hotel_depot = {
                "name": hotel_name,
                "lat": lat,
                "lon": lon,
                "coordinates": {"lat": lat, "lng": lon},
            }
        await RecomputeService.reoptimize_all_days(d, trip.destination)
        return ChangeSet(
            ok=True,
            summary=f"Changed hotel depot to '{hotel_name}' and re-optimized days.",
            changes=[
                Change(kind="set_hotel_depot", day=0, after={"hotel": hotel_name})
            ],
        )

    change_set, _ = await TripService.apply_mutation(
        trip_id=trip_id,
        mutation_fn=_mutation,
        summary=f"Changed hotel anchor to '{hotel_name}'",
        user=u_ctx.user,
        session=u_ctx.session,
    )

    await log_agent_action(
        session=u_ctx.session,
        tool="change_hotel_anchor",
        outcome="success",
        user_id=u_ctx.user.id if u_ctx.user else None,
        trip_id=trip_id,
        args={"trip_id": trip_id, "hotel_name": hotel_name},
    )

    return ToolResult(
        ok=True,
        summary=f"Updated hotel anchor to '{hotel_name}' successfully.",
        change_set=change_set.model_dump(),
    )
