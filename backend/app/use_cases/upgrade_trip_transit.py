import copy
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from app.db.models import TripModel
from app.services.transit_fare_service import TransitFareService
from app.services.transit_service import (
    TransitRoutingError,
    calculate_haversine_km,
    get_detailed_transit_leg,
    is_poi_airport,
    synthesize_fallback_transit_leg,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

logger = logging.getLogger(__name__)


def parse_time_to_minutes(time_str: str) -> int:
    """Converts 'HH:MM' string to total minutes from midnight."""
    try:
        parts = str(time_str).split(":")
        return int(float(parts[0])) * 60 + int(float(parts[1]))
    except (ValueError, IndexError):
        return 540  # 09:00 default


def minutes_to_time_str(total_minutes: float) -> str:
    """Converts total minutes from midnight to 'HH:MM'."""
    mins_total = round(float(total_minutes))
    hrs = (mins_total // 60) % 24
    mins = mins_total % 60
    return f"{hrs:02d}:{mins:02d}"


class UpgradeTripTransitUseCase:
    """
    Reruns all travel legs between POIs in an existing trip using real
    Valhalla transit and road network tiles. Preserves POI sequence and dwell
    durations, and dynamically cascades arrival/departure timestamps.
    """

    def __init__(self, session: AsyncSession):
        self.session = session

    async def execute(self, trip_id: str) -> dict[str, Any]:
        stmt = select(TripModel).where(TripModel.id == trip_id)
        result = await self.session.execute(stmt)
        trip = result.scalar_one_or_none()
        if not trip:
            raise ValueError(f"Trip '{trip_id}' not found")

        itinerary = copy.deepcopy(trip.itinerary_data)
        days = itinerary.get("days", [])
        city = trip.destination or ""

        total_upgraded_legs = 0
        total_transit_legs = 0
        total_legs = 0

        for day_idx, day_obj in enumerate(days):
            day_itin = day_obj.get("itinerary", {})
            path_items = day_itin.get("path", [])
            if not path_items or len(path_items) < 2:
                continue

            day_date_str = day_obj.get("date")
            try:
                base_date = (
                    datetime.fromisoformat(day_date_str).date()
                    if day_date_str
                    else datetime.now(timezone.utc).date()
                )
            except ValueError:
                base_date = datetime.now(timezone.utc).date()

            # Track cascading minutes from midnight
            first_item = path_items[0]
            curr_start_str = first_item.get("scheduled_start", "08:00")
            curr_end_str = first_item.get("scheduled_end", "09:00")
            start_mins = parse_time_to_minutes(curr_start_str)
            end_mins = parse_time_to_minutes(curr_end_str)
            dwell_mins = max(0, end_mins - start_mins)
            current_clock_mins = start_mins + dwell_mins

            transit_leg_costs = []
            has_airport_transit = False

            for k in range(1, len(path_items)):
                total_legs += 1
                prev_poi = path_items[k - 1].get("poi", {})
                curr_poi = path_items[k].get("poi", {})

                existing_transit = path_items[k].get("transit_from_previous") or {}

                # Check haversine distance between origin and destination POIs
                p_loc = prev_poi.get("location") or {}
                c_loc = curr_poi.get("location") or {}
                p_lat = p_loc.get("latitude", prev_poi.get("lat"))
                p_lon = p_loc.get("longitude", prev_poi.get("lon"))
                c_lat = c_loc.get("latitude", curr_poi.get("lat"))
                c_lon = c_loc.get("longitude", curr_poi.get("lon"))

                leg_dist = 0.0
                if (
                    p_lat is not None
                    and p_lon is not None
                    and c_lat is not None
                    and c_lon is not None
                ):
                    try:
                        leg_dist = calculate_haversine_km(
                            float(p_lat), float(p_lon), float(c_lat), float(c_lon)
                        )
                    except Exception:
                        leg_dist = 0.0

                is_airport_leg = is_poi_airport(curr_poi) or is_poi_airport(prev_poi)

                is_existing_walk = (
                    isinstance(existing_transit, dict)
                    and existing_transit.get("mode") in ("pedestrian", "walk")
                    and bool(existing_transit.get("steps"))
                    and not existing_transit.get("cost_is_estimated", False)
                    and leg_dist <= 1.2
                    and not is_airport_leg
                )

                if is_existing_walk:
                    # Walking transit leg is already fully resolved. Preserve it intact!
                    transit_leg = None
                    leg_dur_mins = existing_transit.get("duration_mins", 15)
                else:
                    total_transit_legs += 1

                    if isinstance(prev_poi, dict) and "city" not in prev_poi and city:
                        prev_poi["city"] = city
                    if isinstance(curr_poi, dict) and "city" not in curr_poi and city:
                        curr_poi["city"] = city

                    dep_clock_str = minutes_to_time_str(current_clock_mins)
                    dep_iso = f"{base_date.isoformat()}T{dep_clock_str}"

                    try:
                        transit_leg = await get_detailed_transit_leg(
                            origin=prev_poi,
                            destination=curr_poi,
                            departure_iso=dep_iso,
                            is_airport_leg=is_airport_leg,
                        )
                    except (
                        TransitRoutingError,
                        httpx.HTTPError,
                        ValueError,
                        KeyError,
                        OSError,
                        RuntimeError,
                    ) as exc:
                        logger.warning(
                            f"Could not fetch real transit leg on upgrade ({exc}), synthesizing dynamic GTFS fallback."
                        )
                        city_name = str(
                            prev_poi.get("city") or curr_poi.get("city") or city or ""
                        ).strip()
                        transit_leg = synthesize_fallback_transit_leg(
                            origin=prev_poi,
                            destination=curr_poi,
                            city=city_name,
                            is_airport_leg=is_airport_leg,
                        )

                    if transit_leg:
                        total_upgraded_legs += 1
                        # Update leg data
                        path_items[k]["transit_from_previous"] = transit_leg.model_dump(
                            mode="json"
                        )
                        leg_dur_mins = getattr(transit_leg, "duration_mins", 15) or 15
                        cost_val = getattr(transit_leg, "cost_eur", 0.0)
                        if isinstance(cost_val, (int, float)) and cost_val > 0:
                            transit_leg_costs.append(cost_val)
                        surcharge_val = getattr(
                            transit_leg, "airport_surcharge_eur", 0.0
                        )
                        if is_airport_leg or (
                            isinstance(surcharge_val, (int, float))
                            and surcharge_val > 0
                        ):
                            has_airport_transit = True
                    else:
                        if isinstance(existing_transit, dict) and existing_transit.get(
                            "duration_mins"
                        ):
                            leg_dur_mins = existing_transit["duration_mins"]
                        else:
                            old_start_mins = parse_time_to_minutes(
                                path_items[k].get("scheduled_start", "09:00")
                            )
                            prev_old_end = parse_time_to_minutes(
                                path_items[k - 1].get("scheduled_end", "09:00")
                            )
                            leg_dur_mins = max(15, old_start_mins - prev_old_end)

                leg_dur_mins = round(float(leg_dur_mins))
                if (
                    isinstance(path_items[k].get("transit_from_previous"), dict)
                    and "duration_mins" in path_items[k]["transit_from_previous"]
                    and path_items[k]["transit_from_previous"]["duration_mins"]
                    is not None
                ):
                    path_items[k]["transit_from_previous"]["duration_mins"] = round(
                        float(path_items[k]["transit_from_previous"]["duration_mins"])
                    )

                # Calculate dwell time at current POI based on original schedule
                old_start_mins = parse_time_to_minutes(
                    path_items[k].get("scheduled_start", "09:00")
                )
                old_end_mins = parse_time_to_minutes(
                    path_items[k].get("scheduled_end", "10:00")
                )
                poi_dwell = max(0, old_end_mins - old_start_mins)

                # Dynamic cascade of timestamps
                arrival_mins = current_clock_mins + leg_dur_mins
                path_items[k]["scheduled_start"] = minutes_to_time_str(arrival_mins)

                departure_mins = arrival_mins + poi_dwell

                flight_info = day_obj.get("flight_info") or {}
                is_departure_flight = (
                    flight_info.get("direction") == "departure"
                    or day_idx == len(days) - 1
                )
                if is_departure_flight and curr_poi.get("category") == "AIRPORT":
                    flight_dep_str = flight_info.get("departure_time")
                    if flight_dep_str:
                        f_dep_mins = parse_time_to_minutes(flight_dep_str)
                        if f_dep_mins > arrival_mins:
                            departure_mins = f_dep_mins
                        else:
                            departure_mins = arrival_mins + 30

                path_items[k]["scheduled_end"] = minutes_to_time_str(departure_mins)
                current_clock_mins = departure_mins

            # Re-evaluate transit pass advisory with real leg fares
            fare_info = await TransitFareService.get_city_transit_fare_async(
                city, db=self.session
            )
            transit_rec = TransitFareService.evaluate_daily_transit_savings(
                city=city,
                leg_costs=transit_leg_costs,
                has_airport_leg=has_airport_transit,
                fare=fare_info,
            )
            day_itin["transit_recommendation"] = transit_rec.model_dump(mode="json")
            day_obj["transit_recommendation"] = transit_rec.model_dump(mode="json")

        if total_transit_legs > 0 and total_upgraded_legs == 0:
            raise TransitRoutingError(
                f"Routing engine could not find real public transit routes for {city}. "
                "Ensure transit network tiles are compiled."
            )

        if "metadata" not in itinerary or not isinstance(itinerary["metadata"], dict):
            itinerary["metadata"] = {}
        itinerary["metadata"]["transit_upgraded"] = True
        itinerary["is_upgraded"] = True

        trip.itinerary_data = itinerary
        await self.session.commit()
        await self.session.refresh(trip)
        return {
            "status": "success",
            "trip_id": trip.id,
            "itinerary_data": trip.itinerary_data,
        }
