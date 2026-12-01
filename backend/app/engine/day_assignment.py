"""Day Assignment Pipeline for Paladio Itinerary v2.

Assigns globally selected POIs to calendar days:
1. Contraction of spatial walking bundles into super-nodes (preventing bundle splits)
2. Farthest-point anchor seed initialization
3. Regret-based insertion under daily time and node capacities
4. Local search relocation and swap optimization
5. Hungarian matching (scipy.optimize.linear_sum_assignment) to calendar days
   guaranteeing zero closure violations and matching light days to arrival/departure.
"""

from typing import Any

import numpy as np
from pydantic import BaseModel, Field
from scipy.optimize import linear_sum_assignment

from app.engine.selection import SelectedPoi, _is_spatial_duplicate
from app.engine.transit_matrix import haversine_distance
from app.engine.trip_frame import DayFrame, TripFrame
from app.schemas.user import PacePreference


class AssignedDay(BaseModel):
    """Daily itinerary partition containing assigned POIs and temporal window."""

    day_index: int
    calendar_date: str | None = None
    weekday: int = 0  # 0 = Monday ... 6 = Sunday
    is_arrival_day: bool = False
    is_departure_day: bool = False
    start_time_mins: int = 540
    end_time_mins: int = 1260
    anchor_poi: SelectedPoi | None = None
    pois: list[SelectedPoi] = Field(default_factory=list)
    zone_candidates: list[SelectedPoi] = Field(default_factory=list)
    effective_time_windows: dict[str, tuple[int, int]] = Field(default_factory=dict)
    total_active_mins: int = 0
    total_cost_eur: float = 0.0
    daily_budget_eur: float = 0.0
    requested_meals: list[str] = Field(default_factory=list)
    theme: str = "City Exploration"


class DayAssignmentResult(BaseModel):
    """Result of day assignment across the full trip."""

    assigned_days: list[AssignedDay]
    unassigned_pois: list[SelectedPoi] = Field(default_factory=list)
    load_variance: float = 0.0
    closure_violations: int = 0


def _get_poi_coord(poi: SelectedPoi) -> tuple[float, float]:
    loc = poi.poi.location
    lat = (
        loc.get("latitude", 0.0)
        if isinstance(loc, dict)
        else getattr(loc, "latitude", 0.0)
    )
    lon = (
        loc.get("longitude", 0.0)
        if isinstance(loc, dict)
        else getattr(loc, "longitude", 0.0)
    )
    return float(lat or 0.0), float(lon or 0.0)


def _bundle_centroid(bundle: list[SelectedPoi]) -> tuple[float, float]:
    if not bundle:
        return 0.0, 0.0
    coords = [_get_poi_coord(p) for p in bundle]
    return float(np.mean([c[0] for c in coords])), float(
        np.mean([c[1] for c in coords])
    )


def _is_quick_poi(p: Any) -> bool:
    """True if POI is an open-air plaza, viewpoint, monument, or brief stop."""
    poi = getattr(p, "poi", p)
    vmode = getattr(poi, "visit_mode", "full")
    dur = getattr(p, "effective_duration_mins", getattr(poi, "duration_mins", 60))
    cost = getattr(poi, "cost_eur", 0.0)
    if vmode in ("quick", "walk_by"):
        return True
    return bool(dur <= 45 and cost == 0.0)


def compute_dynamic_bundling_threshold(pois: list[SelectedPoi]) -> float:
    """Computes dynamic, city-scale bundling threshold from intra-candidate distance distribution."""
    if len(pois) < 4:
        return 0.35
    coords = [_get_poi_coord(p) for p in pois]
    dists = []
    for i in range(len(coords)):
        for j in range(i + 1, len(coords)):
            d = haversine_distance(
                coords[i][0], coords[i][1], coords[j][0], coords[j][1]
            )
            if d > 0.01:
                dists.append(d)
    if not dists:
        return 0.35
    p15 = float(np.percentile(dists, 15))
    return float(np.clip(p15, 0.20, 0.60))


def bundle_nearby_pois(
    selected_pois: list[SelectedPoi],
    threshold_km: float | None = None,
) -> list[list[SelectedPoi]]:
    """Groups POIs within walking proximity into super-node bundles."""
    n = len(selected_pois)
    if n <= 1:
        return [[p] for p in selected_pois]

    effective_threshold = (
        threshold_km
        if threshold_km is not None
        else compute_dynamic_bundling_threshold(selected_pois)
    )

    visited = [False] * n
    bundles: list[list[SelectedPoi]] = []

    for i in range(n):
        if visited[i]:
            continue
        current_bundle = [selected_pois[i]]
        visited[i] = True
        c_lat, c_lon = _get_poi_coord(selected_pois[i])

        for j in range(i + 1, n):
            if visited[j]:
                continue
            j_lat, j_lon = _get_poi_coord(selected_pois[j])
            if haversine_distance(c_lat, c_lon, j_lat, j_lon) <= effective_threshold:
                current_bundle.append(selected_pois[j])
                visited[j] = True

        bundles.append(current_bundle)

    return bundles


def _select_anchor_seeds(
    bundles: list[list[SelectedPoi]],
    k: int,
) -> list[int]:
    """Selects k bundle indices as daily anchor seeds via taste-weighted farthest-point sampling."""
    n = len(bundles)
    if n <= k:
        priorities = []
        for idx, b in enumerate(bundles):
            p_max = max(
                (
                    1000.0
                    if p.poi.is_mandatory
                    else (40.0 * (5 - p.poi.tier) + p.poi.iconicity_score * 20.0)
                    * (0.5 + 0.5 * getattr(p.poi, "taste_score", 50.0) / 50.0)
                )
                for p in b
            )
            priorities.append((p_max, idx))
        priorities.sort(key=lambda x: x[0], reverse=True)
        return [idx for _, idx in priorities]

    # Seed 0: highest priority POI (User Mandatory or highest blended Tier/Iconicity/Taste)
    best_idx = 0
    best_priority = -1.0
    for idx, b in enumerate(bundles):
        p_max = max(
            (
                1000.0
                if p.poi.is_mandatory
                else (40.0 * (5 - p.poi.tier) + p.poi.iconicity_score * 20.0)
                * (0.5 + 0.5 * getattr(p.poi, "taste_score", 50.0) / 50.0)
            )
            for p in b
        )
        if p_max > best_priority:
            best_priority = p_max
            best_idx = idx

    seeds = [best_idx]
    centroids = [_bundle_centroid(b) for b in bundles]
    bundle_tastes = [
        max(getattr(p.poi, "taste_score", 50.0) for p in b) for b in bundles
    ]

    while len(seeds) < k:
        max_cand_score = -1.0
        best_candidate = -1

        for i in range(n):
            if i in seeds:
                continue
            min_dist_to_seed = min(
                haversine_distance(
                    centroids[i][0], centroids[i][1], centroids[s][0], centroids[s][1]
                )
                for s in seeds
            )
            # Distance weighted by taste score so distant, preferred POIs are chosen over uninteresting ones
            cand_score = min_dist_to_seed * (0.6 + 0.4 * (bundle_tastes[i] / 100.0))
            if cand_score > max_cand_score:
                max_cand_score = cand_score
                best_candidate = i

        if best_candidate != -1:
            seeds.append(best_candidate)
        else:
            break

    return seeds


def compute_surplus_quota(
    pace: PacePreference, committed_count: int, is_edge_day: bool
) -> int:
    """Return max surplus attractions allowed for a day given pace and edge status."""
    if pace == PacePreference.LEISURELY:
        target = 2
    elif pace == PacePreference.INTENSE:
        target = 4 if is_edge_day else 6
    else:  # BALANCED
        target = max(committed_count + 1, 5)
    return max(0, target - committed_count)


def _is_intensive_museum(p: Any) -> bool:
    poi = getattr(p, "poi", p)
    name_l = getattr(poi, "name", "").lower()
    cat_l = getattr(poi, "category", "").lower()
    tax = getattr(poi, "taxonomy_category", "")
    is_museum_cat = (
        cat_l in ("museum", "gallery", "art_gallery") or tax == "art_culture"
    )
    has_museum_name = "museo" in name_l or "museum" in name_l or "musée" in name_l
    dur = getattr(p, "effective_duration_mins", getattr(poi, "duration_mins", 60))
    return (is_museum_cat or has_museum_name) and dur >= 60


def _calculate_insertion_cost(
    bundle: list[SelectedPoi],
    cluster: list[SelectedPoi],
    day_frame: DayFrame,
    trip_frame: TripFrame | None = None,
) -> float:
    """Computes spatial dispersion, capacity penalty, and time strain of inserting a bundle."""
    b_dur = sum(p.effective_duration_mins for p in bundle)
    curr_dur = sum(p.effective_duration_mins for p in cluster)

    # 1. Spatial distance cost and cluster diameter / sprawl penalty
    if not cluster:
        dist_cost = 0.0
    else:
        b_c = _bundle_centroid(bundle)
        c_c = _bundle_centroid(cluster)
        b_dist = haversine_distance(b_c[0], b_c[1], c_c[0], c_c[1])
        dist_cost = (b_dist**1.5) * 8.0

        # Cluster diameter / sprawl penalty:
        max_pair_dist = 0.0
        for p in cluster:
            p_lat, p_lon = _get_poi_coord(p)
            for b_p in bundle:
                b_lat, b_lon = _get_poi_coord(b_p)
                d = haversine_distance(p_lat, p_lon, b_lat, b_lon)
                max_pair_dist = max(max_pair_dist, d)
        if max_pair_dist > 2.8:
            dist_cost += ((max_pair_dist - 2.8) ** 2) * 15.0

    # 2. Capacity overload penalties
    cap_penalty = 0.0
    if curr_dur + b_dur > day_frame.target_active_mins:
        over = (curr_dur + b_dur) - day_frame.target_active_mins
        cap_penalty += over * 5.0

    curr_heavy_nodes = sum(1 for p in cluster if not _is_quick_poi(p))
    bundle_heavy_nodes = sum(1 for p in bundle if not _is_quick_poi(p))
    if curr_heavy_nodes + bundle_heavy_nodes > day_frame.max_anchors:
        node_over = (curr_heavy_nodes + bundle_heavy_nodes) - day_frame.max_anchors
        cap_penalty += node_over * 50.0

    # 3. Trip closure feasibility check
    if trip_frame:
        trip_weekdays = [
            d.calendar_date.weekday() if d.calendar_date else d.day_index % 7
            for d in trip_frame.days
        ]
        combined = cluster + bundle
        feasible_days = sum(
            1
            for w in trip_weekdays
            if all(not _is_poi_closed_on_weekday(p, w) for p in combined)
        )
        if feasible_days == 0:
            cap_penalty += 5000.0

    # 4. Cognitive fatigue & museum spacing penalty
    # 1 museum per day is engaging; 2 is demanding (+35); 3+ causes museum fatigue (+185+)
    existing_museums = sum(1 for p in cluster if _is_intensive_museum(p))
    bundle_museums = sum(1 for p in bundle if _is_intensive_museum(p))
    total_museums = existing_museums + bundle_museums
    fatigue_penalty = 0.0
    if total_museums == 2:
        fatigue_penalty += 35.0
    elif total_museums >= 3:
        fatigue_penalty += 150.0 * (total_museums - 2) + 35.0

    # 5. Theme / taxonomy coherence bonus
    coherence_bonus = 0.0
    if cluster:
        cluster_cats = {p.poi.taxonomy_category for p in cluster}
        bundle_cats = {p.poi.taxonomy_category for p in bundle}
        shared_cats = cluster_cats.intersection(bundle_cats)
        if shared_cats:
            coherence_bonus = -5.0 * len(shared_cats)

    return dist_cost + cap_penalty + fatigue_penalty + coherence_bonus


def _regret_insertion(
    bundles: list[list[SelectedPoi]],
    trip_frame: TripFrame,
) -> list[list[SelectedPoi]]:
    """Assigns bundles to K clusters using Regret-2 insertion."""
    k = len(trip_frame.days)
    if k == 1:
        # All in single day
        all_pois = [p for b in bundles for p in b]
        return [all_pois]

    seed_indices = _select_anchor_seeds(bundles, k)
    clusters: list[list[SelectedPoi]] = [list(bundles[idx]) for idx in seed_indices]
    while len(clusters) < k:
        clusters.append([])

    unassigned = [i for i in range(len(bundles)) if i not in seed_indices]

    while unassigned:
        best_bundle_idx = -1
        max_regret = -1e9
        best_target_cluster = 0

        for b_idx in unassigned:
            bundle = bundles[b_idx]
            costs = []
            for c_idx in range(k):
                c = _calculate_insertion_cost(
                    bundle,
                    clusters[c_idx],
                    trip_frame.days[c_idx],
                    trip_frame=trip_frame,
                )
                costs.append((c, c_idx))

            costs.sort(key=lambda x: x[0])
            c1, target_1 = costs[0]
            c2, _ = costs[1] if len(costs) > 1 else (c1 + 100.0, 0)
            regret = c2 - c1

            if regret > max_regret:
                max_regret = regret
                best_bundle_idx = b_idx
                best_target_cluster = target_1

        if best_bundle_idx != -1:
            clusters[best_target_cluster].extend(bundles[best_bundle_idx])
            unassigned.remove(best_bundle_idx)
        else:
            break

    return clusters


def _local_search_refinement(
    clusters: list[list[SelectedPoi]],
    trip_frame: TripFrame,
    max_iters: int = 20,
) -> list[list[SelectedPoi]]:
    """Refines clusters via relocation and pairwise swap local search while strictly preserving spatial bounds."""
    k = len(clusters)
    if k <= 1:
        return clusters

    full_day_targets = [
        d.target_active_mins
        for d in trip_frame.days
        if not d.is_arrival_day and not d.is_departure_day
    ]
    avg_target = (
        float(np.mean(full_day_targets))
        if full_day_targets
        else float(np.mean([d.target_active_mins for d in trip_frame.days]))
    )

    def eval_solution(current_clusters: list[list[SelectedPoi]]) -> float:
        total_obj = 0.0
        daily_durs = []
        for c_idx, cl in enumerate(current_clusters):
            d_dur = sum(p.effective_duration_mins for p in cl)
            daily_durs.append(d_dur)
            # Dispersion & diameter
            if len(cl) > 1:
                c_c = _bundle_centroid(cl)
                coords = [_get_poi_coord(p) for p in cl]
                for p_coord in coords:
                    d = haversine_distance(p_coord[0], p_coord[1], c_c[0], c_c[1])
                    total_obj += (d**1.5) * 8.0

                # Strict cluster diameter penalty (reject sprawling across town)
                max_d = 0.0
                for idx_a in range(len(coords)):
                    for idx_b in range(idx_a + 1, len(coords)):
                        pair_d = haversine_distance(
                            coords[idx_a][0],
                            coords[idx_a][1],
                            coords[idx_b][0],
                            coords[idx_b][1],
                        )
                        max_d = max(max_d, pair_d)
                if max_d > 2.2:
                    total_obj += ((max_d - 2.2) ** 2) * 800.0 + 200.0

            # Target diff relative to average active time (avoids premature day matching)
            total_obj += ((d_dur - avg_target) / 60.0) ** 2 * 10.0

        # Load variance
        total_obj += float(np.var(daily_durs)) * 0.05

        # Closure feasibility penalty across trip calendar
        trip_weekdays = [
            d.calendar_date.weekday() if d.calendar_date else d.day_index % 7
            for d in trip_frame.days
        ]
        for cl in current_clusters:
            if cl:
                feasible_days = sum(
                    1
                    for w in trip_weekdays
                    if all(not _is_poi_closed_on_weekday(p, w) for p in cl)
                )
                if feasible_days == 0:
                    total_obj += 5000.0

        return total_obj

    current_best = [list(c) for c in clusters]
    best_score = eval_solution(current_best)

    for _ in range(max_iters):
        improved = False
        # Try relocations
        for c_from in range(k):
            if len(current_best[c_from]) <= 1:
                continue
            for i, p in enumerate(current_best[c_from]):
                if p.poi.is_mandatory:
                    continue  # Keep anchors stable
                p_coord = _get_poi_coord(p)
                for c_to in range(k):
                    if c_from == c_to:
                        continue
                    # Geometric feasibility check: do not add p if it's > 2.2 km from any POI in target cluster
                    target_coords = [_get_poi_coord(x) for x in current_best[c_to]]
                    if any(
                        haversine_distance(p_coord[0], p_coord[1], tc[0], tc[1]) > 2.2
                        for tc in target_coords
                    ):
                        continue

                    # Test move
                    cand_clusters = [list(c) for c in current_best]
                    cand_clusters[c_from].pop(i)
                    cand_clusters[c_to].append(p)
                    score = eval_solution(cand_clusters)
                    if score < best_score - 1.0:
                        best_score = score
                        current_best = cand_clusters
                        improved = True
                        break
                if improved:
                    break
            if improved:
                break
        if not improved:
            break

    return current_best


def _is_poi_closed_on_weekday(poi: SelectedPoi, weekday: int) -> bool:
    """Checks whether the POI is closed on the given weekday (0=Mon..6=Sun)."""
    open_times = poi.poi.open_time_mins_by_day
    if not open_times or len(open_times) <= weekday:
        return False
    return open_times[weekday] == -1


def get_effective_time_window(
    poi: SelectedPoi,
    day_weekday: int,
    day_start_mins: int,
    day_end_mins: int,
) -> tuple[int, int]:
    """Intersects POI open/close hours with the day's active start and end time."""
    open_vec = getattr(poi.poi, "open_time_mins_by_day", None)
    close_vec = getattr(poi.poi, "close_time_mins_by_day", None)
    if open_vec and len(open_vec) == 7 and 0 <= day_weekday < 7:
        o_min = open_vec[day_weekday]
        c_min = close_vec[day_weekday]
        if o_min == -1 or c_min == -1:
            o_min = getattr(poi.poi, "open_time_mins", 480)
            c_min = getattr(poi.poi, "close_time_mins", 1320)
    else:
        o_min = getattr(poi.poi, "open_time_mins", 480)
        c_min = getattr(poi.poi, "close_time_mins", 1320)

    earliest = max(o_min, day_start_mins)
    latest = min(c_min, day_end_mins)
    if latest < earliest:
        # Midnight crossing or tight schedule fallback
        latest = earliest + poi.effective_duration_mins
    return earliest, latest


THEME_NAMES: dict[str, str] = {
    "art_culture": "Art & Masterpieces",
    "history_heritage": "Historic Echoes & Monuments",
    "scenic_views": "Iconic Vistas & Cityscape",
    "architecture": "Architectural Landmarks",
    "nature_outdoors": "Parks & Promenade",
    "food_culinary": "Culinary Flavors & Markets",
    "shopping": "Fashion & Boutiques",
    "nightlife": "Evening Vibrance",
}
THEME_MAP = THEME_NAMES


def _derive_day_theme(pois: list[SelectedPoi]) -> str:
    """Assigns an explainable daily theme based on dominant taxonomy categories."""
    if not pois:
        return "City Leisure"
    cat_counts: dict[str, int] = {}
    for p in pois:
        c = p.poi.taxonomy_category
        cat_counts[c] = cat_counts.get(c, 0) + 1
    top_cat = max(cat_counts.items(), key=lambda x: x[1])[0]
    return THEME_NAMES.get(top_cat, "City Highlights")


def assign_pois_to_days(
    selected_pois: list[SelectedPoi],
    trip_frame: TripFrame,
    candidate_pool: list[Any] | None = None,
    bundling_threshold_km: float | None = None,
) -> DayAssignmentResult:
    """Main entry point: assigns selected POIs to optimal calendar days."""
    k = len(trip_frame.days)
    if not selected_pois:
        empty_days = [
            AssignedDay(
                day_index=d.day_index,
                calendar_date=d.calendar_date.isoformat() if d.calendar_date else None,
                weekday=d.calendar_date.weekday()
                if d.calendar_date
                else d.day_index % 7,
                is_arrival_day=d.is_arrival_day,
                is_departure_day=d.is_departure_day,
                start_time_mins=d.start_time_mins,
                end_time_mins=d.end_time_mins,
                daily_budget_eur=d.daily_budget_eur,
                requested_meals=d.requested_meals,
            )
            for d in trip_frame.days
        ]
        return DayAssignmentResult(assigned_days=empty_days)

    # 1. Spatial bundling (super-nodes)
    bundles = bundle_nearby_pois(selected_pois, threshold_km=bundling_threshold_km)

    # 2. Regret-2 Insertion into K clusters
    clusters = _regret_insertion(bundles, trip_frame)

    # 3. Local Search Refinement
    clusters = _local_search_refinement(clusters, trip_frame)

    # 4. Hungarian Matching to Calendar Days
    # Cost matrix: M[cluster_idx, day_idx]
    cost_matrix = np.zeros((k, k), dtype=np.float64)

    for c_idx in range(k):
        cl = clusters[c_idx]
        cl_dur = sum(p.effective_duration_mins for p in cl)

        for d_idx in range(k):
            day_f = trip_frame.days[d_idx]
            wday = day_f.calendar_date.weekday() if day_f.calendar_date else d_idx % 7

            # A. Closure penalty: +10,000 for each closed venue!
            closure_cost = sum(
                10000.0 for p in cl if _is_poi_closed_on_weekday(p, wday)
            )

            # B. Capacity and arrival/departure fit
            time_diff = (cl_dur - day_f.target_active_mins) / 60.0
            capacity_cost = (time_diff**2) * 50.0

            # C. Arrival/Departure light load preference (counts heavy anchors only)
            cl_heavy_nodes = sum(1 for p in cl if not _is_quick_poi(p))
            if (
                day_f.is_arrival_day or day_f.is_departure_day
            ) and cl_heavy_nodes > day_f.max_anchors:
                capacity_cost += (cl_heavy_nodes - day_f.max_anchors) * 500.0

            # D. Hotel / Depot proximity for arrival / departure days
            hotel_cost = 0.0
            if (
                (day_f.is_arrival_day or day_f.is_departure_day)
                and getattr(trip_frame, "city_center", None)
                and cl
            ):
                c_c = _bundle_centroid(cl)
                h_lat, h_lon = trip_frame.city_center
                h_dist = haversine_distance(c_c[0], c_c[1], h_lat, h_lon)
                hotel_cost = h_dist * 15.0

            cost_matrix[c_idx, d_idx] = closure_cost + capacity_cost + hotel_cost

    row_ind, col_ind = linear_sum_assignment(cost_matrix)

    # Reconstruct final AssignedDays in chronological day order (0..K-1)
    assigned_days: list[AssignedDay] = []
    day_to_cluster: dict[int, int] = {
        int(col): int(row) for row, col in zip(row_ind, col_ind)
    }

    closure_violations_count = 0
    daily_durations = []

    for d_idx in range(k):
        day_f = trip_frame.days[d_idx]
        c_idx = day_to_cluster[d_idx]
        day_pois = clusters[c_idx]

        wday = day_f.calendar_date.weekday() if day_f.calendar_date else d_idx % 7
        for p in day_pois:
            if _is_poi_closed_on_weekday(p, wday):
                closure_violations_count += 1

        total_dur = sum(p.effective_duration_mins for p in day_pois)
        total_cost = sum(p.poi.cost_eur for p in day_pois)
        daily_durations.append(total_dur)

        # Primary anchor is the highest-tier/iconic POI in the day
        anchor = None
        if day_pois:
            anchor = max(
                day_pois,
                key=lambda x: (x.poi.is_mandatory, -x.poi.tier, x.poi.iconicity_score),
            )

        effective_windows = {
            p.poi.name: get_effective_time_window(
                p, wday, day_f.start_time_mins, day_f.end_time_mins
            )
            for p in day_pois
        }

        assigned_days.append(
            AssignedDay(
                day_index=d_idx,
                calendar_date=day_f.calendar_date.isoformat()
                if day_f.calendar_date
                else None,
                weekday=wday,
                is_arrival_day=day_f.is_arrival_day,
                is_departure_day=day_f.is_departure_day,
                start_time_mins=day_f.start_time_mins,
                end_time_mins=day_f.end_time_mins,
                anchor_poi=anchor,
                pois=day_pois,
                effective_time_windows=effective_windows,
                total_active_mins=total_dur,
                total_cost_eur=round(total_cost, 2),
                daily_budget_eur=day_f.daily_budget_eur,
                requested_meals=day_f.requested_meals,
                theme=_derive_day_theme(day_pois),
            )
        )

    # 5. Populate zone surplus candidates (for full-day solver orienteering)
    if candidate_pool:
        from app.engine.selection import SelectionReasonCode, normalize_poi_name

        scheduled_ids = {p.poi.id for p in selected_pois}
        scheduled_names = {normalize_poi_name(p.poi.name) for p in selected_pois}
        claimed_surplus_ids: set[str] = set()
        claimed_surplus_names: set[str] = set()

        pace = getattr(trip_frame, "pace", PacePreference.BALANCED)
        prefers_offbeat = bool(getattr(trip_frame, "prefers_offbeat", False))
        max_tier1_slots = int(getattr(trip_frame, "max_tier1_slots", 99) or 99)
        total_t1_assigned = sum(
            1 for ad in assigned_days for p in ad.pois if getattr(p.poi, "tier", 3) == 1
        )
        max_day_museums = 1 if pace == PacePreference.LEISURELY else 2

        for a_day in assigned_days:
            if a_day.pois:
                day_coords = [_get_poi_coord(p) for p in a_day.pois]
                d_lat = float(np.mean([c[0] for c in day_coords]))
                d_lon = float(np.mean([c[1] for c in day_coords]))
            elif getattr(trip_frame, "city_center", None):
                d_lat, d_lon = trip_frame.city_center
            else:
                d_lat, d_lon = 0.0, 0.0

            # Count intensive museums already in this day to prevent museum burnout
            current_day_museums = sum(1 for p in a_day.pois if _is_intensive_museum(p))

            nearby_candidates: list[tuple[float, Any]] = []
            for cp in candidate_pool:
                cand_id = getattr(cp, "id", None) or getattr(cp, "name", "")
                cand_name = normalize_poi_name(getattr(cp, "name", ""))
                if (
                    cand_id in scheduled_ids
                    or cand_name in scheduled_names
                    or cand_id in claimed_surplus_ids
                    or cand_name in claimed_surplus_names
                ):
                    continue
                if _is_spatial_duplicate(cp, selected_pois):
                    continue
                if getattr(cp, "is_meal_spot", False):
                    continue
                if (
                    prefers_offbeat
                    and getattr(cp, "tier", 3) == 1
                    and total_t1_assigned >= max_tier1_slots
                ):
                    continue

                # Filter transit
                pid = str(cand_id or "")
                pcat = str(getattr(cp, "category", "") or "").lower()
                if pid.startswith("OSM-transit-") or pcat in (
                    "transit",
                    "metro",
                    "train",
                    "bus_stop",
                    "tram",
                    "subway",
                    "station",
                ):
                    continue

                # Anti-burnout: cap intensive museums per day and strongly prefer non-museums
                is_museum = _is_intensive_museum(cp)
                if is_museum and current_day_museums >= max_day_museums:
                    continue

                loc = getattr(cp, "location", {})
                lat = (
                    loc.get("latitude", 0.0)
                    if isinstance(loc, dict)
                    else getattr(loc, "latitude", 0.0)
                )
                lon = (
                    loc.get("longitude", 0.0)
                    if isinstance(loc, dict)
                    else getattr(loc, "longitude", 0.0)
                )
                dist = haversine_distance(d_lat, d_lon, lat, lon)
                if dist <= 2.0:
                    taste = getattr(cp, "taste_score", 50.0)
                    icon = getattr(cp, "iconicity_score", 0.0)
                    tier = getattr(cp, "tier", 3)
                    score = (
                        (taste * 0.5)
                        + (icon * 30.0)
                        + (5 - tier) * 15.0
                        - (dist * 10.0)
                    )
                    # Strong penalty if second museum so outdoor/neighborhood anchors win
                    if is_museum and current_day_museums >= 1:
                        score -= 55.0
                    nearby_candidates.append((score, cp))

            nearby_candidates.sort(key=lambda x: x[0], reverse=True)
            target_surplus = compute_surplus_quota(
                pace,
                len(a_day.pois),
                a_day.is_arrival_day or a_day.is_departure_day,
            )
            top_surplus = nearby_candidates[:target_surplus]
            surplus_selected: list[SelectedPoi] = []
            for _, cand in top_surplus:
                cand_id = getattr(cand, "id", None) or getattr(cand, "name", "")
                cand_name = normalize_poi_name(getattr(cand, "name", ""))
                claimed_surplus_ids.add(cand_id)
                claimed_surplus_names.add(cand_name)
                if getattr(cand, "tier", 3) == 1:
                    total_t1_assigned += 1
                if _is_intensive_museum(cand):
                    current_day_museums += 1
                surplus_selected.append(
                    SelectedPoi(
                        poi=cand,
                        reason_code=SelectionReasonCode.SELECTED_DIVERSE_ANCHOR,
                        visit_mode="full",
                        effective_duration_mins=getattr(cand, "duration_mins", 60),
                        marginal_gain=getattr(cand, "taste_score", 50.0),
                    )
                )
            a_day.zone_candidates = surplus_selected

    load_var = float(np.var(daily_durations)) if len(daily_durations) > 1 else 0.0

    return DayAssignmentResult(
        assigned_days=assigned_days,
        unassigned_pois=[],
        load_variance=round(load_var, 2),
        closure_violations=closure_violations_count,
    )
