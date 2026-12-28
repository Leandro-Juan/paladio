import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.services.airport_service import get_airport_service

logger = logging.getLogger(__name__)


_CITY_TZ_CACHE: dict[str, str] = {}


def cache_city_timezone(city: str, tz: str) -> None:
    if city and tz:
        _CITY_TZ_CACHE[city.strip().lower()] = tz


def get_timezone_for_city(city: str) -> ZoneInfo:
    """Dynamically resolves ZoneInfo for any destination city."""
    if not city:
        return ZoneInfo("UTC")

    city_clean = city.strip().lower()
    if city_clean in _CITY_TZ_CACHE:
        try:
            return ZoneInfo(_CITY_TZ_CACHE[city_clean])
        except Exception:
            pass

    return ZoneInfo("UTC")


def get_timezone_for_iata(iata_code: str | None) -> ZoneInfo:
    """
    Returns the ZoneInfo for an airport IATA code using AirportService.
    """
    if iata_code:
        return get_airport_service().get_timezone_from_iata(iata_code)
    return ZoneInfo("UTC")


def resolve_trip_timezone(trip: Any) -> str | None:
    """Resolves the destination IANA timezone string for a trip, or None."""
    try:
        svc = get_airport_service()
        itin = getattr(trip, "itinerary_data", None)
        itin = itin if isinstance(itin, dict) else {}
        tc = itin.get("travel_constraints") or {}
        dest_iata = tc.get("destination_iata") if isinstance(tc, dict) else None
        if dest_iata:
            tz = svc.get_timezone_from_iata(dest_iata).key
            if tz and tz != "UTC":
                return tz
        destination = getattr(trip, "destination", None)
        if destination:
            aps = svc.get_airports_for_city(destination)
            if aps and aps[0].timezone:
                return aps[0].timezone
    except Exception:
        pass
    return None


def _parse_trip_start_date(raw_start: Any) -> date | None:
    if isinstance(raw_start, datetime):
        return raw_start.date()
    if isinstance(raw_start, date):
        return raw_start
    if isinstance(raw_start, str):
        prefix = raw_start.strip()[:10]
        if len(prefix) == 10:
            try:
                return date.fromisoformat(prefix)
            except ValueError:
                return None
    return None


def resolve_trip_today(trip: Any, now_utc: datetime | None = None) -> tuple[str, str]:
    """
    Returns (YYYY-MM-DD, timezone_label) for "today".
    Uses the trip's destination timezone once the trip has started in that zone;
    falls back to UTC before the trip starts or when no timezone can be resolved.
    """
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    utc_fallback = (now.date().isoformat(), "UTC")
    start_date = _parse_trip_start_date(getattr(trip, "start_date", None))
    if start_date is None:
        return utc_fallback

    tz_name = resolve_trip_timezone(trip)
    if not tz_name:
        return utc_fallback

    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        return utc_fallback

    dest_date = now.astimezone(tz).date()
    if dest_date >= start_date:
        return (dest_date.isoformat(), tz_name)
    return utc_fallback


def parse_flexible_datetime(dt_str: str) -> tuple[datetime, str]:
    """
    Parses a date string in various formats:
    - ISO: '2026-09-23T10:00:00' or '2026-09-23T10:00:00Z'
    - Space separated: '2026-09-23 10:00'
    - Time only: '10:00'
    Returns (naive_datetime, format_type).
    """
    clean_str = dt_str.strip().replace("Z", "+00:00")

    # Check if time-only (e.g. "10:00" or "10:00:00")
    if (
        ":" in clean_str
        and "-" not in clean_str
        and "T" not in clean_str
        and "/" not in clean_str
    ):
        parts = clean_str.split(":")
        h = int(parts[0])
        m = int(parts[1])
        s = int(parts[2]) if len(parts) > 2 else 0
        # Use a dummy reference date for naive local wall-clock time-only parsing
        dt = datetime.combine(date(2026, 1, 1), time(h, m, s))
        return dt, "time_only"

    if "T" in clean_str:
        try:
            dt = datetime.fromisoformat(clean_str)
            if dt.tzinfo is not None:
                dt = dt.replace(tzinfo=None)
            return dt, "iso"
        except ValueError:
            pass

    if " " in clean_str:
        date_str, _, time_str = clean_str.partition(" ")
        date_parts = date_str.split("-")
        time_parts = time_str.split(":")
        if (
            len(date_parts) == 3
            and len(time_parts) in (2, 3)
            and all(part.isdigit() for part in (*date_parts, *time_parts))
        ):
            try:
                d = date(int(date_parts[0]), int(date_parts[1]), int(date_parts[2]))
                t = time(
                    int(time_parts[0]),
                    int(time_parts[1]),
                    int(time_parts[2]) if len(time_parts) == 3 else 0,
                )
                return datetime.combine(d, t), (
                    "space_sec" if len(time_parts) == 3 else "space"
                )
            except ValueError:
                pass

    # Fallback to fromisoformat
    dt = datetime.fromisoformat(clean_str)
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt, "iso"


def calculate_timezone_aware_arrival(
    departure_time_str: str,
    duration_minutes: int,
    origin_iata: str | None = None,
    destination_iata: str | None = None,
) -> str:
    """
    Calculates the destination local arrival time given local departure time,
    flight duration, and origin/destination IATA codes.

    Uses airport timezones to compute:
    arrival_local = departure_local + flight_duration + (dest_offset - origin_offset)

    Preserves the format of departure_time_str (ISO, space, or time-only).
    """
    dep_dt, fmt = parse_flexible_datetime(departure_time_str)
    orig_tz = get_timezone_for_iata(origin_iata)
    dest_tz = get_timezone_for_iata(destination_iata)

    # 1. Local departure to aware datetime in origin timezone
    dep_aware = dep_dt.replace(tzinfo=orig_tz)

    # 2. Add flight duration in absolute time
    arr_aware_orig = dep_aware + timedelta(minutes=duration_minutes)

    # 3. Convert to destination timezone
    arr_aware_dest = arr_aware_orig.astimezone(dest_tz)

    # 4. Extract local destination datetime
    arr_local = arr_aware_dest.replace(tzinfo=None)

    # 5. Format to match departure_time_str style
    if fmt == "time_only":
        return arr_local.strftime("%H:%M")
    elif fmt == "space":
        return arr_local.strftime("%Y-%m-%d %H:%M")
    elif fmt == "space_sec":
        return arr_local.strftime("%Y-%m-%d %H:%M:%S")
    else:
        # iso
        return arr_local.isoformat()
