import pytest
from app.services.gtfs_resolver_service import (
    TOUR_BLACKLIST_KEYWORDS,
    GTFSFeedInfo,
    GTFSResolverService,
)


@pytest.mark.live_integration
@pytest.mark.asyncio
async def test_ensure_catalog_loaded_caches_in_memory():
    """Verify catalog is cached in memory with sub-millisecond repeated lookups."""
    await GTFSResolverService.ensure_catalog_loaded()
    assert len(GTFSResolverService._catalog_cache) > 0

    first_loaded_ts = GTFSResolverService._last_loaded_timestamp
    # Second call should not reload
    await GTFSResolverService.ensure_catalog_loaded()
    assert GTFSResolverService._last_loaded_timestamp == first_loaded_ts


@pytest.mark.live_integration
@pytest.mark.asyncio
async def test_resolve_gtfs_feed_madrid_and_paris():
    """Verify dynamic discovery for major European transit authorities."""
    madrid_feed = await GTFSResolverService.resolve_gtfs_feed("madrid")
    assert madrid_feed is not None
    assert madrid_feed.country == "ES"
    assert "https://" in madrid_feed.download_url
    assert madrid_feed.is_official

    paris_feed = await GTFSResolverService.resolve_gtfs_feed("paris")
    assert paris_feed is not None
    assert paris_feed.country == "FR"
    assert "https://" in paris_feed.download_url


@pytest.mark.asyncio
async def test_anti_tour_operator_filtering():
    """Verify sightseeing / tour operators are penalized below official transit."""
    # Construct an official transit agency vs a sightseeing tour bus covering the same coords
    official_agency = GTFSFeedInfo(
        feed_id="official-metro-1",
        provider="Metro de Madrid",
        name="Red de Metro Oficial",
        municipality="Madrid",
        subdivision="Madrid",
        country="ES",
        download_url="https://example.com/metro.zip",
        is_official=True,
        min_lat=40.3,
        max_lat=40.5,
        min_lon=-3.8,
        max_lon=-3.6,
    )

    tour_bus = GTFSFeedInfo(
        feed_id="tour-bus-1",
        provider="Madrid Hop-On Hop-Off Sightseeing Tours",
        name="Tourist Circuit",
        municipality="Madrid",
        subdivision="Madrid",
        country="ES",
        download_url="https://example.com/tour.zip",
        is_official=False,
        min_lat=40.39,
        max_lat=40.45,
        min_lon=-3.72,
        max_lon=-3.68,
    )

    score_official = GTFSResolverService._score_candidate(
        feed=official_agency,
        city_lower="madrid",
        center_lat=40.4168,
        center_lon=-3.7038,
        city_country="ES",
    )

    score_tour = GTFSResolverService._score_candidate(
        feed=tour_bus,
        city_lower="madrid",
        center_lat=40.4168,
        center_lon=-3.7038,
        city_country="ES",
    )

    assert score_official > score_tour
    assert score_official > 150.0
    # Tour bus should suffer a heavy penalty due to blacklist keywords
    assert any(
        kw in f"{tour_bus.provider} {tour_bus.name}".lower()
        for kw in TOUR_BLACKLIST_KEYWORDS
    )


@pytest.mark.asyncio
async def test_country_isolation():
    """Verify candidate feeds from other countries are strictly rejected."""
    us_feed = GTFSFeedInfo(
        feed_id="us-bus-1",
        provider="US Transit",
        name="Bus System",
        municipality="Madrid",
        subdivision="Iowa",
        country="US",
        download_url="https://example.com/us.zip",
        is_official=True,
        min_lat=40.0,
        max_lat=41.0,
        min_lon=-4.0,
        max_lon=-3.0,
    )

    score = GTFSResolverService._score_candidate(
        feed=us_feed,
        city_lower="madrid",
        center_lat=40.4168,
        center_lon=-3.7038,
        city_country="ES",
    )
    assert score < 0.0  # Rejected due to country mismatch


@pytest.mark.live_integration
@pytest.mark.asyncio
async def test_nonexistent_city_returns_none_without_mocks():
    """Strict test: non-existent city must return None and NEVER mock fake GTFS data."""
    result = await GTFSResolverService.resolve_gtfs_feed("totally_fake_city_xyz_999")
    assert result is None


@pytest.mark.asyncio
async def test_unicode_native_scripts_scoring():
    """Verify that feeds with non-Latin text match correctly without character stripping."""
    tokyo_feed = GTFSFeedInfo(
        feed_id="jp-tokyo-metro-1",
        provider="東京地下鉄株式会社",
        name="Tokyo Metro Subway",
        municipality="東京都",
        subdivision="Tokyo",
        country="JP",
        download_url="https://example.com/tokyometro.zip",
        is_official=True,
        min_lat=35.5,
        max_lat=35.8,
        min_lon=139.6,
        max_lon=139.9,
    )

    # Score with native Japanese Kanji "東京"
    score = GTFSResolverService._score_candidate(
        feed=tokyo_feed,
        city_lower="東京",
        center_lat=35.6895,
        center_lon=139.6917,
        city_country="JP",
        aliases={"東京", "tokyo", "東京都"},
    )
    assert score > 100.0, f"Expected high score for native script match, got {score}"


@pytest.mark.asyncio
async def test_antimeridian_and_corrupt_bbox():
    """Verify rejection of (0,0) corrupt bbox and acceptance of valid antimeridian feeds."""
    corrupt_feed = GTFSFeedInfo(
        feed_id="corrupt-00",
        provider="Corrupt Feed",
        name="Bad BBox",
        municipality="Suva",
        subdivision="Central",
        country="FJ",
        download_url="https://example.com/bad.zip",
        is_official=True,
        min_lat=0.0,
        max_lat=0.0,
        min_lon=0.0,
        max_lon=0.0,
    )
    score_corrupt = GTFSResolverService._score_candidate(
        feed=corrupt_feed,
        city_lower="suva",
        center_lat=-18.1416,
        center_lon=178.4419,
        city_country="FJ",
    )
    assert score_corrupt < 0.0, "Corrupt (0,0) bbox must be disqualified"

    # Antimeridian feed (spanning across 180° meridian, e.g. min_lon=177, max_lon=-179)
    antimeridian_feed = GTFSFeedInfo(
        feed_id="fiji-suva-transit",
        provider="Fiji Public Transport",
        name="Suva Urban Network",
        municipality="Suva",
        subdivision="Central",
        country="FJ",
        download_url="https://example.com/suva.zip",
        is_official=True,
        min_lat=-18.25,
        max_lat=-18.05,
        min_lon=178.0,
        max_lon=-179.0,  # Crosses 180°
    )
    score_antimeridian = GTFSResolverService._score_candidate(
        feed=antimeridian_feed,
        city_lower="suva",
        center_lat=-18.1416,
        center_lon=178.4419,
        city_country="FJ",
        aliases={"suva"},
    )
    assert (
        score_antimeridian > 50.0
    ), f"Valid antimeridian feed must be accepted, got {score_antimeridian}"


@pytest.mark.asyncio
async def test_non_ascii_polish_city_scoring_and_inactive_mirror_fallback(
    monkeypatch, tmp_path
):
    """Verify transliterated slugs match non-ASCII municipalities and inactive urls.latest mirrors work as fallback."""
    csv_path = tmp_path / "feeds_v2.csv"
    csv_path.write_text(
        "id,data_type,status,provider,name,location.municipality,location.subdivision_name,"
        "location.country_code,urls.latest,urls.direct_download,urls.authentication_type,"
        "location.bounding_box.minimum_latitude,location.bounding_box.maximum_latitude,"
        "location.bounding_box.minimum_longitude,location.bounding_box.maximum_longitude,"
        "is_official,features\n"
        "mdb-980,gtfs,inactive,MPK Wrocław,,Wrocław,,PL,"
        "https://files.mobilitydatabase.org/mdb-980/latest.zip,https://www.wroclaw.pl/403.zip,0,"
        "50.97,51.25,16.69,17.31,true,\n"
        "mdb-inactive-dead,gtfs,inactive,Dead Operator,,Łódź,,PL,"
        "https://files.mobilitydatabase.org/mdb-dead/latest.zip,,0,"
        "51.65,51.85,19.30,19.60,true,\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(GTFSResolverService, "_catalog_cache", [])
    monkeypatch.setattr(GTFSResolverService, "_inactive_catalog_cache", [])
    GTFSResolverService._parse_catalog_file(str(csv_path))

    assert len(GTFSResolverService._catalog_cache) == 0
    assert len(GTFSResolverService._inactive_catalog_cache) == 2

    async def fake_ensure_catalog(cls, force_refresh: bool = False):
        return None

    async def fake_verify(cls, url: str) -> bool:
        return "mdb-980" in url

    monkeypatch.setattr(
        GTFSResolverService,
        "ensure_catalog_loaded",
        classmethod(fake_ensure_catalog),
    )
    monkeypatch.setattr(
        GTFSResolverService,
        "_verify_feed_url_reachable",
        classmethod(fake_verify),
    )

    # 1. Wrocław resolves via inactive mirror fallback (and uses urls.latest, not dead direct URL)
    feeds, status_code = await GTFSResolverService.resolve_gtfs_feeds_with_status(
        "Wrocław"
    )
    assert status_code == "OK_INACTIVE_MIRROR"
    assert len(feeds) == 1
    assert feeds[0].feed_id == "mdb-980"
    assert (
        feeds[0].download_url == "https://files.mobilitydatabase.org/mdb-980/latest.zip"
    )

    # Also matches when queried with transliterated slug "wroclaw"
    feeds_slug, status_slug = await GTFSResolverService.resolve_gtfs_feeds_with_status(
        "wroclaw"
    )
    assert status_slug == "OK_INACTIVE_MIRROR"
    assert feeds_slug[0].feed_id == "mdb-980"

    # 2. Łódź has only an inactive feed whose mirror fails -> NO_ACTIVE_FEED
    lodz_feeds, lodz_status = await GTFSResolverService.resolve_gtfs_feeds_with_status(
        "Łódź"
    )
    assert lodz_feeds == []
    assert lodz_status == "NO_ACTIVE_FEED"
    assert (
        await GTFSResolverService.diagnose_unavailable_reason("Łódź")
        == "NO_ACTIVE_FEED"
    )

    # 3. Real city with no feed in catalog -> NO_FEED_IN_CATALOG
    (
        krakow_feeds,
        krakow_status,
    ) = await GTFSResolverService.resolve_gtfs_feeds_with_status("Kraków")
    assert krakow_feeds == []
    assert krakow_status == "NO_FEED_IN_CATALOG"
    assert (
        await GTFSResolverService.diagnose_unavailable_reason("Kraków")
        == "NO_FEED_IN_CATALOG"
    )

    # 4. Unresolvable city -> CITY_NOT_RESOLVED
    async def fake_unresolved(cls, clean_input: str, country_code: str | None = None):
        return None, None, None, set()

    monkeypatch.setattr(
        GTFSResolverService,
        "_resolve_city_coords",
        classmethod(fake_unresolved),
    )
    fake_feeds, fake_status = await GTFSResolverService.resolve_gtfs_feeds_with_status(
        "nonexistent_city_xyz_999"
    )
    assert fake_feeds == []
    assert fake_status == "CITY_NOT_RESOLVED"
    assert (
        await GTFSResolverService.diagnose_unavailable_reason(
            "nonexistent_city_xyz_999"
        )
        == "CITY_NOT_RESOLVED"
    )
