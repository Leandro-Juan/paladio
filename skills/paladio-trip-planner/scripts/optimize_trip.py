#!/usr/bin/env python3
"""
Deterministic Paladio Lite Trip Optimizer (Python 3.10+ stdlib only).

Clusters grounded POIs into compact neighborhood zones, pairs indoor-heavy
clusters with rainy forecast days, selects stops within budget constraints,
sequences routes with 2-opt to eliminate ping-ponging, prevents museum burnout,
and enforces 3-meal biological spacing.

Zero hardcoded cities, venues, or mock fallbacks: fails fast on invalid input.

Usage:
    python3 optimize_trip.py candidates.json --output itinerary.json
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import re
import sys
import uuid
from collections import Counter
from typing import Any

EARTH_RADIUS_KM = 6371.0
STREET_FACTOR = 1.28
WALK_SPEED_KMH = 4.5
WALK_THRESHOLD_KM = 1.5
MAX_HEAVY_INDOOR_PER_DAY = 2
MIN_MEAL_SPACING_MIN = 180
DEFAULT_PACE_SIGHTS = {"relaxed": 3, "balanced": 4, "packed": 5}

HEAVY_INDOOR_KEYWORDS = (
    "museum",
    "gallery",
    "musée",
    "museo",
    "exhibition",
    "cathedral",
    "basilica",
    "indoor palace",
    "indoor historic",
    "palace",
    "opera",
)

INDOOR_CATEGORIES = {
    "museum",
    "gallery",
    "art gallery",
    "exhibition",
    "cathedral",
    "basilica",
    "church",
    "palace",
    "theater",
    "theatre",
    "opera",
    "shopping",
    "covered market",
    "library",
    "indoor",
}

MEAL_CATEGORIES = {
    "restaurant",
    "cafe",
    "café",
    "bakery",
    "boulangerie",
    "bistro",
    "trattoria",
    "osteria",
    "pizzeria",
    "ramen",
    "izakaya",
    "tapas",
    "food",
    "eatery",
    "brunch",
    "diner",
    "gastropub",
    "food market",
}


class OptimizerInputError(ValueError):
    """Raised when candidates.json violates required schema constraints."""


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return (
        2.0 * EARTH_RADIUS_KM * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    )


def street_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Estimated urban street distance from straight-line coordinates."""
    return round(haversine_km(lat1, lon1, lat2, lon2) * STREET_FACTOR, 2)


def compute_transit_leg(
    prev: dict[str, Any] | None, curr: dict[str, Any]
) -> dict[str, Any] | None:
    """Computes realistic walk or public-transit leg between two stops."""
    if prev is None:
        return None
    dist_km = street_distance_km(prev["lat"], prev["lon"], curr["lat"], curr["lon"])
    if dist_km <= WALK_THRESHOLD_KM:
        mins = max(2, round((dist_km / WALK_SPEED_KMH) * 60.0))
        return {"mode": "walk", "distance_km": dist_km, "duration_mins": mins}
    mins = max(8, round((dist_km / 0.35) + 5))
    return {"mode": "transit", "distance_km": dist_km, "duration_mins": mins}


def parse_time(value: Any) -> int | None:
    """Parses 'HH:MM' into minutes since midnight."""
    if not value or not isinstance(value, str):
        return None
    match = re.search(r"(\d{1,2}):(\d{2})", value)
    if not match:
        return None
    h, m = int(match.group(1)), int(match.group(2))
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h * 60 + m


def format_time(mins: int) -> str:
    """Formats minutes since midnight as 'HH:MM'."""
    clamped = max(0, min(23 * 60 + 59, int(round(mins))))
    return f"{clamped // 60:02d}:{clamped % 60:02d}"


def calculate_zigzag_ratio(coords: list[tuple[float, float]]) -> float:
    """Computes actual_path_distance / 2-opt_lower_bound_distance."""
    n = len(coords)
    if n <= 3:
        return 1.0
    actual = sum(
        haversine_km(coords[i][0], coords[i][1], coords[i + 1][0], coords[i + 1][1])
        for i in range(n - 1)
    )
    if actual < 1e-4:
        return 1.0
    best = list(range(n))
    improved = True
    passes = 0
    while improved and passes < 50:
        improved = False
        passes += 1
        for i in range(1, n - 2):
            for j in range(i + 1, n - 1):
                cur_d = haversine_km(
                    coords[best[i - 1]][0],
                    coords[best[i - 1]][1],
                    coords[best[i]][0],
                    coords[best[i]][1],
                ) + haversine_km(
                    coords[best[j]][0],
                    coords[best[j]][1],
                    coords[best[j + 1]][0],
                    coords[best[j + 1]][1],
                )
                new_d = haversine_km(
                    coords[best[i - 1]][0],
                    coords[best[i - 1]][1],
                    coords[best[j]][0],
                    coords[best[j]][1],
                ) + haversine_km(
                    coords[best[i]][0],
                    coords[best[i]][1],
                    coords[best[j + 1]][0],
                    coords[best[j + 1]][1],
                )
                if new_d < cur_d - 1e-5:
                    best[i : j + 1] = reversed(best[i : j + 1])
                    improved = True
    opt = sum(
        haversine_km(
            coords[best[k]][0],
            coords[best[k]][1],
            coords[best[k + 1]][0],
            coords[best[k + 1]][1],
        )
        for k in range(n - 1)
    )
    if opt < 1e-4:
        return 1.0
    return round(max(1.0, actual / opt), 3)


def _is_heavy_indoor(poi: dict[str, Any]) -> bool:
    if isinstance(poi.get("heavy_indoor"), bool):
        return poi["heavy_indoor"]
    cat = poi["category"].lower()
    name = poi["name"].lower()
    return any(kw in cat or kw in name for kw in HEAVY_INDOOR_KEYWORDS)


def _is_indoor(poi: dict[str, Any]) -> bool:
    if isinstance(poi.get("indoor"), bool):
        return poi["indoor"]
    if _is_heavy_indoor(poi):
        return True
    return poi["category"].lower() in INDOOR_CATEGORIES


def _is_meal(poi: dict[str, Any]) -> bool:
    if poi.get("meal_type") in ("breakfast", "lunch", "dinner"):
        return True
    return poi["category"].lower() in MEAL_CATEGORIES


def _infer_meal_type(poi: dict[str, Any]) -> str | None:
    explicit = poi.get("meal_type")
    if explicit in ("breakfast", "lunch", "dinner"):
        return str(explicit)
    cat = poi["category"].lower()
    name = poi["name"].lower()
    if any(
        k in cat or k in name
        for k in ("bakery", "boulangerie", "cafe", "café", "breakfast", "brunch")
    ):
        return "breakfast"
    if any(
        k in cat or k in name
        for k in ("bistro", "lunch", "deli", "market", "ramen", "sandwich")
    ):
        return "lunch"
    if _is_meal(poi):
        return "dinner"
    return None


def _validate_and_normalize(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise OptimizerInputError("Input JSON root must be an object.")
    destination = str(raw.get("destination") or "").strip()
    if not destination:
        raise OptimizerInputError("Missing required field 'destination'.")

    days = raw.get("days")
    if not isinstance(days, int) or isinstance(days, bool) or not (1 <= days <= 30):
        raise OptimizerInputError("Field 'days' must be an integer between 1 and 30.")

    raw_candidates = raw.get("candidates")
    if not isinstance(raw_candidates, list) or len(raw_candidates) == 0:
        raise OptimizerInputError("Field 'candidates' must be a non-empty array.")

    pace = str(raw.get("pace") or "balanced").lower().strip()
    if pace not in DEFAULT_PACE_SIGHTS:
        raise OptimizerInputError(
            f"Invalid pace '{pace}'. Expected one of: relaxed, balanced, packed."
        )

    budget_raw = raw.get("budget")
    budget: float | None = None
    if budget_raw is not None:
        if isinstance(budget_raw, bool) or not isinstance(budget_raw, (int, float)):
            raise OptimizerInputError("Field 'budget' must be a number or null.")
        if budget_raw < 0:
            raise OptimizerInputError("Field 'budget' cannot be negative.")
        budget = float(budget_raw)

    hotel: dict[str, Any] | None = None
    raw_hotel = raw.get("hotel")
    if isinstance(raw_hotel, dict):
        h_name = str(raw_hotel.get("name") or "").strip()
        h_lat, h_lon = raw_hotel.get("lat"), raw_hotel.get("lon")
        if (
            not h_name
            or not isinstance(h_lat, (int, float))
            or not isinstance(h_lon, (int, float))
        ):
            raise OptimizerInputError(
                "Field 'hotel' must include string 'name' and numeric 'lat'/'lon'."
            )
        hotel = {
            "name": h_name,
            "lat": float(h_lat),
            "lon": float(h_lon),
            "address": str(raw_hotel.get("address") or "").strip(),
        }

    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_candidates):
        if not isinstance(item, dict):
            raise OptimizerInputError(f"candidates[{idx}] must be an object.")
        name = str(item.get("name") or "").strip()
        if not name:
            raise OptimizerInputError(f"candidates[{idx}] missing required 'name'.")
        lat, lon = item.get("lat"), item.get("lon")
        if (
            isinstance(lat, bool)
            or isinstance(lon, bool)
            or not isinstance(lat, (int, float))
            or not isinstance(lon, (int, float))
        ):
            raise OptimizerInputError(
                f"candidates[{idx}] ('{name}') missing numeric 'lat'/'lon'."
            )
        if not (-90.0 <= float(lat) <= 90.0 and -180.0 <= float(lon) <= 180.0):
            raise OptimizerInputError(
                f"candidates[{idx}] ('{name}') coordinates out of range."
            )

        category = str(item.get("category") or "landmark").strip()
        cost_val = item.get("estimated_cost", 0.0)
        if cost_val is None:
            cost_val = 0.0
        if isinstance(cost_val, bool) or not isinstance(cost_val, (int, float)):
            raise OptimizerInputError(
                f"candidates[{idx}] ('{name}') has non-numeric 'estimated_cost'."
            )
        rating_val = item.get("rating")
        rating: float | None = None
        if rating_val is not None:
            if isinstance(rating_val, bool) or not isinstance(rating_val, (int, float)):
                raise OptimizerInputError(
                    f"candidates[{idx}] ('{name}') has non-numeric 'rating'."
                )
            rating = max(0.0, min(5.0, float(rating_val)))

        slug_id = (
            re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32] or f"poi-{idx}"
        )
        cand_id = str(item.get("id") or slug_id).strip()
        if cand_id in seen_ids:
            cand_id = f"{cand_id}-{idx}"
        seen_ids.add(cand_id)

        fixed_day = item.get("fixed_day")
        if fixed_day is not None:
            if not isinstance(fixed_day, int) or not (1 <= fixed_day <= days):
                raise OptimizerInputError(
                    f"candidates[{idx}] ('{name}') has invalid 'fixed_day': {fixed_day}."
                )

        norm: dict[str, Any] = {
            "id": cand_id,
            "name": name,
            "lat": float(lat),
            "lon": float(lon),
            "category": category,
            "estimated_cost": max(0.0, float(cost_val)),
            "rating": rating,
            "open_time": item.get("open_time"),
            "close_time": item.get("close_time"),
            "open_mins": parse_time(item.get("open_time")),
            "close_mins": parse_time(item.get("close_time")),
            "must_see": bool(item.get("must_see", False)),
            "fixed_day": fixed_day,
            "fixed_time": item.get("fixed_time"),
            "fixed_mins": parse_time(item.get("fixed_time")),
            "neighborhood": str(item.get("neighborhood") or "").strip(),
            "address": str(item.get("address") or "").strip(),
            "notes": str(item.get("notes") or "").strip(),
            "source": str(item.get("source") or "").strip(),
            "url": str(item.get("url") or "").strip(),
        }
        norm["meal_type"] = item.get("meal_type")
        norm["is_meal"] = _is_meal(norm)
        norm["inferred_meal_type"] = _infer_meal_type(norm) if norm["is_meal"] else None
        norm["heavy_indoor"] = (
            False if norm["is_meal"] else _is_heavy_indoor({**item, **norm})
        )
        norm["indoor"] = _is_indoor({**item, **norm})

        default_dur = 55 if norm["is_meal"] else (100 if norm["heavy_indoor"] else 55)
        raw_dur = item.get("duration_min")
        if raw_dur is None:
            dur = default_dur
        elif isinstance(raw_dur, bool) or not isinstance(raw_dur, int) or raw_dur < 15:
            raise OptimizerInputError(
                f"candidates[{idx}] ('{name}') 'duration_min' must be int >= 15."
            )
        else:
            dur = raw_dur
        if norm["heavy_indoor"] and dur < 45:
            dur = 60
        norm["duration_min"] = min(dur, 480)
        candidates.append(norm)

    start_date_str = raw.get("start_date")
    start_date: datetime.date | None = None
    if start_date_str:
        try:
            start_date = datetime.date.fromisoformat(str(start_date_str))
        except ValueError as exc:
            raise OptimizerInputError(
                f"Invalid 'start_date' '{start_date_str}'; expected YYYY-MM-DD."
            ) from exc

    weather_raw = raw.get("weather_forecast") or []
    weather_days: list[dict[str, Any]] = []
    if isinstance(weather_raw, list):
        for w in weather_raw:
            if isinstance(w, dict) and w.get("date"):
                cond = str(w.get("condition") or "").strip()
                precip = w.get("precip_prob")
                precip_num = float(precip) if isinstance(precip, (int, float)) else 0.0
                indoor_pref = w.get("indoor_preferred")
                if not isinstance(indoor_pref, bool):
                    indoor_pref = precip_num >= 50.0 or any(
                        tok in cond.lower()
                        for tok in ("rain", "storm", "shower", "drizzle", "snow")
                    )
                weather_days.append(
                    {
                        "date": str(w["date"]),
                        "condition": cond or "Clear",
                        "temp_min_c": w.get("temp_min_c"),
                        "temp_max_c": w.get("temp_max_c"),
                        "precip_prob": precip_num,
                        "indoor_preferred": indoor_pref,
                    }
                )

    title = str(raw.get("title") or f"{destination} Trip").strip()
    currency = str(raw.get("currency") or "EUR").strip().upper()

    return {
        "title": title,
        "destination": destination,
        "start_date": start_date,
        "days": days,
        "budget": budget,
        "currency": currency,
        "pace": pace,
        "prompt": str(raw.get("prompt") or "").strip(),
        "themes": [str(t).strip() for t in (raw.get("themes") or []) if str(t).strip()],
        "timezone": str(raw.get("timezone")).strip() if raw.get("timezone") else None,
        "hotel": hotel,
        "booking_anchors": raw.get("booking_anchors")
        if isinstance(raw.get("booking_anchors"), dict)
        else {},
        "weather_forecast": weather_days,
        "candidates": candidates,
    }


def _priority_score(poi: dict[str, Any]) -> float:
    base = poi["rating"] if poi["rating"] is not None else 4.0
    if poi["must_see"]:
        base += 3.0
    if poi["fixed_mins"] is not None:
        base += 2.0
    return base


def _select_sightseeing_budget(
    sights: list[dict[str, Any]],
    num_days: int,
    pace: str,
    budget: float | None,
    meal_reserve: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministic value-density knapsack respecting pace and budget caps."""
    max_sights = DEFAULT_PACE_SIGHTS[pace] * num_days
    max_heavy = MAX_HEAVY_INDOOR_PER_DAY * num_days

    locked = sorted(
        [
            p
            for p in sights
            if p["must_see"] or p["fixed_day"] or p["fixed_mins"] is not None
        ],
        key=lambda p: (-_priority_score(p), p["name"]),
    )
    optional = sorted(
        [p for p in sights if p not in locked],
        key=lambda p: (
            -(_priority_score(p) / max(p["estimated_cost"], 1.0)),
            -_priority_score(p),
            p["name"],
        ),
    )

    selected: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    spent = 0.0
    heavy_count = 0
    remaining_budget = (budget - meal_reserve) if budget is not None else None

    for p in locked:
        if len(selected) >= max_sights:
            omitted.append({"name": p["name"], "reason": "pace_cap"})
            continue
        if p["heavy_indoor"] and heavy_count >= max_heavy:
            omitted.append({"name": p["name"], "reason": "heavy_indoor_cap"})
            continue
        selected.append(p)
        spent += p["estimated_cost"]
        if p["heavy_indoor"]:
            heavy_count += 1

    for p in optional:
        if len(selected) >= max_sights:
            omitted.append({"name": p["name"], "reason": "pace_cap"})
            continue
        if p["heavy_indoor"] and heavy_count >= max_heavy:
            omitted.append({"name": p["name"], "reason": "heavy_indoor_cap"})
            continue
        if (
            remaining_budget is not None
            and spent + p["estimated_cost"] > remaining_budget + 1e-6
        ):
            omitted.append({"name": p["name"], "reason": "budget_cap"})
            continue
        selected.append(p)
        spent += p["estimated_cost"]
        if p["heavy_indoor"]:
            heavy_count += 1

    return selected, omitted


def _cluster_sights_into_days(
    sights: list[dict[str, Any]],
    num_days: int,
    weather_by_day: dict[int, dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """Deterministic farthest-point clustering with weather-aware day assignment."""
    if num_days == 1:
        return [list(sights)]

    clusters: list[list[dict[str, Any]]] = [[] for _ in range(num_days)]
    fixed_sights = [p for p in sights if p["fixed_day"] is not None]
    flex_sights = [p for p in sights if p["fixed_day"] is None]

    for p in fixed_sights:
        clusters[p["fixed_day"] - 1].append(p)

    if not flex_sights:
        return clusters

    # Deterministic farthest-point seeding from sorted flexible sights
    ordered = sorted(flex_sights, key=lambda p: (p["lat"], p["lon"], p["name"]))
    target_cap = math.ceil(len(sights) / num_days)
    seeds: list[tuple[float, float]] = [(ordered[0]["lat"], ordered[0]["lon"])]
    while len(seeds) < num_days and len(seeds) < len(ordered):
        farthest = max(
            ordered,
            key=lambda p: (
                min(haversine_km(p["lat"], p["lon"], s[0], s[1]) for s in seeds),
                p["name"],
            ),
        )
        seeds.append((farthest["lat"], farthest["lon"]))
    while len(seeds) < num_days:
        seeds.append(seeds[-1])

    # Assign flexible POIs to closest cluster respecting capacity and heavy-indoor cap
    flex_clusters: list[list[dict[str, Any]]] = [[] for _ in range(num_days)]
    flex_heavy = [0] * num_days
    for p in ordered:
        ranked = sorted(
            range(num_days),
            key=lambda ci: (
                haversine_km(p["lat"], p["lon"], seeds[ci][0], seeds[ci][1]),
                len(flex_clusters[ci]),
                ci,
            ),
        )
        chosen = ranked[0]
        for ci in ranked:
            if len(flex_clusters[ci]) >= target_cap:
                continue
            if p["heavy_indoor"] and flex_heavy[ci] >= MAX_HEAVY_INDOOR_PER_DAY:
                continue
            chosen = ci
            break
        flex_clusters[chosen].append(p)
        if p["heavy_indoor"]:
            flex_heavy[chosen] += 1

    # Weather-aware permutation for days without fixed sights
    free_day_indices = [d for d in range(num_days) if not clusters[d]]
    if len(free_day_indices) == num_days and weather_by_day:

        def _indoor_share(group: list[dict[str, Any]]) -> float:
            if not group:
                return 0.0
            return sum(1 for p in group if p["indoor"]) / len(group)

        day_order = sorted(
            range(num_days),
            key=lambda di: (
                -(1 if weather_by_day.get(di + 1, {}).get("indoor_preferred") else 0),
                -(weather_by_day.get(di + 1, {}).get("precip_prob") or 0.0),
                di,
            ),
        )
        cluster_order = sorted(
            range(num_days),
            key=lambda ci: (-_indoor_share(flex_clusters[ci]), ci),
        )
        remapped: list[list[dict[str, Any]]] = [[] for _ in range(num_days)]
        for di, ci in zip(day_order, cluster_order):
            remapped[di] = flex_clusters[ci]
        return remapped

    for ci in range(num_days):
        clusters[ci].extend(flex_clusters[ci])

    return clusters


def _two_opt_order(
    stops: list[dict[str, Any]], anchor: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Orders stops in a smooth geographic sweep using nearest-neighbor + 2-opt."""
    if len(stops) <= 2:
        return list(stops)

    remaining = list(stops)
    route: list[dict[str, Any]] = []
    if anchor is not None:
        cur_lat, cur_lon = anchor["lat"], anchor["lon"]
    else:
        first = min(remaining, key=lambda p: (p["lat"], p["lon"], p["name"]))
        route.append(first)
        remaining.remove(first)
        cur_lat, cur_lon = first["lat"], first["lon"]

    while remaining:
        nxt = min(
            remaining,
            key=lambda p: (
                haversine_km(cur_lat, cur_lon, p["lat"], p["lon"]),
                p["name"],
            ),
        )
        route.append(nxt)
        remaining.remove(nxt)
        cur_lat, cur_lon = nxt["lat"], nxt["lon"]

    improved = True
    passes = 0
    while improved and passes < 40:
        improved = False
        passes += 1
        for i in range(len(route) - 1):
            for j in range(i + 1, len(route)):
                if i == 0 and j == len(route) - 1:
                    continue
                prev_pt = (
                    (anchor["lat"], anchor["lon"])
                    if i == 0 and anchor is not None
                    else (route[i - 1]["lat"], route[i - 1]["lon"])
                    if i > 0
                    else None
                )
                next_pt = (
                    (route[j + 1]["lat"], route[j + 1]["lon"])
                    if j + 1 < len(route)
                    else None
                )
                before = 0.0
                after = 0.0
                if prev_pt is not None:
                    before += haversine_km(
                        prev_pt[0], prev_pt[1], route[i]["lat"], route[i]["lon"]
                    )
                    after += haversine_km(
                        prev_pt[0], prev_pt[1], route[j]["lat"], route[j]["lon"]
                    )
                if next_pt is not None:
                    before += haversine_km(
                        route[j]["lat"], route[j]["lon"], next_pt[0], next_pt[1]
                    )
                    after += haversine_km(
                        route[i]["lat"], route[i]["lon"], next_pt[0], next_pt[1]
                    )
                if after < before - 1e-5:
                    route[i : j + 1] = reversed(route[i : j + 1])
                    improved = True
    return route


def _separate_heavy_indoor(stops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reorders slightly so two heavy indoor stops are not back-to-back."""
    if len(stops) < 3:
        return stops
    out = list(stops)
    for i in range(len(out) - 1):
        if out[i]["heavy_indoor"] and out[i + 1]["heavy_indoor"]:
            for j in range(i + 2, len(out)):
                if not out[j]["heavy_indoor"]:
                    out[i + 1], out[j] = out[j], out[i + 1]
                    break
    return out


def _has_consecutive_heavy(seq: list[tuple[dict[str, Any], str | None]]) -> bool:
    for i in range(len(seq) - 1):
        if seq[i][0]["heavy_indoor"] and seq[i + 1][0]["heavy_indoor"]:
            return True
    return False


def _sequence_distance(seq: list[tuple[dict[str, Any], str | None]]) -> float:
    return sum(
        haversine_km(
            seq[i][0]["lat"],
            seq[i][0]["lon"],
            seq[i + 1][0]["lat"],
            seq[i + 1][0]["lon"],
        )
        for i in range(len(seq) - 1)
    )


def _refine_sequence_with_meals(
    seq: list[tuple[dict[str, Any], str | None]],
) -> list[tuple[dict[str, Any], str | None]]:
    """
    Minimizes full-day zigzag ratio by swapping or reversing sightseeing slots
    around fixed meal anchors (breakfast -> ... -> lunch -> ... -> dinner),
    preserving non-consecutive heavy indoor venues.
    """
    if len(seq) <= 3:
        return seq
    best = list(seq)
    best_dist = _sequence_distance(best)
    sight_indices = [i for i, (_, slot) in enumerate(best) if slot is None]
    if len(sight_indices) < 2:
        return best

    improved = True
    passes = 0
    while improved and passes < 30:
        improved = False
        passes += 1
        # Try pairwise swaps of any two sightseeing positions (keeps meals anchored)
        for a_pos in range(len(sight_indices)):
            for b_pos in range(a_pos + 1, len(sight_indices)):
                i, j = sight_indices[a_pos], sight_indices[b_pos]
                trial = list(best)
                trial[i], trial[j] = trial[j], trial[i]
                if _has_consecutive_heavy(trial):
                    continue
                d = _sequence_distance(trial)
                if d < best_dist - 1e-5:
                    best = trial
                    best_dist = d
                    improved = True
        # Also try reversing any meal-free contiguous sightseeing slice
        for i in range(1, len(best) - 1):
            for j in range(i + 1, len(best)):
                if any(slot is not None for _, slot in best[i : j + 1]):
                    continue
                trial = list(best)
                trial[i : j + 1] = reversed(trial[i : j + 1])
                if _has_consecutive_heavy(trial):
                    continue
                d = _sequence_distance(trial)
                if d < best_dist - 1e-5:
                    best = trial
                    best_dist = d
                    improved = True
    return best


def _assign_meals_globally(
    day_clusters: list[list[dict[str, Any]]],
    meal_pool: list[dict[str, Any]],
    hotel: dict[str, Any] | None,
) -> list[dict[str, dict[str, Any] | None]]:
    """
    Pre-assigns breakfast, lunch, and dinner across ALL days simultaneously
    by greedily matching shortest (day_reference, meal_candidate) pairs.
    Prevents early days from stealing nearby meals and forcing later days
    across town.
    """
    num_days = len(day_clusters)
    assigned: list[dict[str, dict[str, Any] | None]] = [
        {"breakfast": None, "lunch": None, "dinner": None} for _ in range(num_days)
    ]
    if not meal_pool:
        return assigned

    def _centroid(group: list[dict[str, Any]]) -> tuple[float, float]:
        if group:
            return (
                sum(p["lat"] for p in group) / len(group),
                sum(p["lon"] for p in group) / len(group),
            )
        if hotel is not None:
            return hotel["lat"], hotel["lon"]
        return 0.0, 0.0

    refs: list[dict[str, tuple[float, float]]] = []
    for cluster in day_clusters:
        ordered = _separate_heavy_indoor(_two_opt_order(cluster, hotel))
        split_idx = math.ceil(len(ordered) / 2)
        morning = ordered[:split_idx]
        afternoon = ordered[split_idx:]
        m_lat, m_lon = _centroid(morning)
        d_lat, d_lon = _centroid(ordered)
        a_lat, a_lon = _centroid(afternoon) if afternoon else (d_lat, d_lon)
        if hotel is not None and morning:
            b_ref = ((hotel["lat"] + m_lat) / 2.0, (hotel["lon"] + m_lon) / 2.0)
        elif hotel is not None:
            b_ref = (hotel["lat"], hotel["lon"])
        else:
            b_ref = (m_lat, m_lon)
        refs.append(
            {
                "breakfast": b_ref,
                "lunch": (d_lat, d_lon),
                "dinner": (a_lat, a_lon),
            }
        )

    used_ids: set[str] = set()
    # Pass 1: exact meal_type matches sorted globally by distance
    for slot in ("breakfast", "lunch", "dinner"):
        slot_meals = [m for m in meal_pool if m.get("inferred_meal_type") == slot]
        pairs: list[tuple[float, float, int, dict[str, Any]]] = []
        for d_idx in range(num_days):
            rlat, rlon = refs[d_idx][slot]
            for m in slot_meals:
                dist = haversine_km(rlat, rlon, m["lat"], m["lon"])
                pairs.append((dist, -(m["rating"] or 0.0), d_idx, m))
        pairs.sort(key=lambda t: (t[0], t[1], t[2], t[3]["name"]))
        for _, _, d_idx, m in pairs:
            if assigned[d_idx][slot] is None and m["id"] not in used_ids:
                assigned[d_idx][slot] = m
                used_ids.add(m["id"])

    # Pass 2: fill any remaining open slots with closest unused meal
    open_slots: list[tuple[float, float, int, str, dict[str, Any]]] = []
    for d_idx in range(num_days):
        for slot in ("breakfast", "lunch", "dinner"):
            if assigned[d_idx][slot] is not None:
                continue
            rlat, rlon = refs[d_idx][slot]
            for m in meal_pool:
                if m["id"] in used_ids:
                    continue
                dist = haversine_km(rlat, rlon, m["lat"], m["lon"])
                open_slots.append((dist, -(m["rating"] or 0.0), d_idx, slot, m))
    open_slots.sort(key=lambda t: (t[0], t[1], t[2], t[3], t[4]["name"]))
    for _, _, d_idx, slot, m in open_slots:
        if assigned[d_idx][slot] is None and m["id"] not in used_ids:
            assigned[d_idx][slot] = m
            used_ids.add(m["id"])

    return assigned


def _build_day_schedule(
    day_num: int,
    day_date: str | None,
    day_sights: list[dict[str, Any]],
    assigned_meals: dict[str, dict[str, Any] | None],
    hotel: dict[str, Any] | None,
    weather: dict[str, Any] | None,
    warnings: list[str],
) -> dict[str, Any]:
    ordered_sights = _separate_heavy_indoor(_two_opt_order(day_sights, hotel))

    # Split morning vs afternoon around midpoint while protecting heavy-indoor spacing
    split_idx = math.ceil(len(ordered_sights) / 2)
    morning_sights = ordered_sights[:split_idx]
    afternoon_sights = ordered_sights[split_idx:]

    breakfast = assigned_meals.get("breakfast")
    lunch = assigned_meals.get("lunch")
    dinner = assigned_meals.get("dinner")

    raw_sequence: list[tuple[dict[str, Any], str | None]] = []
    if breakfast:
        raw_sequence.append((breakfast, "breakfast"))
    else:
        warnings.append(
            f"Day {day_num}: No grounded breakfast candidate available; add a local cafe/bakery."
        )
    for s in morning_sights:
        raw_sequence.append((s, None))
    if lunch:
        raw_sequence.append((lunch, "lunch"))
    else:
        warnings.append(
            f"Day {day_num}: No grounded lunch candidate available; add a midday restaurant."
        )
    for s in afternoon_sights:
        raw_sequence.append((s, None))
    if dinner:
        raw_sequence.append((dinner, "dinner"))
    else:
        warnings.append(
            f"Day {day_num}: No grounded dinner candidate available; add an evening restaurant."
        )

    # Optimize full-day sweep including meal anchors to eliminate ping-pong routing
    raw_sequence = _refine_sequence_with_meals(raw_sequence)

    # Assign clock times respecting meal windows, opening hours, and transit legs
    stops_out: list[dict[str, Any]] = []
    prev_stop: dict[str, Any] | None = None
    cur_mins = 8 * 60 + 15
    last_meal_end: dict[str, int] = {}

    for idx, (poi, meal_slot) in enumerate(raw_sequence, start=1):
        leg = compute_transit_leg(prev_stop, poi)
        travel_min = leg["duration_mins"] if leg else 0
        arrival = cur_mins + travel_min

        if meal_slot == "breakfast":
            start = max(8 * 60, min(arrival, 8 * 60 + 45))
        elif meal_slot == "lunch":
            earliest_bio = last_meal_end.get("breakfast", 9 * 60) + MIN_MEAL_SPACING_MIN
            start = max(arrival, 12 * 60 + 30, earliest_bio)
        elif meal_slot == "dinner":
            earliest_bio = last_meal_end.get("lunch", 14 * 60) + MIN_MEAL_SPACING_MIN
            start = max(arrival, 19 * 60 + 15, earliest_bio)
        else:
            start = max(arrival, 9 * 60 + 15)
            if poi["fixed_mins"] is not None:
                start = max(arrival, poi["fixed_mins"])
            elif poi["open_mins"] is not None and start < poi["open_mins"]:
                start = poi["open_mins"]

        dur = poi["duration_min"]
        if meal_slot == "breakfast":
            dur = min(dur, 45)
        elif meal_slot == "lunch":
            dur = max(45, min(dur, 70))
        elif meal_slot == "dinner":
            dur = max(60, min(dur, 90))

        end = start + dur
        if not meal_slot and poi["close_mins"] is not None and end > poi["close_mins"]:
            warnings.append(
                f"Day {day_num}: '{poi['name']}' extends to {format_time(end)} past close {poi['close_time']}."
            )

        if meal_slot:
            last_meal_end[meal_slot] = end

        stop_obj = {
            "id": poi["id"],
            "order": idx,
            "name": poi["name"],
            "category": poi["category"],
            "lat": poi["lat"],
            "lon": poi["lon"],
            "start_time": format_time(start),
            "end_time": format_time(end),
            "duration_min": dur,
            "estimated_cost": round(poi["estimated_cost"], 2),
            "rating": poi["rating"],
            "open_time": poi["open_time"],
            "close_time": poi["close_time"],
            "indoor": poi["indoor"],
            "heavy_indoor": poi["heavy_indoor"],
            "must_see": poi["must_see"],
            "meal_type": meal_slot,
            "is_meal": bool(meal_slot),
            "is_fixed": bool(
                poi["fixed_mins"] is not None or poi["fixed_day"] is not None
            ),
            "neighborhood": poi["neighborhood"],
            "address": poi["address"],
            "notes": poi["notes"],
            "source": poi["source"],
            "url": poi["url"],
            "transit_from_previous": leg,
        }
        stops_out.append(stop_obj)
        prev_stop = stop_obj
        cur_mins = end + 10

    walking_km = round(
        sum(
            s["transit_from_previous"]["distance_km"]
            for s in stops_out
            if s["transit_from_previous"]
            and s["transit_from_previous"]["mode"] == "walk"
        ),
        2,
    )
    transit_km = round(
        sum(
            s["transit_from_previous"]["distance_km"]
            for s in stops_out
            if s["transit_from_previous"]
            and s["transit_from_previous"]["mode"] == "transit"
        ),
        2,
    )
    total_cost = round(sum(s["estimated_cost"] for s in stops_out), 2)
    coords = [(s["lat"], s["lon"]) for s in stops_out]
    zigzag = calculate_zigzag_ratio(coords)

    # Derive readable day theme from primary neighborhood / category
    hoods = [
        s["neighborhood"] for s in stops_out if s["neighborhood"] and not s["is_meal"]
    ]
    if hoods:
        theme = Counter(hoods).most_common(1)[0][0]
    else:
        cats = [s["category"].title() for s in stops_out if not s["is_meal"]]
        theme = " & ".join(dict.fromkeys(cats[:2])) if cats else "City Exploration"

    if weather and weather.get("indoor_preferred"):
        theme = f"{theme} (Rain-Smart)"

    return {
        "day": day_num,
        "date": day_date,
        "theme": theme,
        "weather": weather,
        "stops": stops_out,
        "stats": {
            "stop_count": len(stops_out),
            "walking_km": walking_km,
            "transit_km": transit_km,
            "total_distance_km": round(walking_km + transit_km, 2),
            "estimated_cost": total_cost,
            "zigzag_ratio": zigzag,
            "heavy_indoor_count": sum(1 for s in stops_out if s["heavy_indoor"]),
            "meal_count": sum(1 for s in stops_out if s["is_meal"]),
        },
    }


def optimize_trip(raw_input: dict[str, Any]) -> dict[str, Any]:
    """Runs the complete deterministic Paladio Lite optimization pipeline."""
    data = _validate_and_normalize(raw_input)
    num_days = data["days"]
    candidates = data["candidates"]

    sights = [c for c in candidates if not c["is_meal"]]
    meals = [c for c in candidates if c["is_meal"]]

    avg_meal_cost = (
        sum(m["estimated_cost"] for m in meals) / len(meals) if meals else 0.0
    )
    meal_reserve = avg_meal_cost * min(len(meals), num_days * 3)

    selected_sights, omitted = _select_sightseeing_budget(
        sights=sights,
        num_days=num_days,
        pace=data["pace"],
        budget=data["budget"],
        meal_reserve=meal_reserve,
    )

    weather_by_day: dict[int, dict[str, Any]] = {}
    for idx, w in enumerate(data["weather_forecast"], start=1):
        if idx <= num_days:
            weather_by_day[idx] = w

    day_clusters = _cluster_sights_into_days(selected_sights, num_days, weather_by_day)

    warnings: list[str] = []
    assigned_meals_by_day = _assign_meals_globally(day_clusters, meals, data["hotel"])
    days_out: list[dict[str, Any]] = []

    for day_idx in range(1, num_days + 1):
        day_date: str | None = None
        if data["start_date"] is not None:
            day_date = (
                data["start_date"] + datetime.timedelta(days=day_idx - 1)
            ).isoformat()
        weather = weather_by_day.get(day_idx)
        day_obj = _build_day_schedule(
            day_num=day_idx,
            day_date=day_date,
            day_sights=day_clusters[day_idx - 1],
            assigned_meals=assigned_meals_by_day[day_idx - 1],
            hotel=data["hotel"],
            weather=weather,
            warnings=warnings,
        )
        days_out.append(day_obj)

    end_date: str | None = None
    if data["start_date"] is not None:
        end_date = (
            data["start_date"] + datetime.timedelta(days=num_days - 1)
        ).isoformat()

    total_walk = round(sum(d["stats"]["walking_km"] for d in days_out), 2)
    total_transit = round(sum(d["stats"]["transit_km"] for d in days_out), 2)
    total_cost = round(sum(d["stats"]["estimated_cost"] for d in days_out), 2)
    total_stops = sum(d["stats"]["stop_count"] for d in days_out)
    avg_zigzag = round(
        sum(d["stats"]["zigzag_ratio"] for d in days_out) / max(1, len(days_out)), 3
    )

    cat_totals: dict[str, dict[str, Any]] = {}
    for d in days_out:
        for s in d["stops"]:
            key = s["category"].lower()
            entry = cat_totals.setdefault(key, {"count": 0, "total": 0.0})
            entry["count"] += 1
            entry["total"] = round(entry["total"] + s["estimated_cost"], 2)

    seed_str = "|".join(
        [
            data["destination"].lower(),
            data["start_date"].isoformat() if data["start_date"] else "",
            str(num_days),
            ",".join(sorted(c["name"] for c in candidates)),
        ]
    )
    trip_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"paladio-skill:{seed_str}"))
    mission_id = f"PLD-{trip_uuid.replace('-', '')[:8].upper()}"

    budget_variance: float | None = None
    if data["budget"] is not None:
        budget_variance = round(data["budget"] - total_cost, 2)
        if budget_variance < 0:
            warnings.append(
                f"Estimated cost ({total_cost:.2f} {data['currency']}) exceeds budget "
                f"({data['budget']:.2f} {data['currency']}) by {abs(budget_variance):.2f} {data['currency']}."
            )

    return {
        "trip_id": trip_uuid,
        "mission_id": mission_id,
        "title": data["title"],
        "destination": data["destination"],
        "start_date": data["start_date"].isoformat() if data["start_date"] else None,
        "end_date": end_date,
        "currency": data["currency"],
        "budget": data["budget"],
        "pace": data["pace"],
        "prompt": data["prompt"],
        "themes": data["themes"],
        "timezone": data["timezone"],
        "hotel": data["hotel"],
        "booking_anchors": data["booking_anchors"],
        "days": days_out,
        "summary": {
            "total_days": num_days,
            "total_stops": total_stops,
            "total_walking_km": total_walk,
            "total_transit_km": total_transit,
            "total_distance_km": round(total_walk + total_transit, 2),
            "estimated_cost": total_cost,
            "budget_variance": budget_variance,
            "avg_zigzag_ratio": avg_zigzag,
            "category_breakdown": cat_totals,
        },
        "warnings": warnings,
        "omitted_candidates": omitted,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Deterministically optimize a multi-day trip from grounded candidates JSON."
    )
    parser.add_argument("input", help="Path to candidates.json")
    parser.add_argument(
        "--output",
        "-o",
        default="itinerary.json",
        help="Path to write optimized itinerary.json",
    )
    args = parser.parse_args()

    try:
        with open(args.input, "r", encoding="utf-8") as f:
            raw = json.load(f)
        result = optimize_trip(raw)
    except (OSError, json.JSONDecodeError, OptimizerInputError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    summary = result["summary"]
    print(
        f"Optimized {result['destination']} ({summary['total_days']} days, "
        f"{summary['total_stops']} stops, walk {summary['total_walking_km']} km, "
        f"avg zigzag {summary['avg_zigzag_ratio']:.2f}, "
        f"est. {summary['estimated_cost']:.2f} {result['currency']}) -> {args.output}"
    )


if __name__ == "__main__":
    main()
