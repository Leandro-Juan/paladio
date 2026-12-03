import json
import os
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from app.db.models import TransitCacheModel, TransitCacheStatus, TripModel
from app.services.gtfs_resolver_service import GTFSResolverService
from app.services.osm_map_service import OSMMapService
from app.use_cases.upgrade_trip_transit import UpgradeTripTransitUseCase
from sqlalchemy import delete

pytestmark = [pytest.mark.slow, pytest.mark.live_integration]

VALHALLA_URL = os.getenv("VALHALLA_URL", "http://localhost:8002")


def is_valhalla_online() -> bool:
    env_url = os.getenv("VALHALLA_URL")
    if env_url:
        urls = [env_url.rstrip("/")]
    else:
        urls = [
            "http://127.0.0.1:8002",
            "http://localhost:8002",
            "http://valhalla:8002",
        ]
    for url in urls:
        try:
            resp = httpx.get(f"{url}/status", timeout=2.0)
            if resp.status_code == 200:
                return True
        except (httpx.HTTPError, OSError):
            continue
    return False


valhalla_required = pytest.mark.skipif(
    not is_valhalla_online(),
    reason=f"Valhalla server is not reachable at {VALHALLA_URL}",
)


@pytest.mark.asyncio
async def test_madrid_download_link_and_gtfs_resolution():
    """
    1. Downloading phase verification:
    Verify OSM download link for Madrid resolves to official Geofabrik server,
    is reachable, returns HTTP 200, and is a valid binary extract (>50MB).
    Verify GTFS feed URL for Madrid is mapped and valid.
    """
    url, filename = await OSMMapService.resolve_osm_pbf_url("Madrid")
    assert filename == "madrid-latest.osm.pbf"
    assert url == "https://download.geofabrik.de/europe/spain/madrid-latest.osm.pbf"

    # Verify live reachability
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        resp = await client.head(url)
        assert resp.status_code == 200
        assert "html" not in resp.headers.get("Content-Type", "").lower()
        content_len = int(resp.headers.get("Content-Length", 0))
        assert content_len > 50_000_000  # Madrid extract is ~84MB

    # Verify GTFS feed mapping
    gtfs_feed = await GTFSResolverService.resolve_gtfs_feed("madrid")
    assert gtfs_feed is not None
    assert gtfs_feed.download_url.startswith("https://")


@pytest.mark.asyncio
async def test_madrid_compilation_and_cache_state(db_session, monkeypatch, tmp_path):
    """
    2. Compilation phase verification:
    Verify that executing map ingestion and GTFS tasks updates cache
    state to READY and publishes events.
    """
    from app.tasks import build_city_gtfs_task

    monkeypatch.setenv("GTFS_BASE_DIR", str(tmp_path / "gtfs_feeds"))
    madrid_feed_dir = tmp_path / "gtfs_feeds" / "madrid"
    madrid_feed_dir.mkdir(parents=True, exist_ok=True)
    (madrid_feed_dir / "stops.txt").write_text(
        "stop_id,stop_name,stop_lat,stop_lon\n1,Sol,40.4168,-3.7038\n"
    )

    # Populate cache entry
    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "madrid")
    )
    await db_session.commit()
    cache_entry = TransitCacheModel(
        city="madrid",
        status=TransitCacheStatus.BUILDING.value,
        osm_status="READY",
        gtfs_status="BUILDING",
    )
    db_session.add(cache_entry)
    await db_session.commit()

    mock_container = MagicMock()
    mock_exec_res = MagicMock()
    mock_exec_res.exit_code = 0
    mock_exec_res.output = b"Success"
    mock_container.exec_run.return_value = mock_exec_res

    mock_docker = MagicMock()
    mock_docker.containers.get.return_value = mock_container

    real_exists = os.path.exists

    def mock_exists(p):
        if "valhalla" in str(p) or "timezones" in str(p) or "latest.osm.pbf" in str(p):
            return True
        return real_exists(p)

    with (
        patch("docker.from_env", return_value=mock_docker),
        patch("os.path.exists", side_effect=mock_exists),
        patch("os.path.getsize", return_value=1000000),
        patch("app.tasks.sanitize_gtfs_feed"),
        patch("app.tasks._async_update_transit_cache", new_callable=AsyncMock),
        patch("urllib.request.urlretrieve"),
        patch("zipfile.ZipFile"),
        patch("app.tasks.extract_gtfs_expiry", return_value=datetime.now(timezone.utc)),
        patch("redis.from_url") as mock_redis_factory,
    ):
        mock_redis = mock_redis_factory.return_value
        mock_redis.get.return_value = None
        mock_redis.lock.return_value.acquire.return_value = True
        mock_redis.lock.return_value.locked.return_value = False
        result = build_city_gtfs_task("madrid", trip_id="trip-madrid-test")
        assert result["status"] == "success"
        assert result["gtfs_status"] == "READY"

        # Verify publication of tiles ready event
        published_events = [
            json.loads(c.args[1])
            for c in mock_redis.publish.call_args_list
            if c.args and len(c.args) > 1
        ]
        ready_event = next(
            (e for e in published_events if e.get("event") == "TRANSIT_TILES_READY"),
            None,
        )
        assert ready_event is not None
        assert ready_event["city"] == "madrid"


@pytest.mark.asyncio
@valhalla_required
async def test_madrid_itinerary_upgrade_end_to_end(db_session):
    """
    3. Upgrading phase verification:
    Loads a multi-day Madrid itinerary with optimistic/estimated transit legs,
    runs UpgradeTripTransitUseCase, and verifies that all legs are upgraded with:
    - Real pedestrian/transit instructions and street maneuvers.
    - Preserved POI visitation order and original dwell times.
    - Dynamically cascading scheduled_start and scheduled_end timestamps.
    - Calculated transit passes and airport surcharges.
    """
    # Create sample Madrid trip with estimated legs
    madrid_trip_id = "test-madrid-trip-123"
    await db_session.execute(delete(TripModel).where(TripModel.id == madrid_trip_id))
    await db_session.commit()
    trip_data = {
        "days": [
            {
                "day": 1,
                "date": "2026-09-23",
                "itinerary": {
                    "path": [
                        {
                            "poi": {
                                "name": "The Westin Palace Madrid",
                                "category": "HOTEL",
                                "city": "Madrid",
                                "location": {"latitude": 40.4154, "longitude": -3.6946},
                            },
                            "scheduled_start": "08:00",
                            "scheduled_end": "09:00",
                        },
                        {
                            "poi": {
                                "name": "Puerta del Sol",
                                "category": "ATTRACTION",
                                "city": "Madrid",
                                "location": {"latitude": 40.4169, "longitude": -3.7038},
                            },
                            "scheduled_start": "09:15",
                            "scheduled_end": "10:00",
                            "transit_from_previous": {
                                "mode": "transit",
                                "cost_eur": 1.5,
                                "duration_mins": 15,
                                "cost_is_estimated": True,
                                "price_source": "estimated_city_transit_fare",
                                "steps": [
                                    {
                                        "type": "transit_board",
                                        "transit_line": "Transit",
                                        "instruction": "Board public transit towards Puerta del Sol",
                                        "duration_mins": 15,
                                    }
                                ],
                            },
                        },
                        {
                            "poi": {
                                "name": "Estadio Santiago Bernabéu",
                                "category": "ATTRACTION",
                                "city": "Madrid",
                                "location": {"latitude": 40.4530, "longitude": -3.6883},
                            },
                            "scheduled_start": "10:20",
                            "scheduled_end": "12:20",
                            "transit_from_previous": {
                                "mode": "transit",
                                "cost_eur": 1.5,
                                "duration_mins": 20,
                                "cost_is_estimated": True,
                                "price_source": "estimated_city_transit_fare",
                                "steps": [
                                    {
                                        "type": "transit_board",
                                        "transit_line": "Transit",
                                        "instruction": "Board public transit towards Estadio Santiago Bernabéu",
                                        "duration_mins": 20,
                                    }
                                ],
                            },
                        },
                        {
                            "poi": {
                                "name": "Estación de Atocha",
                                "category": "STATION",
                                "city": "Madrid",
                                "location": {"latitude": 40.4065, "longitude": -3.6908},
                            },
                            "scheduled_start": "12:45",
                            "scheduled_end": "13:30",
                            "transit_from_previous": {
                                "mode": "transit",
                                "cost_eur": 1.5,
                                "duration_mins": 25,
                                "cost_is_estimated": True,
                                "price_source": "estimated_city_transit_fare",
                                "steps": [
                                    {
                                        "type": "transit_board",
                                        "transit_line": "Transit",
                                        "instruction": "Board public transit towards Estación de Atocha",
                                        "duration_mins": 25,
                                    }
                                ],
                            },
                        },
                    ]
                },
            }
        ]
    }

    db_trip = TripModel(
        id=madrid_trip_id,
        destination="Madrid",
        start_date="2026-09-23T08:00:00.000Z",
        end_date="2026-09-24T20:00:00.000Z",
        itinerary_data=trip_data,
    )
    db_session.add(db_trip)
    await db_session.commit()

    # Execute upgrade use case
    use_case = UpgradeTripTransitUseCase(db_session)
    result = await use_case.execute(madrid_trip_id)

    assert result["status"] == "success"
    assert result["trip_id"] == madrid_trip_id

    upgraded_itin = result["itinerary_data"]
    day1 = upgraded_itin["days"][0]
    path = day1["itinerary"]["path"]

    # 1. Verify POI 0: Hotel departure
    assert path[0]["poi"]["name"] == "The Westin Palace Madrid"
    assert path[0]["scheduled_start"] == "08:00"
    assert path[0]["scheduled_end"] == "09:00"

    # 2. Verify POI 1: Puerta del Sol (short distance, ~800m walk)
    assert path[1]["poi"]["name"] == "Puerta del Sol"
    trans1 = path[1]["transit_from_previous"]
    assert trans1 is not None
    dur1 = trans1["duration_mins"]
    assert dur1 > 0
    from app.use_cases.upgrade_trip_transit import parse_time_to_minutes

    start1_m = parse_time_to_minutes(path[1]["scheduled_start"])
    end1_m = parse_time_to_minutes(path[1]["scheduled_end"])
    assert start1_m == 540 + dur1
    assert end1_m - start1_m == 45  # Dwell time strictly preserved

    # 3. Verify POI 2: Sol -> Bernabéu (FAR APART: ~4.5 km north, forces public transit)
    assert path[2]["poi"]["name"] == "Estadio Santiago Bernabéu"
    trans2 = path[2]["transit_from_previous"]
    assert trans2 is not None
    assert trans2["mode"] == "transit", (
        f"Expected transit for far-apart leg, got {trans2['mode']}"
    )
    # Verify exact Metro lines were boarded (Line 1, Line 10)
    transit_steps_2 = [s for s in trans2["steps"] if s.get("type") == "transit"]
    assert len(transit_steps_2) > 0, (
        "Expected transit boarding steps for Sol -> Bernabéu"
    )
    metro_lines_2 = [s.get("transit_line") for s in transit_steps_2]
    assert any(line in ["1", "10", "147"] for line in metro_lines_2), (
        f"Expected Madrid transit line (Metro 1, 10 or EMT Bus 147), got {metro_lines_2}"
    )
    assert trans2["cost_eur"] == 1.5
    assert not trans2["cost_is_estimated"]
    assert "crtm" in trans2["price_source"].lower()

    dur2 = trans2["duration_mins"]
    start2_m = parse_time_to_minutes(path[2]["scheduled_start"])
    end2_m = parse_time_to_minutes(path[2]["scheduled_end"])
    assert start2_m == end1_m + dur2
    assert end2_m - start2_m == 120  # Dwell time strictly preserved

    # 4. Verify POI 3: Bernabéu -> Atocha (FAR APART: ~6.0 km south, forces public transit)
    assert path[3]["poi"]["name"] == "Estación de Atocha"
    trans3 = path[3]["transit_from_previous"]
    assert trans3 is not None
    assert trans3["mode"] == "transit", (
        f"Expected transit for far-apart leg, got {trans3['mode']}"
    )
    transit_steps_3 = [s for s in trans3["steps"] if s.get("type") == "transit"]
    assert len(transit_steps_3) > 0, (
        "Expected transit boarding steps for Bernabéu -> Atocha"
    )
    metro_lines_3 = [s.get("transit_line") for s in transit_steps_3]
    assert any(line in ["1", "6", "10", "5", "203"] for line in metro_lines_3), (
        f"Expected Madrid transit line (Metro 1, 6, 10 or Bus 5, 203), got {metro_lines_3}"
    )
    assert trans3["cost_eur"] == 4.5
    assert trans3["airport_surcharge_eur"] == 3.0
    assert not trans3["cost_is_estimated"]
    assert "crtm" in trans3["price_source"].lower()

    dur3 = trans3["duration_mins"]
    start3_m = parse_time_to_minutes(path[3]["scheduled_start"])
    end3_m = parse_time_to_minutes(path[3]["scheduled_end"])
    assert start3_m == end2_m + dur3
    assert end3_m - start3_m == 45  # Dwell time strictly preserved

    # 5. Verify transit recommendation was computed
    assert "transit_recommendation" in day1["itinerary"]
    rec = day1["itinerary"]["transit_recommendation"]
    assert "type" in rec

    # 6. Verify database was updated
    refreshed_trip = await db_session.get(TripModel, madrid_trip_id)
    assert refreshed_trip.itinerary_data == upgraded_itin
