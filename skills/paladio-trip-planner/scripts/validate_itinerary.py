#!/usr/bin/env python3
"""
Universal Paladio Itinerary Realism Validator (Python 3.10+ stdlib only).

Dynamically evaluates any city, region, or travel plan on a 0-10 realism scale:
1. Route Efficiency & Walking Minimization (3.5 pts)
2. User Prompt & Intent Alignment (2.0 pts)
3. 3-Meal Biology & Cadence (2.0 pts)
4. Attraction Diversity & Anti-Fatigue (1.5 pts)
5. Operating Hours, Pacing & Feasibility (1.0 pt)

Supports optimize_trip.py JSON (`days[].stops`), Paladio backend JSON
(`days[].itinerary.path`), and Markdown itineraries.

Usage:
    python3 validate_itinerary.py itinerary.json [--prompt "user prompt"] [--json]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from typing import Any

HEAVY_INDOOR_CATEGORIES = {
    "museum",
    "gallery",
    "musée",
    "museo",
    "art gallery",
    "exhibition",
    "cathedral",
    "basilica",
    "indoor palace",
    "indoor historic site",
}

GENERIC_MEAL_KEYWORDS = {
    "breakfast",
    "lunch",
    "dinner",
    "brunch",
    "restaurant",
    "bistro",
    "café",
    "cafe",
    "trattoria",
    "osteria",
    "pizzeria",
    "ramen",
    "bakery",
    "boulangerie",
    "food market",
    "eatery",
    "diner",
    "gastropub",
    "tapas",
    "izakaya",
}

HIDDEN_GEM_KEYWORDS = {
    "hidden",
    "off the beaten",
    "local",
    "secret",
    "quiet",
    "obscure",
    "underrated",
    "authentic",
}

ICONIC_KEYWORDS = {
    "iconic",
    "famous",
    "must-see",
    "must see",
    "classic",
    "highlights",
    "first time",
    "first-time",
    "top",
    "landmark",
}

RELAXED_KEYWORDS = {"relaxed", "leisurely", "slow", "calm", "easy", "chill"}
PACKED_KEYWORDS = {"packed", "intense", "fast", "whirlwind", "busy", "everything"}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two points in kilometers."""
    r = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def calculate_zigzag_ratio(coords: list[tuple[float, float]]) -> float:
    """Computes actual_path_distance / 2-opt_lower_bound_distance."""
    n = len(coords)
    if n <= 3:
        return 1.0

    actual_dist = sum(
        haversine_km(coords[i][0], coords[i][1], coords[i + 1][0], coords[i + 1][1])
        for i in range(n - 1)
    )
    if actual_dist < 1e-4:
        return 1.0

    best_route = list(range(n))
    improved = True
    passes = 0
    while improved and passes < 50:
        improved = False
        passes += 1
        for i in range(1, n - 2):
            for j in range(i + 1, n - 1):
                cur_dist = haversine_km(
                    coords[best_route[i - 1]][0],
                    coords[best_route[i - 1]][1],
                    coords[best_route[i]][0],
                    coords[best_route[i]][1],
                ) + haversine_km(
                    coords[best_route[j]][0],
                    coords[best_route[j]][1],
                    coords[best_route[j + 1]][0],
                    coords[best_route[j + 1]][1],
                )
                new_dist = haversine_km(
                    coords[best_route[i - 1]][0],
                    coords[best_route[i - 1]][1],
                    coords[best_route[j]][0],
                    coords[best_route[j]][1],
                ) + haversine_km(
                    coords[best_route[i]][0],
                    coords[best_route[i]][1],
                    coords[best_route[j + 1]][0],
                    coords[best_route[j + 1]][1],
                )
                if new_dist < cur_dist - 1e-5:
                    best_route[i : j + 1] = reversed(best_route[i : j + 1])
                    improved = True

    opt_dist = sum(
        haversine_km(
            coords[best_route[k]][0],
            coords[best_route[k]][1],
            coords[best_route[k + 1]][0],
            coords[best_route[k + 1]][1],
        )
        for k in range(n - 1)
    )
    if opt_dist < 1e-4:
        return 1.0
    return max(1.0, actual_dist / opt_dist)


def parse_time_str(t_str: Any) -> int | None:
    """Parses 'HH:MM' into minutes since midnight."""
    if not t_str or not isinstance(t_str, str):
        return None
    match = re.search(r"(\d{1,2}):(\d{2})", t_str)
    if match:
        return int(match.group(1)) * 60 + int(match.group(2))
    return None


def format_minutes(mins: int | None) -> str:
    if mins is None:
        return "--:--"
    return f"{mins // 60:02d}:{mins % 60:02d}"


class ItineraryParser:
    """Parses optimize_trip JSON, Paladio backend JSON, or Markdown itineraries."""

    @staticmethod
    def parse(
        file_path: str, cli_prompt: str | None = None
    ) -> tuple[list[dict[str, Any]], str, str]:
        with open(file_path, "r", encoding="utf-8") as f:
            raw_text = f.read()
        try:
            data = json.loads(raw_text)
            return ItineraryParser.parse_json(data, cli_prompt)
        except json.JSONDecodeError:
            return ItineraryParser.parse_markdown(raw_text, cli_prompt)

    @staticmethod
    def parse_json(
        data: Any, cli_prompt: str | None = None
    ) -> tuple[list[dict[str, Any]], str, str]:
        days_out: list[dict[str, Any]] = []
        city = ""
        prompt = cli_prompt or ""

        if isinstance(data, dict):
            tc = data.get("travel_constraints") or {}
            city = (
                data.get("destination")
                or tc.get("destination_city")
                or tc.get("city")
                or data.get("city")
                or ""
            )
            if not prompt:
                prompt = data.get("prompt") or tc.get("prompt") or ""
            raw_days = data.get("days") or data.get("multi_day_itinerary") or []
            if not raw_days and "path" in data:
                raw_days = [{"day": 1, "path": data["path"]}]
        elif isinstance(data, list):
            raw_days = data
        else:
            raw_days = []

        for d_idx, day_obj in enumerate(raw_days):
            day_num = day_obj.get("day") or day_obj.get("day_number") or (d_idx + 1)
            raw_path = (
                day_obj.get("stops")
                or day_obj.get("path")
                or (day_obj.get("itinerary") or {}).get("path")
                or []
            )
            nodes = [
                n
                for n in (ItineraryParser._normalize_node(p) for p in raw_path)
                if n is not None
            ]

            flight_arr = day_obj.get("flight_arrival")
            flight_dep = day_obj.get("flight_departure")
            if isinstance(data, dict):
                anchors = (
                    (data.get("travel_constraints") or {}).get("booking_anchors")
                    or data.get("booking_anchors")
                    or {}
                )
                if not flight_arr and day_num == 1:
                    flight_arr = (anchors.get("outbound_flight") or {}).get(
                        "arrival_time"
                    )
                if not flight_dep and day_num == len(raw_days):
                    flight_dep = (anchors.get("return_flight") or {}).get(
                        "departure_time"
                    )

            days_out.append(
                {
                    "day_number": day_num,
                    "nodes": nodes,
                    "flight_arrival": flight_arr,
                    "flight_departure": flight_dep,
                }
            )

        return days_out, city, prompt

    @staticmethod
    def _normalize_node(p: Any) -> dict[str, Any] | None:
        if not isinstance(p, dict):
            return None
        poi = p.get("poi") if isinstance(p.get("poi"), dict) else p
        name = str(poi.get("name") or p.get("name") or "Unnamed Stop")
        cat = str(
            poi.get("category") or poi.get("type") or p.get("category") or ""
        ).upper()
        tax_cat = str(poi.get("taxonomy_category") or "").lower()

        loc = (
            poi.get("location")
            if isinstance(poi.get("location"), dict)
            else (p.get("location") if isinstance(p.get("location"), dict) else {})
        )
        lat = (
            loc.get("latitude")
            if loc.get("latitude") is not None
            else loc.get("lat")
            if loc.get("lat") is not None
            else poi.get("lat")
            if poi.get("lat") is not None
            else poi.get("latitude")
            if poi.get("latitude") is not None
            else p.get("lat")
        )
        lon = (
            loc.get("longitude")
            if loc.get("longitude") is not None
            else loc.get("lon")
            if loc.get("lon") is not None
            else poi.get("lon")
            if poi.get("lon") is not None
            else poi.get("longitude")
            if poi.get("longitude") is not None
            else p.get("lon")
        )

        if lat is None or lon is None:
            coord_match = re.search(r"\(\s*(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)\s*\)", name)
            if coord_match:
                lat = float(coord_match.group(1))
                lon = float(coord_match.group(2))

        arr = parse_time_str(
            p.get("scheduled_start") or p.get("arrival_time") or p.get("start_time")
        )
        dep = parse_time_str(
            p.get("scheduled_end") or p.get("departure_time") or p.get("end_time")
        )
        duration = p.get("duration_min") or p.get("duration") or poi.get("duration")
        if duration is None and arr is not None and dep is not None:
            duration = dep - arr
        elif duration is None:
            duration = 60

        name_low = name.lower()
        is_meal = bool(
            p.get("is_meal")
            or p.get("meal_type") in ("breakfast", "lunch", "dinner")
            or poi.get("is_meal_spot")
            or poi.get("is_breakfast_spot")
            or poi.get("is_lunch_spot")
            or poi.get("is_dinner_spot")
            or cat in ("RESTAURANT", "CAFE", "BAKERY", "FOOD", "EATERY")
            or any(w in name_low for w in GENERIC_MEAL_KEYWORDS)
        )
        is_heavy_indoor = bool(
            (not is_meal)
            and (
                p.get("heavy_indoor")
                or "MUSEUM" in cat
                or "GALLERY" in cat
                or (
                    tax_cat in ("art_culture", "history_heritage")
                    and any(w in name_low for w in HEAVY_INDOOR_CATEGORIES)
                )
                or any(w in name_low for w in HEAVY_INDOOR_CATEGORIES)
            )
        )

        transit = p.get("transit_from_previous") or {}
        transit_mode = transit.get(
            "mode", "walk" if (lat is not None and lon is not None) else "transit"
        )
        transit_duration = transit.get("duration_mins", 0)
        transit_dist_km = transit.get("distance_km")

        is_tier_1 = bool(
            p.get("must_see")
            or poi.get("is_tier_1")
            or str(poi.get("tier", "")).lower() in ("tier_1", "1")
            or poi.get("tier") == 1
            or (poi.get("score") or 0.0) >= 80.0
            or (poi.get("rating") or 0.0) >= 4.6
            or poi.get("is_mandatory")
        )

        return {
            "name": name,
            "category": cat,
            "taxonomy_category": tax_cat,
            "lat": float(lat) if lat is not None else None,
            "lon": float(lon) if lon is not None else None,
            "arr_mins": arr,
            "dep_mins": dep,
            "duration_mins": int(duration),
            "is_meal": is_meal,
            "meal_type": p.get("meal_type"),
            "is_heavy_indoor": is_heavy_indoor,
            "is_tier_1": is_tier_1,
            "score": poi.get("score"),
            "transit_mode": transit_mode,
            "transit_duration": transit_duration,
            "transit_dist_km": transit_dist_km,
            "earliest_time": p.get("open_time") or poi.get("earliest_time"),
            "latest_time": p.get("close_time") or poi.get("latest_time"),
        }

    @staticmethod
    def parse_markdown(
        md_text: str, cli_prompt: str | None = None
    ) -> tuple[list[dict[str, Any]], str, str]:
        days: list[dict[str, Any]] = []
        current_day: dict[str, Any] | None = None
        for line in md_text.splitlines():
            day_match = re.match(r"^\s*#{1,3}\s*Day\s*(\d+)", line, re.IGNORECASE)
            if day_match:
                current_day = {
                    "day_number": int(day_match.group(1)),
                    "nodes": [],
                    "flight_arrival": None,
                    "flight_departure": None,
                }
                days.append(current_day)
                continue
            if current_day is None:
                continue
            time_match = re.search(r"(\d{1,2}:\d{2})\s*[–\-—]\s*(\d{1,2}:\d{2})", line)
            if time_match:
                arr = parse_time_str(time_match.group(1))
                dep = parse_time_str(time_match.group(2))
                name = re.sub(r"^\s*[-*|\d.]+\s*", "", line)
                name = re.sub(r"\*+", "", name).strip()[:80]
                current_day["nodes"].append(
                    ItineraryParser._normalize_node(
                        {
                            "name": name,
                            "start_time": format_minutes(arr),
                            "end_time": format_minutes(dep),
                        }
                    )
                )
        return days, "", cli_prompt or ""


class UniversalRealismAuditor:
    """Scores a normalized multi-day itinerary on a 0-10 realism scale."""

    def __init__(
        self, days: list[dict[str, Any]], city: str = "", user_prompt: str = ""
    ) -> None:
        self.days = days
        self.city = city
        self.user_prompt = user_prompt
        self.strengths: list[str] = []
        self.flaws: list[dict[str, str]] = []
        self.day_metrics: list[dict[str, Any]] = []

    def audit(self) -> dict[str, Any]:
        route_score = self._score_route_efficiency()
        prompt_score = self._score_prompt_alignment()
        meal_score = self._score_meals()
        div_score = self._score_diversity_fatigue()
        hours_score = self._score_hours_pacing()

        total = round(
            max(
                0.0,
                min(
                    10.0,
                    route_score + prompt_score + meal_score + div_score + hours_score,
                ),
            ),
            1,
        )
        if total >= 9.0:
            verdict = "Masterclass (Pass)"
        elif total >= 7.5:
            verdict = "Realistic & Solid (Pass)"
        elif total >= 5.0:
            verdict = "Flawed (Requires Revision)"
        else:
            verdict = "Unrealistic / Unviable (Fail)"

        severity_rank = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
        self.flaws.sort(key=lambda f: severity_rank.get(f["severity"], 9))

        return {
            "score": total,
            "verdict": verdict,
            "city": self.city,
            "user_prompt": self.user_prompt,
            "dimension_scores": {
                "route_walking": round(route_score, 2),
                "prompt_intent": round(prompt_score, 2),
                "meals": round(meal_score, 2),
                "diversity_fatigue": round(div_score, 2),
                "hours_pacing": round(hours_score, 2),
            },
            "strengths": self.strengths,
            "flaws": self.flaws,
            "day_metrics": self.day_metrics,
        }

    def _score_route_efficiency(self) -> float:
        day_scores: list[float] = []
        for day in self.days:
            dnum = day["day_number"]
            nodes = day["nodes"]
            coords = [
                (n["lat"], n["lon"])
                for n in nodes
                if n["lat"] is not None and n["lon"] is not None
            ]
            zigzag = calculate_zigzag_ratio(coords)
            if zigzag <= 1.15:
                z_pts = 1.8
            elif zigzag <= 1.25:
                z_pts = 1.3
            elif zigzag <= 1.40:
                z_pts = 0.6
                self.flaws.append(
                    {
                        "severity": "HIGH",
                        "dimension": "Route Efficiency",
                        "issue": f"Day {dnum}: Noticeable backtracking (zigzag ratio {zigzag:.2f}).",
                    }
                )
            else:
                z_pts = 0.0
                self.flaws.append(
                    {
                        "severity": "CRITICAL",
                        "dimension": "Route Efficiency",
                        "issue": f"Day {dnum}: Severe ping-pong routing (zigzag ratio {zigzag:.2f}).",
                    }
                )

            leg_pts = 1.0
            total_walk_km = 0.0
            for i in range(1, len(nodes)):
                prev, cur = nodes[i - 1], nodes[i]
                if cur["transit_dist_km"] is not None:
                    dist_km = float(cur["transit_dist_km"])
                elif (
                    prev["lat"] is not None
                    and prev["lon"] is not None
                    and cur["lat"] is not None
                    and cur["lon"] is not None
                ):
                    dist_km = (
                        haversine_km(prev["lat"], prev["lon"], cur["lat"], cur["lon"])
                        * 1.28
                    )
                else:
                    dist_km = 0.0

                if cur["transit_mode"] == "walk":
                    total_walk_km += dist_km
                    walk_mins = (dist_km / 4.5) * 60.0
                    if walk_mins > 30:
                        leg_pts = max(0.0, leg_pts - 0.5)
                        self.flaws.append(
                            {
                                "severity": "HIGH",
                                "dimension": "Route Efficiency",
                                "issue": f"Day {dnum}: Long walk ({walk_mins:.0f} min) to '{cur['name']}' without transit.",
                            }
                        )
                    elif walk_mins > 20:
                        leg_pts = max(0.0, leg_pts - 0.3)
                        self.flaws.append(
                            {
                                "severity": "MEDIUM",
                                "dimension": "Route Efficiency",
                                "issue": f"Day {dnum}: Extended walk ({walk_mins:.0f} min) to '{cur['name']}'.",
                            }
                        )

            if total_walk_km <= 10.0:
                walk_pts = 0.7
            elif total_walk_km <= 13.0:
                walk_pts = 0.3
            else:
                walk_pts = 0.0
                self.flaws.append(
                    {
                        "severity": "CRITICAL",
                        "dimension": "Route Efficiency",
                        "issue": f"Day {dnum}: Excessive daily walking distance ({total_walk_km:.1f} km).",
                    }
                )

            self.day_metrics.append(
                {
                    "day": dnum,
                    "zigzag_ratio": round(zigzag, 2),
                    "walking_km": round(total_walk_km, 2),
                    "stop_count": len(nodes),
                }
            )
            day_scores.append(z_pts + leg_pts + walk_pts)

        avg = sum(day_scores) / max(1, len(day_scores))
        if avg >= 3.2:
            self.strengths.append(
                "Smooth, low-walking neighborhood clusters with minimal backtracking across days."
            )
        return avg

    def _score_prompt_alignment(self) -> float:
        score = 2.0
        prompt_low = self.user_prompt.lower()
        all_nodes = [n for d in self.days for n in d["nodes"]]
        sights = [n for n in all_nodes if not n["is_meal"]]
        avg_sights = len(sights) / max(1, len(self.days))

        if any(k in prompt_low for k in RELAXED_KEYWORDS) and avg_sights > 5.0:
            score -= 0.5
            self.flaws.append(
                {
                    "severity": "MEDIUM",
                    "dimension": "Prompt Alignment",
                    "issue": f"Pace mismatch: relaxed trip requested, but averages {avg_sights:.1f} sights/day.",
                }
            )
        if any(k in prompt_low for k in PACKED_KEYWORDS) and avg_sights < 3.0:
            score -= 0.4
            self.flaws.append(
                {
                    "severity": "MEDIUM",
                    "dimension": "Prompt Alignment",
                    "issue": f"Pace mismatch: packed trip requested, but averages only {avg_sights:.1f} sights/day.",
                }
            )

        tier1_count = sum(1 for n in sights if n["is_tier_1"])
        if any(k in prompt_low for k in ICONIC_KEYWORDS):
            if tier1_count >= len(self.days):
                self.strengths.append(
                    f"Strong delivery on iconic highlights ({tier1_count} must-see / top-rated anchors)."
                )
            else:
                score -= 0.5
                self.flaws.append(
                    {
                        "severity": "MEDIUM",
                        "dimension": "Prompt Alignment",
                        "issue": "Iconic highlights requested, but few top-rated anchor sights scheduled.",
                    }
                )
        elif any(k in prompt_low for k in HIDDEN_GEM_KEYWORDS):
            self.strengths.append(
                "Balanced curation tailored toward local atmosphere and neighborhood discoveries."
            )

        return max(0.0, score)

    def _score_meals(self) -> float:
        day_scores: list[float] = []
        for day in self.days:
            dnum = day["day_number"]
            meals = [n for n in day["nodes"] if n["is_meal"]]
            arr_f = parse_time_str(day.get("flight_arrival"))
            dep_f = parse_time_str(day.get("flight_departure"))

            need_breakfast = True
            need_lunch = True
            need_dinner = True
            if arr_f is not None:
                if arr_f >= 10 * 60:
                    need_breakfast = False
                if arr_f >= 13 * 60 + 30:
                    need_lunch = False
                if arr_f >= 20 * 60:
                    need_dinner = False
            if dep_f is not None:
                if dep_f <= 13 * 60:
                    need_lunch = False
                if dep_f <= 18 * 60:
                    need_dinner = False

            has_b = any(
                m["meal_type"] == "breakfast"
                or (
                    m["arr_mins"] is not None
                    and 6 * 60 <= m["arr_mins"] <= 10 * 60 + 30
                )
                for m in meals
            )
            has_l = any(
                m["meal_type"] == "lunch"
                or (
                    m["arr_mins"] is not None
                    and 11 * 60 + 30 <= m["arr_mins"] <= 15 * 60
                )
                for m in meals
            )
            has_d = any(
                m["meal_type"] == "dinner"
                or (m["arr_mins"] is not None and 18 * 60 <= m["arr_mins"] <= 22 * 60)
                for m in meals
            )

            s = 0.0
            if has_b or not need_breakfast:
                s += 0.5
            else:
                self.flaws.append(
                    {
                        "severity": "LOW",
                        "dimension": "3-Meal Biology",
                        "issue": f"Day {dnum}: Missing Breakfast (07:30-10:00).",
                    }
                )
            if has_l or not need_lunch:
                s += 0.8
            else:
                self.flaws.append(
                    {
                        "severity": "HIGH",
                        "dimension": "3-Meal Biology",
                        "issue": f"Day {dnum}: Missing Lunch (12:00-14:30).",
                    }
                )
            if has_d or not need_dinner:
                s += 0.7
            else:
                self.flaws.append(
                    {
                        "severity": "MEDIUM",
                        "dimension": "3-Meal Biology",
                        "issue": f"Day {dnum}: Missing Dinner (18:30-21:30).",
                    }
                )

            timed_meals = sorted(
                [m for m in meals if m["arr_mins"] is not None],
                key=lambda m: m["arr_mins"],
            )
            for i in range(1, len(timed_meals)):
                prev_end = timed_meals[i - 1]["dep_mins"] or (
                    timed_meals[i - 1]["arr_mins"] + 45
                )
                gap = timed_meals[i]["arr_mins"] - prev_end
                if gap < 180:
                    s -= 0.5
                    self.flaws.append(
                        {
                            "severity": "MEDIUM",
                            "dimension": "3-Meal Biology",
                            "issue": f"Day {dnum}: Meals spaced only {gap} min apart (< 180 min).",
                        }
                    )
            day_scores.append(max(0.0, s))

        avg = sum(day_scores) / max(1, len(day_scores))
        if avg >= 1.9:
            self.strengths.append(
                "Consistent 3-meal daily cadence with healthy biological spacing (>= 180 min)."
            )
        return avg

    def _score_diversity_fatigue(self) -> float:
        day_scores: list[float] = []
        for day in self.days:
            dnum = day["day_number"]
            nodes = day["nodes"]
            heavy_count = sum(1 for n in nodes if n["is_heavy_indoor"])
            s = 1.5
            if heavy_count == 3:
                s -= 0.4
                self.flaws.append(
                    {
                        "severity": "HIGH",
                        "dimension": "Anti-Fatigue",
                        "issue": f"Day {dnum}: {heavy_count} heavy indoor venues scheduled (max recommended: 2).",
                    }
                )
            elif heavy_count >= 4:
                s -= 0.8
                self.flaws.append(
                    {
                        "severity": "CRITICAL",
                        "dimension": "Anti-Fatigue",
                        "issue": f"Day {dnum}: Museum burnout risk ({heavy_count} heavy indoor venues).",
                    }
                )

            for i in range(len(nodes) - 1):
                if nodes[i]["is_heavy_indoor"] and nodes[i + 1]["is_heavy_indoor"]:
                    s -= 0.5
                    self.flaws.append(
                        {
                            "severity": "MEDIUM",
                            "dimension": "Anti-Fatigue",
                            "issue": f"Day {dnum}: Consecutive heavy indoor stops ('{nodes[i]['name']}' -> '{nodes[i + 1]['name']}').",
                        }
                    )
            day_scores.append(max(0.0, s))

        avg = sum(day_scores) / max(1, len(day_scores))
        if avg >= 1.4:
            self.strengths.append(
                "Well-paced cultural mix preventing indoor museum fatigue."
            )
        return avg

    def _score_hours_pacing(self) -> float:
        score = 1.0
        for day in self.days:
            dnum = day["day_number"]
            for n in day["nodes"]:
                name = n["name"]
                dur = n["duration_mins"]
                arr = n["arr_mins"]
                dep = n["dep_mins"]
                earliest = parse_time_str(n["earliest_time"])
                latest = parse_time_str(n["latest_time"])

                if n["is_heavy_indoor"] and dur < 45:
                    score -= 0.3
                    self.flaws.append(
                        {
                            "severity": "MEDIUM",
                            "dimension": "Operating Hours & Pacing",
                            "issue": f"Day {dnum}: Rushed dwell time ({dur} min) at '{name}'.",
                        }
                    )
                if earliest is not None and arr is not None and arr < earliest:
                    idle = earliest - arr
                    if idle > 45:
                        score -= 0.3
                        self.flaws.append(
                            {
                                "severity": "HIGH",
                                "dimension": "Operating Hours & Pacing",
                                "issue": f"Day {dnum}: Arrives at '{name}' {idle} min before opening.",
                            }
                        )
                if latest is not None and dep is not None and dep > latest:
                    score -= 0.5
                    self.flaws.append(
                        {
                            "severity": "CRITICAL",
                            "dimension": "Operating Hours & Pacing",
                            "issue": f"Day {dnum}: Visit to '{name}' ends {format_minutes(dep)}, past close {format_minutes(latest)}.",
                        }
                    )
        return max(0.0, score)


def format_report(audit_result: dict[str, Any]) -> str:
    score = audit_result["score"]
    verdict = audit_result["verdict"]
    dim = audit_result["dimension_scores"]
    city = audit_result.get("city", "")
    header = f" ITINERARY REALISM SCORECARD{f' [{city.title()}]' if city else ''}: {score:.1f} / 10.0 — {verdict.upper()}"
    lines = [
        "=" * 68,
        header,
    ]
    if audit_result.get("user_prompt"):
        lines.append(f' User Intent / Prompt: "{audit_result["user_prompt"]}"')
    lines.extend(
        [
            "=" * 68,
            "",
            "### Dimension Breakdown",
            f"• 1. Route Efficiency & Walking Minimization: {dim['route_walking']:.1f} / 3.5 pts",
            f"• 2. User Prompt & Intent Alignment:          {dim['prompt_intent']:.1f} / 2.0 pts",
            f"• 3. 3-Meal Biology & Cadence:                {dim['meals']:.1f} / 2.0 pts",
            f"• 4. Attraction Diversity & Anti-Fatigue:     {dim['diversity_fatigue']:.1f} / 1.5 pts",
            f"• 5. Operating Hours, Pacing & Feasibility:   {dim['hours_pacing']:.1f} / 1.0 pt",
            "",
            "### Top Strongest Points",
        ]
    )
    if audit_result["strengths"]:
        lines.extend(f"  [+] {s}" for s in audit_result["strengths"][:4])
    else:
        lines.append("  (No standout strengths identified; review flaws below)")
    lines.append("")
    lines.append("### Diagnostics (Ranked by Severity)")
    if audit_result["flaws"]:
        for idx, f in enumerate(audit_result["flaws"], 1):
            lines.append(
                f"  [{idx}] [{f['severity']}] ({f['dimension']}): {f['issue']}"
            )
    else:
        lines.append(
            "  [✓] No realism flaws detected! Route is physically feasible and enjoyable."
        )
    lines.append("=" * 68)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Universally audit any travel itinerary on a 0-10 realism scale."
    )
    parser.add_argument("file", help="Path to itinerary file (.json or .md)")
    parser.add_argument(
        "--prompt",
        help="User travel intent or prompt string to check alignment against",
    )
    parser.add_argument("--city", help="Destination city name (optional)")
    parser.add_argument(
        "--json", action="store_true", help="Output raw JSON metrics instead of text"
    )
    args = parser.parse_args()

    if not os.path.exists(args.file):
        print(f"Error: File not found: {args.file}", file=sys.stderr)
        sys.exit(1)

    days, parsed_city, parsed_prompt = ItineraryParser.parse(args.file, args.prompt)
    if not days:
        print(
            f"Error: Could not extract any days or stops from {args.file}",
            file=sys.stderr,
        )
        sys.exit(1)

    auditor = UniversalRealismAuditor(
        days, args.city or parsed_city, args.prompt or parsed_prompt
    )
    results = auditor.audit()
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        print(format_report(results))
    sys.exit(0 if results["score"] >= 7.5 else 1)


if __name__ == "__main__":
    main()
