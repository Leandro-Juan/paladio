import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from app.db.models import TransitCacheModel, TransitCacheStatus, TripModel


@pytest.mark.asyncio
async def test_transit_status_by_city(async_client: AsyncClient, db_session):
    # Ensure clean state for test city
    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "valencia")
    )
    await db_session.commit()

    valencia_cache = TransitCacheModel(
        city="valencia",
        status=TransitCacheStatus.READY.value,
        osm_status="READY",
        gtfs_status="READY",
    )
    db_session.add(valencia_cache)
    await db_session.commit()

    res = await async_client.get("/api/trips/transit-status?city=Valencia")
    assert res.status_code == 200
    data = res.json()
    assert data["city"] == "valencia"
    assert data["gtfs_status"] == "READY"
    assert data["is_ready"] is True

    res_unknown = await async_client.get("/api/trips/transit-status?city=UnknownCity")
    assert res_unknown.status_code == 200
    data_unknown = res_unknown.json()
    assert data_unknown["city"] == "unknowncity"
    assert data_unknown["gtfs_status"] == "PENDING"
    assert data_unknown["is_ready"] is False


@pytest.mark.asyncio
async def test_transit_status_by_trip_id(async_client: AsyncClient, db_session):
    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "berlin")
    )
    await db_session.execute(
        delete(TripModel).where(TripModel.id == "test-trip-berlin")
    )
    await db_session.commit()

    berlin_cache = TransitCacheModel(
        city="berlin",
        status=TransitCacheStatus.BUILDING.value,
        osm_status="READY",
        gtfs_status="BUILDING",
    )
    db_session.add(berlin_cache)

    trip = TripModel(
        id="test-trip-berlin",
        destination="Berlin",
        start_date="2026-10-01",
        end_date="2026-10-05",
        itinerary_data={"days": []},
    )
    db_session.add(trip)
    await db_session.commit()

    res = await async_client.get("/api/trips/test-trip-berlin/transit-status")
    assert res.status_code == 200
    data = res.json()
    assert data["city"] == "berlin"
    assert data["gtfs_status"] == "BUILDING"
    assert data["is_ready"] is False

    res_404 = await async_client.get("/api/trips/non-existent-id/transit-status")
    assert res_404.status_code == 404


@pytest.mark.asyncio
async def test_transit_registry(async_client: AsyncClient, db_session):
    # Ensure madrid is compiled in test db
    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "madrid")
    )
    madrid_cache = TransitCacheModel(
        city="madrid",
        status=TransitCacheStatus.READY.value,
        osm_status="READY",
        gtfs_status="READY",
    )
    db_session.add(madrid_cache)
    await db_session.commit()

    res = await async_client.get("/api/trips/transit/registry")
    assert res.status_code == 200
    data = res.json()
    assert "has_active_process" in data
    assert "active_processes_count" in data
    assert "active_cities" in data
    assert "total_cities" in data
    assert "compiled_cities" in data
    assert "cities" in data
    assert len(data["cities"]) > 0

    # Registry must ONLY include compiled (READY) or downloading (BUILDING) cities
    city_names = [c["city"] for c in data["cities"]]
    assert "madrid" in city_names
    assert "valencia" in city_names
    assert "berlin" in city_names
    # Uncompiled / unmonitored cities must NOT be present
    assert "barcelona" not in city_names


@pytest.mark.live_integration
@pytest.mark.asyncio
async def test_trigger_city_gtfs_compile(async_client: AsyncClient, db_session):
    res = await async_client.post(
        "/api/trips/transit/compile",
        json={"city": "madrid"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["status"] in ["triggered", "queued"]
    assert data["city"] == "madrid"


@pytest.mark.asyncio
async def test_delete_compiled_gtfs(
    async_client: AsyncClient, db_session, monkeypatch, tmp_path
):
    temp_gtfs = tmp_path / "gtfs_feeds"
    city_dir = temp_gtfs / "sevilla"
    city_dir.mkdir(parents=True, exist_ok=True)
    dummy_stop = city_dir / "stops.txt"
    dummy_stop.write_text("stop_id,stop_name\n1,Test Stop\n")
    monkeypatch.setenv("GTFS_BASE_DIR", str(temp_gtfs))

    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "sevilla")
    )
    cache_record = TransitCacheModel(
        city="sevilla",
        status=TransitCacheStatus.READY.value,
        osm_status="READY",
        gtfs_status="READY",
    )
    db_session.add(cache_record)
    await db_session.commit()

    res = await async_client.delete("/api/trips/transit/sevilla")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "deleted"
    assert data["city"] == "sevilla"

    # Verify database record was deleted
    stmt = select(TransitCacheModel).where(TransitCacheModel.city == "sevilla")
    check_db = (await db_session.execute(stmt)).scalar_one_or_none()
    assert check_db is None

    # Verify GTFS directory was deleted
    assert not city_dir.exists()


@pytest.mark.asyncio
async def test_stop_active_compilation_and_clean(
    async_client: AsyncClient, db_session, monkeypatch, tmp_path
):
    temp_gtfs = tmp_path / "gtfs_feeds"
    city_dir = temp_gtfs / "bilbao"
    city_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GTFS_BASE_DIR", str(temp_gtfs))

    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "bilbao")
    )
    cache_record = TransitCacheModel(
        city="bilbao",
        status=TransitCacheStatus.BUILDING.value,
        osm_status="READY",
        gtfs_status="BUILDING",
    )
    db_session.add(cache_record)
    await db_session.commit()

    res = await async_client.delete("/api/trips/transit/bilbao")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "deleted"
    assert data["city"] == "bilbao"

    # Verify database record deleted
    stmt = select(TransitCacheModel).where(TransitCacheModel.city == "bilbao")
    check_db = (await db_session.execute(stmt)).scalar_one_or_none()
    assert check_db is None
    assert not city_dir.exists()


@pytest.mark.asyncio
async def test_transit_status_unavailable_stops_recompile(
    async_client: AsyncClient, db_session
):
    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "atlantis")
    )
    cache_record = TransitCacheModel(
        city="atlantis",
        status=TransitCacheStatus.UNAVAILABLE.value,
        osm_status="READY",
        gtfs_status="UNAVAILABLE",
        derived_status="UNAVAILABLE",
    )
    db_session.add(cache_record)
    await db_session.commit()

    # Verify transit status API returns UNAVAILABLE
    res_status = await async_client.get("/api/trips/transit-status?city=atlantis")
    assert res_status.status_code == 200
    data_status = res_status.json()
    assert data_status["city"] == "atlantis"
    assert data_status["gtfs_status"] == "UNAVAILABLE"
    assert data_status["is_ready"] is False

    # Verify compile request is rejected with unavailable message and not re-queued
    res_compile = await async_client.post(
        "/api/trips/transit/compile", json={"city": "atlantis"}
    )
    assert res_compile.status_code == 200
    data_compile = res_compile.json()
    assert data_compile["status"] == "unavailable"
    assert "cannot be downloaded" in data_compile["message"]


@pytest.mark.asyncio
async def test_city_storage_registry_and_delete_pois_preserves_trips(
    async_client: AsyncClient, db_session
):
    from app.db.models import AttractionModel, CityModel, TripModel

    # 1. Clean previous test items
    await db_session.execute(
        delete(AttractionModel).where(AttractionModel.id == "poi-storage-test-1")
    )
    await db_session.execute(
        delete(TripModel).where(TripModel.id == "trip-storage-test-1")
    )
    await db_session.execute(delete(CityModel).where(CityModel.id == "testville_es"))
    await db_session.commit()

    # 2. Seed city, attraction, and trip
    city_rec = CityModel(
        id="testville_es",
        name="Testville",
        country_code="ES",
        center_lat=40.0,
        center_lon=-3.0,
        bbox=[39.9, -3.1, 40.1, -2.9],
        timezone="UTC",
        currency="EUR",
    )
    db_session.add(city_rec)

    poi_rec = AttractionModel(
        id="poi-storage-test-1",
        city="testville",
        city_id="testville_es",
        name="Testville Monument",
        category="monument",
        category_id=1,
        location={"lat": 40.0, "lon": -3.0},
        scoring={"rating": 4.5},
        metadata_field={"source": "test"},
    )
    db_session.add(poi_rec)

    trip_rec = TripModel(
        id="trip-storage-test-1",
        destination="Testville",
        start_date="2027-04-01",
        end_date="2027-04-05",
        itinerary_data={"days": []},
    )
    db_session.add(trip_rec)
    await db_session.commit()

    # 3. Test registry returns full city data and disk/db storage metrics
    res_reg = await async_client.get("/api/trips/transit/registry")
    assert res_reg.status_code == 200
    data_reg = res_reg.json()
    assert data_reg["total_cities"] > 0
    assert "total_disk_bytes" in data_reg
    assert "total_db_bytes" in data_reg
    assert "total_storage_bytes" in data_reg

    testville_items = [c for c in data_reg["cities"] if c["city"] == "testville"]
    assert len(testville_items) == 1
    tv = testville_items[0]
    assert tv["display_name"] == "Testville"
    assert tv["country_code"] == "ES"
    assert tv["poi_count"] >= 1
    assert tv["poi_db_bytes"] > 0
    assert tv["total_storage_bytes"] > 0

    # 4. Delete POIs for testville
    res_del = await async_client.delete("/api/trips/pois/testville")
    assert res_del.status_code == 200
    data_del = res_del.json()
    assert data_del["status"] == "deleted"
    assert data_del["deleted_pois"] >= 1

    # Verify POI was removed
    stmt_poi = select(AttractionModel).where(AttractionModel.id == "poi-storage-test-1")
    assert (await db_session.execute(stmt_poi)).scalar_one_or_none() is None

    # Crucially verify trip was NOT removed and remains completely intact
    stmt_trip = select(TripModel).where(TripModel.id == "trip-storage-test-1")
    trip_check = (await db_session.execute(stmt_trip)).scalar_one_or_none()
    assert trip_check is not None
    assert trip_check.id == "trip-storage-test-1"

    # Clean up
    await db_session.execute(
        delete(TripModel).where(TripModel.id == "trip-storage-test-1")
    )
    await db_session.execute(delete(CityModel).where(CityModel.id == "testville_es"))
    await db_session.commit()


@pytest.mark.asyncio
async def test_non_ascii_city_transit_status_and_reason_code(
    async_client: AsyncClient, db_session
):
    """Verify non-ASCII cities (Wrocław, Łódź) use transliterated slugs consistently across API and DB."""
    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city.in_(["wroclaw", "lodz"]))
    )
    await db_session.execute(
        delete(TripModel).where(TripModel.id == "trip-wroclaw-i18n")
    )
    await db_session.commit()

    wroclaw_cache = TransitCacheModel(
        city="wroclaw",
        status=TransitCacheStatus.READY.value,
        osm_status="READY",
        gtfs_status="READY",
        derived_status="READY",
    )
    lodz_cache = TransitCacheModel(
        city="lodz",
        status=TransitCacheStatus.UNAVAILABLE.value,
        osm_status="READY",
        gtfs_status="UNAVAILABLE",
        derived_status="UNAVAILABLE",
        quality={"unavailable_reason": "NO_ACTIVE_FEED"},
    )
    trip = TripModel(
        id="trip-wroclaw-i18n",
        destination="Wrocław",
        start_date="2026-11-01",
        end_date="2026-11-05",
        itinerary_data={"days": []},
    )
    db_session.add_all([wroclaw_cache, lodz_cache, trip])
    await db_session.commit()

    # City-level status lookup with non-ASCII "Wrocław" matches "wroclaw"
    res_city = await async_client.get("/api/trips/transit-status?city=Wroc%C5%82aw")
    assert res_city.status_code == 200
    data_city = res_city.json()
    assert data_city["city"] == "wroclaw"
    assert data_city["gtfs_status"] == "READY"
    assert data_city["is_ready"] is True

    # Trip-level status lookup with destination="Wrocław" matches "wroclaw"
    res_trip = await async_client.get("/api/trips/trip-wroclaw-i18n/transit-status")
    assert res_trip.status_code == 200
    data_trip = res_trip.json()
    assert data_trip["city"] == "wroclaw"
    assert data_trip["gtfs_status"] == "READY"

    # Trip availability endpoint also matches "wroclaw"
    res_avail = await async_client.get(
        "/api/trips/trip-wroclaw-i18n/transit/availability"
    )
    assert res_avail.status_code == 200
    data_avail = res_avail.json()
    assert data_avail["city"] == "wroclaw"
    assert data_avail["status"] == "READY"

    # Łódź returns UNAVAILABLE with explicit reason_code
    res_lodz = await async_client.get(
        "/api/trips/transit-status?city=%C5%81%C3%B3d%C5%BA"
    )
    assert res_lodz.status_code == 200
    data_lodz = res_lodz.json()
    assert data_lodz["city"] == "lodz"
    assert data_lodz["gtfs_status"] == "UNAVAILABLE"
    assert data_lodz["reason_code"] == "NO_ACTIVE_FEED"

    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city.in_(["wroclaw", "lodz"]))
    )
    await db_session.execute(
        delete(TripModel).where(TripModel.id == "trip-wroclaw-i18n")
    )
    await db_session.commit()


@pytest.mark.asyncio
async def test_trigger_and_build_preserve_display_name_and_use_transliterated_slug(
    db_session, monkeypatch, tmp_path
):
    """Verify async_trigger_city_gtfs_download_if_needed and build_city_gtfs_task
    pass original display name ('Wrocław') to resolver while keying DB/FS/Redis by 'wroclaw'.
    """
    from unittest.mock import AsyncMock, MagicMock, patch
    from app.tasks import (
        async_trigger_city_gtfs_download_if_needed,
        build_city_gtfs_task,
    )

    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "wroclaw")
    )
    await db_session.commit()

    seen_resolver_inputs: list[str] = []

    async def fake_resolve_feed(city_name: str):
        seen_resolver_inputs.append(city_name)
        return MagicMock(download_url="https://example.com/wroclaw.zip")

    with (
        patch(
            "app.services.gtfs_resolver_service.GTFSResolverService.resolve_gtfs_feed",
            side_effect=fake_resolve_feed,
        ),
        patch("app.tasks.build_city_gtfs_task.delay") as mock_delay,
    ):
        mock_task = MagicMock()
        mock_task.id = "wroclaw-task-id"
        mock_delay.return_value = mock_task

        triggered = await async_trigger_city_gtfs_download_if_needed(
            city_name="Wrocław", trip_id="trip-wroclaw", session=db_session
        )
        assert triggered is True
        assert seen_resolver_inputs == ["Wrocław"]
        mock_delay.assert_called_once_with(city_name="Wrocław", trip_id="trip-wroclaw")

    row = (
        await db_session.execute(
            select(TransitCacheModel).where(TransitCacheModel.city == "wroclaw")
        )
    ).scalar_one_or_none()
    assert row is not None
    assert row.gtfs_status in ("BUILDING", "QUEUED")

    # Now verify build_city_gtfs_task with unavailability diagnosis for "Łódź"
    monkeypatch.setenv("GTFS_BASE_DIR", str(tmp_path / "gtfs_feeds"))
    seen_build_inputs: list[str] = []

    async def fake_resolve_none(city_name: str):
        seen_build_inputs.append(city_name)
        return None

    updated_calls: list[dict] = []

    async def fake_update_cache(**kwargs):
        updated_calls.append(kwargs)

    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    mock_lock = MagicMock()
    mock_lock.acquire.return_value = True
    mock_redis.lock.return_value = mock_lock

    with (
        patch("redis.from_url", return_value=mock_redis),
        patch(
            "app.tasks._city_exists_in_transit_cache",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch("app.tasks._async_update_transit_cache", side_effect=fake_update_cache),
        patch("app.tasks._publish_transit_event") as mock_pub,
        patch(
            "app.services.gtfs_resolver_service.GTFSResolverService.resolve_gtfs_feed",
            side_effect=fake_resolve_none,
        ),
        patch(
            "app.services.gtfs_resolver_service.GTFSResolverService.diagnose_unavailable_reason",
            new_callable=AsyncMock,
            return_value="NO_FEED_IN_CATALOG",
        ),
        patch("app.tasks.trigger_next_queued_city"),
    ):
        res = build_city_gtfs_task("Łódź", trip_id="trip-lodz")
        assert res == {"status": "unavailable", "city": "lodz"}
        assert seen_build_inputs == ["Łódź"]
        unavail_update = next(
            (c for c in updated_calls if c.get("gtfs_status") == "UNAVAILABLE"), None
        )
        assert unavail_update is not None
        assert unavail_update["city_name"] == "lodz"
        assert unavail_update["quality"] == {"unavailable_reason": "NO_FEED_IN_CATALOG"}
        mock_pub.assert_any_call(
            "TRANSIT_UNAVAILABLE",
            "lodz",
            "Łódź",
            "trip-lodz",
            reason_code="NO_FEED_IN_CATALOG",
            message="No open public transit GTFS schedule found in the Mobility Database catalog for Łódź. Walking and driving routing remain available.",
        )

    await db_session.execute(
        delete(TransitCacheModel).where(TransitCacheModel.city == "wroclaw")
    )
    await db_session.commit()
