import asyncio
import csv
import logging
import os
import shutil
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.celery_app import app
from app.db.models import TransitCacheStatus
from app.domain.city_key import city_slug

logger = logging.getLogger(__name__)


def _unavailable_transit_message(city_name: str, reason_code: str) -> str:
    if reason_code == "CITY_NOT_RESOLVED":
        return (
            f"Could not determine the geographic location of {city_name} to resolve a transit feed. "
            "Walking and driving routing remain available."
        )
    if reason_code == "CATALOG_UNAVAILABLE":
        return (
            f"The global GTFS catalog is temporarily unavailable while checking {city_name}. "
            "Walking and driving routing remain available."
        )
    if reason_code == "NO_ACTIVE_FEED":
        return (
            f"Only inactive GTFS feeds exist in the Mobility Database catalog for {city_name}, "
            "and their archive mirrors could not be fetched. Walking and driving routing remain available."
        )
    if reason_code == "NO_VALID_STOPS":
        return f"No valid transit stops found for {city_name}. Walking and driving routing remain available."
    return (
        f"No open public transit GTFS schedule found in the Mobility Database catalog for {city_name}. "
        "Walking and driving routing remain available."
    )


def _release_worker_memory() -> None:
    """Releases Python cyclic garbage and trims glibc arenas between heavy hydration stages."""
    import ctypes
    import gc

    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _get_task_session_maker():
    """
    Creates an isolated SQLAlchemy async session factory using NullPool.
    Prevents event-loop binding errors when Celery workers invoke asyncio.run()
    multiple times across sequential task invocations.
    """
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )
    from sqlalchemy.pool import NullPool

    from app.db.session import DATABASE_URL

    task_engine = create_async_engine(
        DATABASE_URL, poolclass=NullPool, echo=False, future=True
    )
    return async_sessionmaker(
        task_engine, class_=AsyncSession, expire_on_commit=False
    ), task_engine


def _run_async(coro):
    """Run an async coroutine safely whether or not an event loop is running in the current thread."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    return asyncio.run(coro)


def _publish_city_hydration_event(
    event_name: str,
    city_id: str,
    city_name: str,
    stage: str,
    progress: float,
    **extra: Any,
) -> None:
    try:
        import json

        import redis

        redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        r = redis.from_url(redis_url)
        event_payload = json.dumps(
            {
                "event": event_name,
                "city_id": city_id,
                "city": city_id,
                "city_name": (
                    city_name.strip().title() if city_name else city_id.title()
                ),
                "stage": stage,
                "progress": round(progress, 2),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                **extra,
            }
        )
        r.publish(f"paladio:city_hydration:{city_id}", event_payload)
        r.publish("paladio:events", event_payload)
        logger.info(
            f"Published {event_name} ({stage} {int(progress * 100)}%) for {city_name} to Redis."
        )
    except (redis.RedisError, OSError, RuntimeError) as r_err:
        logger.warning(f"Could not publish {event_name} event: {r_err}")


async def _run_ingest_city_pois(city_name: str, force: bool = False) -> dict[str, Any]:
    from app.adapters.repositories.sql_city_repository import SqlCityRepository
    from app.adapters.repositories.sql_poi_repository import SqlPoiRepository
    from app.domain.entities.city import City
    from app.domain.reference.iso_currencies import get_country_currency
    from app.engine.tiering import tier_city_attractions
    from app.infrastructure.providers.neighborhood_resolver import NeighborhoodResolver
    from app.infrastructure.providers.osm_city_ingest import (
        fetch_city_records,
        geocode_city,
    )

    try:
        from timezonefinder import TimezoneFinder

        tf = TimezoneFinder()
    except Exception:
        tf = None

    name = " ".join(city_name.strip().split()).title()
    city_lower = name.lower()

    session_maker, task_engine = _get_task_session_maker()
    try:
        async with session_maker() as session:
            city_repo = SqlCityRepository(session)
            poi_repo = SqlPoiRepository(session)

            geo = await geocode_city(name)
            country = (geo.country_code or "XX").upper()
            canon_id = f"{city_lower}_{country.lower()}"
            tz = (tf.timezone_at(lat=geo.lat, lng=geo.lon) if tf else None) or "UTC"
            currency = get_country_currency(country)

            city_obj = City(
                id=canon_id,
                name=name,
                aliases=[city_lower, name, geo.display_name],
                country_code=country,
                center_lat=geo.lat,
                center_lon=geo.lon,
                bbox=geo.bbox,
                radius_km=geo.radius_km,
                timezone=tz,
                currency=currency,
                profile={"source": "osm_city_ingest"},
            )
            await city_repo.save_city(city_obj)

            _publish_city_hydration_event(
                "HYDRATION_STAGE_STARTED",
                city_id=canon_id,
                city_name=name,
                stage="INGESTING",
                progress=0.05,
            )

            records = await fetch_city_records(geo)
            for r in records:
                r["city_id"] = canon_id
                r["hydration_status"] = "RAW"

            try:
                resolver = await NeighborhoodResolver.create_for_city(name)
                for r in records:
                    lat = r.get("latitude")
                    lon = r.get("longitude")
                    if (
                        lat is not None
                        and lon is not None
                        and not r.get("neighborhood")
                    ):
                        r["neighborhood"] = resolver.resolve_neighborhood(lat, lon)
            except Exception as ne:
                logger.warning(f"Could not resolve neighborhoods for {name}: {ne}")

            tiered = tier_city_attractions(records, name)
            for t in tiered:
                t["city_id"] = canon_id
                t["hydration_status"] = "RAW"

            await poi_repo.save_tiered_for_city(name, tiered)
            await session.commit()

            _publish_city_hydration_event(
                "HYDRATION_STAGE_COMPLETED",
                city_id=canon_id,
                city_name=name,
                stage="INGESTING",
                progress=0.25,
                raw_count=len(records),
            )
            return {"city_name": name, "city_id": canon_id, "raw_count": len(records)}
    finally:
        await task_engine.dispose()
        _release_worker_memory()


async def _run_enrich_tier12_city_pois(
    city_name: str, city_id: str | None = None
) -> dict[str, Any]:
    from sqlalchemy import func, or_, select

    from app.db.models import AttractionModel, CityModel
    from app.engine.hydration.document_builder import PoiDocumentBuilder
    from app.engine.hydration.facet_extractor import FacetExtractor
    from app.infrastructure.providers.neighborhood_resolver import NeighborhoodResolver
    from app.infrastructure.providers.wikimedia_enrichment_provider import (
        WikimediaEnrichmentProvider,
    )
    from app.services.embedding_service import EmbeddingService
    from app.services.poi_pricing_service import PoiPricingService
    from app.utils.opening_hours_parser import parse_osm_opening_hours

    name = " ".join(city_name.strip().split()).title()
    city_lower = name.lower()

    session_maker, task_engine = _get_task_session_maker()
    try:
        async with session_maker() as session:
            cid = city_id
            if not cid:
                c_stmt = (
                    select(CityModel.id)
                    .where(
                        or_(
                            CityModel.id == city_lower,
                            func.lower(CityModel.name) == city_lower,
                        )
                    )
                    .limit(1)
                )
                c_res = await session.execute(c_stmt)
                cid = c_res.scalar_one_or_none() or f"{city_lower}_xx"

            _publish_city_hydration_event(
                "HYDRATION_STAGE_STARTED",
                city_id=cid,
                city_name=name,
                stage="ENRICHING_TIER12",
                progress=0.25,
            )

            await PoiPricingService.load_catalog_from_db(session)

            tier12_stmt = select(AttractionModel).where(
                or_(
                    AttractionModel.city_id == cid,
                    func.lower(AttractionModel.city) == city_lower,
                ),
                AttractionModel.tier.in_([1, 2]),
            )
            dining_stmt = (
                select(AttractionModel)
                .where(
                    or_(
                        AttractionModel.city_id == cid,
                        func.lower(AttractionModel.city) == city_lower,
                    ),
                    AttractionModel.category.in_(
                        ["restaurant", "cafe", "bar", "food", "dining"]
                    ),
                    AttractionModel.tier > 2,
                )
                .order_by(AttractionModel.iconicity_score.desc())
                .limit(300)
            )

            t12_res = await session.execute(tier12_stmt)
            dining_res = await session.execute(dining_stmt)
            target_models = list(t12_res.scalars().all()) + list(
                dining_res.scalars().all()
            )

            if not target_models:
                top_stmt = (
                    select(AttractionModel)
                    .where(
                        or_(
                            AttractionModel.city_id == cid,
                            func.lower(AttractionModel.city) == city_lower,
                        )
                    )
                    .order_by(AttractionModel.iconicity_score.desc())
                    .limit(500)
                )
                top_res = await session.execute(top_stmt)
                target_models = list(top_res.scalars().all())

            logger.info(
                f"Stage 2 enriching {len(target_models)} priority POIs for {name} ({cid})"
            )

            neighborhood_resolver = None
            try:
                neighborhood_resolver = await NeighborhoodResolver.create_for_city(name)
            except Exception as ne:
                logger.debug(f"Neighborhood resolver unavailable: {ne}")

            wikivoyage_listings: dict[str, Any] = {}
            try:
                raw_wv = await WikimediaEnrichmentProvider.fetch_wikivoyage_listings(
                    name
                )
                if isinstance(raw_wv, list):
                    for wv in raw_wv:
                        if hasattr(wv, "name") and wv.name:
                            wikivoyage_listings[wv.name.strip().lower()] = wv
                            wikivoyage_listings[wv.name.strip()] = wv
                        if hasattr(wv, "wikidata_id") and wv.wikidata_id:
                            wikivoyage_listings[wv.wikidata_id.strip().upper()] = wv
                elif isinstance(raw_wv, dict):
                    wikivoyage_listings = raw_wv
            except Exception as we:
                logger.debug(f"Wikivoyage fetch error: {we}")

            qids = [
                m.wikidata_id
                for m in target_models
                if m.wikidata_id and m.wikidata_id.startswith("Q")
            ]
            wikidata_entities = {}
            if qids:
                try:
                    wikidata_entities = (
                        await WikimediaEnrichmentProvider.resolve_wikidata_batch(
                            list(set(qids))
                        )
                    )
                except Exception as we:
                    logger.debug(f"Wikidata batch error: {we}")

            wp_titles = [m.wikipedia_title for m in target_models if m.wikipedia_title]
            wikipedia_extracts = {}
            if wp_titles:
                try:
                    wikipedia_extracts = (
                        await WikimediaEnrichmentProvider.fetch_wikipedia_extracts(
                            list(set(wp_titles))
                        )
                    )
                except Exception as we:
                    logger.debug(f"Wikipedia extracts error: {we}")

            embed_provider = await EmbeddingService.get_provider_async(session=session)
            embed_model_name = str(getattr(embed_provider, "model", ""))[:64]
            texts_to_embed = []
            models_to_embed = []

            for m in target_models:
                meta = dict(m.metadata_field or {})
                tags = dict(meta.get("tags") or {})
                loc = m.location if isinstance(m.location, dict) else {}
                lat = loc.get("latitude")
                lon = loc.get("longitude")

                wd_data = (
                    wikidata_entities.get(m.wikidata_id or "")
                    if m.wikidata_id
                    else None
                )
                if wd_data:
                    m.sitelinks_count = getattr(
                        wd_data, "sitelinks_count", getattr(wd_data, "sitelinks", 0)
                    )
                    w_title = getattr(wd_data, "wikipedia_title", None) or getattr(
                        wd_data, "enwiki_title", None
                    )
                    if w_title and not m.wikipedia_title:
                        m.wikipedia_title = w_title

                wp_extract = (
                    wikipedia_extracts.get(m.wikipedia_title or "")
                    or wikipedia_extracts.get(f"en:{m.wikipedia_title}")
                    or wikipedia_extracts.get(f"es:{m.wikipedia_title}")
                    if m.wikipedia_title
                    else None
                )
                if wp_extract:
                    if isinstance(wp_extract, str):
                        if not m.description:
                            m.description = wp_extract
                    elif hasattr(wp_extract, "extract"):
                        m.pageviews_30d = getattr(wp_extract, "pageviews_30d", 0)
                        if wp_extract.extract and not m.description:
                            m.description = wp_extract.extract

                wv_data = (
                    wikivoyage_listings.get((m.wikidata_id or "").upper())
                    or wikivoyage_listings.get(m.name.strip().lower())
                    or wikivoyage_listings.get(m.name.strip())
                )
                wv_price = None
                if wv_data:
                    wv_price = getattr(wv_data, "price", None) or (
                        wv_data.get("price") if isinstance(wv_data, dict) else None
                    )
                    wv_desc = (
                        getattr(wv_data, "content", None)
                        or getattr(wv_data, "description", None)
                        or (
                            wv_data.get("description") or wv_data.get("content")
                            if isinstance(wv_data, dict)
                            else None
                        )
                    )
                    if not m.description and wv_desc:
                        m.description = wv_desc

                if (
                    neighborhood_resolver
                    and lat is not None
                    and lon is not None
                    and not m.neighborhood
                ):
                    m.neighborhood = neighborhood_resolver.resolve_neighborhood(
                        lat, lon
                    )

                raw_hours = getattr(m, "osm_opening_hours", None) or tags.get(
                    "opening_hours"
                )
                parsed_hours = parse_osm_opening_hours(raw_hours)
                m.osm_opening_hours = raw_hours
                m.daily_windows = parsed_hours.daily_windows
                m.hours_known = parsed_hours.hours_known
                m.has_split_hours = parsed_hours.has_split_hours

                cost, is_est, cost_src = PoiPricingService.resolve_poi_price(
                    poi_name=m.name,
                    city=m.city,
                    category=m.category,
                    osm_fee=tags.get("fee"),
                    osm_charge=tags.get("charge"),
                    wikidata_id=m.wikidata_id,
                    wikivoyage_price=wv_price,
                    existing_cost=getattr(m, "cost_eur", 0.0),
                    existing_is_estimated=m.cost_is_estimated,
                    existing_source=m.cost_source,
                )
                m.cost_eur = cost
                m.cost_is_estimated = is_est
                m.cost_source = cost_src

                poi_dict = {
                    "id": m.id,
                    "name": m.name,
                    "city": m.city,
                    "category": m.category,
                    "description": m.description,
                    "duration_mins": m.duration_mins or 60,
                    "cost_eur": getattr(m, "cost_eur", 0.0),
                    "cost_is_estimated": m.cost_is_estimated,
                    "cost_source": m.cost_source,
                    "wikidata_id": m.wikidata_id,
                    "wikipedia_title": m.wikipedia_title,
                    "sitelinks_count": m.sitelinks_count or 0,
                    "pageviews_30d": m.pageviews_30d or 0,
                    "wikivoyage_listed": bool(wv_data),
                    "neighborhood": m.neighborhood,
                    "metadata": meta,
                    "tags": tags,
                }

                facets = FacetExtractor.extract_facets(poi_dict)
                m.facets = facets.model_dump()
                poi_dict["controlled_facets"] = m.facets
                m.doc_quality = FacetExtractor.compute_doc_quality(
                    poi=poi_dict,
                    has_wikidata=bool(m.wikidata_id),
                    has_wikipedia=bool(m.wikipedia_title),
                    has_wikivoyage=bool(wv_data),
                    has_hours=bool(m.hours_known),
                    has_price=not bool(m.cost_is_estimated),
                )

                doc_text = PoiDocumentBuilder.build_document(m)
                doc_hash = PoiDocumentBuilder.compute_hash(doc_text)
                m.embedding_text = doc_text
                m.hydration_status = "ENRICHED"

                if (
                    m.embedding is None
                    or m.embedding_text_hash != doc_hash
                    or m.embedding_model != embed_model_name
                    or m.embedding_version < PoiDocumentBuilder.VERSION
                ):
                    m.embedding_text_hash = doc_hash
                    texts_to_embed.append(doc_text)
                    models_to_embed.append(m)
                else:
                    m.hydration_status = "EMBEDDED"
                    m.embedding_version = PoiDocumentBuilder.VERSION

            if texts_to_embed:
                logger.info(
                    f"Batch embedding {len(texts_to_embed)} priority POIs via {embed_model_name} (batch_size=32)"
                )
                vectors = await embed_provider.embed_batch(
                    texts_to_embed, batch_size=32
                )
                for model, vec in zip(models_to_embed, vectors):
                    model.embedding = vec
                    model.embedding_model = embed_model_name
                    model.embedding_version = PoiDocumentBuilder.VERSION
                    model.embedded_at = func.now()
                    model.hydration_status = "EMBEDDED"

            await session.commit()

            _publish_city_hydration_event(
                "HYDRATION_STAGE_COMPLETED",
                city_id=cid,
                city_name=name,
                stage="ENRICHING_TIER12",
                progress=0.60,
                tier12_count=len(target_models),
                embedded_count=len(texts_to_embed),
            )
            return {
                "city_name": name,
                "city_id": cid,
                "tier12_count": len(target_models),
                "embedded_count": len(texts_to_embed),
            }
    finally:
        await task_engine.dispose()
        _release_worker_memory()


async def _run_enrich_long_tail_city_pois(
    city_name: str, city_id: str | None = None
) -> dict[str, Any]:
    from sqlalchemy import func, or_, select, update

    from app.db.models import AttractionModel, CityModel
    from app.engine.hydration.document_builder import PoiDocumentBuilder
    from app.engine.hydration.facet_extractor import FacetExtractor
    from app.infrastructure.providers.wikimedia_enrichment_provider import (
        WikimediaEnrichmentProvider,
    )
    from app.services.embedding_service import EmbeddingService
    from app.utils.opening_hours_parser import parse_osm_opening_hours

    name = " ".join(city_name.strip().split()).title()
    city_lower = name.lower()

    session_maker, task_engine = _get_task_session_maker()
    try:
        async with session_maker() as session:
            cid = city_id
            if not cid:
                c_stmt = (
                    select(CityModel.id)
                    .where(
                        or_(
                            CityModel.id == city_lower,
                            func.lower(CityModel.name) == city_lower,
                        )
                    )
                    .limit(1)
                )
                c_res = await session.execute(c_stmt)
                cid = c_res.scalar_one_or_none() or f"{city_lower}_xx"

            _publish_city_hydration_event(
                "HYDRATION_STAGE_STARTED",
                city_id=cid,
                city_name=name,
                stage="ENRICHING_LONG_TAIL",
                progress=0.60,
            )

            rem_stmt = select(AttractionModel.id).where(
                or_(
                    AttractionModel.city_id == cid,
                    func.lower(AttractionModel.city) == city_lower,
                ),
                or_(
                    AttractionModel.hydration_status != "EMBEDDED",
                    AttractionModel.embedding_version < PoiDocumentBuilder.VERSION,
                    AttractionModel.embedding.is_(None),
                ),
            )
            rem_res = await session.execute(rem_stmt)
            all_ids = list(rem_res.scalars().all())
            total_remaining = len(all_ids)
            logger.info(
                f"Stage 3: {total_remaining} long-tail POIs remaining for {name} ({cid})"
            )

            if total_remaining == 0:
                await session.execute(
                    update(CityModel)
                    .where(
                        or_(
                            CityModel.id == cid,
                            func.lower(CityModel.name) == city_lower,
                        )
                    )
                    .values(ingested_at=func.now())
                )
                await session.commit()

                _publish_city_hydration_event(
                    "HYDRATION_COMPLETED",
                    city_id=cid,
                    city_name=name,
                    stage="COMPLETED",
                    progress=1.0,
                    total_enriched=0,
                )
                return {
                    "city_name": name,
                    "city_id": cid,
                    "total_enriched": 0,
                    "status": "completed",
                }

            embed_provider = await EmbeddingService.get_provider_async(session=session)
            embed_model_name = str(getattr(embed_provider, "model", ""))[:64]
            chunk_size = 500
            total_chunks = (total_remaining + chunk_size - 1) // chunk_size

            for chunk_idx in range(total_chunks):
                chunk_ids = all_ids[
                    chunk_idx * chunk_size : (chunk_idx + 1) * chunk_size
                ]
                m_stmt = select(AttractionModel).where(
                    AttractionModel.id.in_(chunk_ids)
                )
                m_res = await session.execute(m_stmt)
                models = list(m_res.scalars().all())

                qids = [
                    m.wikidata_id
                    for m in models
                    if m.wikidata_id and m.wikidata_id.startswith("Q")
                ]
                wd_entities = {}
                if qids:
                    try:
                        wd_entities = (
                            await WikimediaEnrichmentProvider.resolve_wikidata_batch(
                                list(set(qids))
                            )
                        )
                    except Exception:
                        pass

                texts_to_embed = []
                models_to_embed = []

                for m in models:
                    meta = dict(m.metadata_field or {})
                    tags = dict(meta.get("tags") or {})

                    wd_data = (
                        wd_entities.get(m.wikidata_id or "") if m.wikidata_id else None
                    )
                    if wd_data:
                        m.sitelinks_count = getattr(
                            wd_data, "sitelinks_count", getattr(wd_data, "sitelinks", 0)
                        )
                        w_title = getattr(wd_data, "wikipedia_title", None) or getattr(
                            wd_data, "enwiki_title", None
                        )
                        if w_title and not m.wikipedia_title:
                            m.wikipedia_title = w_title

                    raw_hours = getattr(m, "osm_opening_hours", None) or tags.get(
                        "opening_hours"
                    )
                    parsed_hours = parse_osm_opening_hours(raw_hours)
                    m.osm_opening_hours = raw_hours
                    m.daily_windows = parsed_hours.daily_windows
                    m.hours_known = parsed_hours.hours_known
                    m.has_split_hours = parsed_hours.has_split_hours

                    poi_dict = {
                        "id": m.id,
                        "name": m.name,
                        "city": m.city,
                        "category": m.category,
                        "description": m.description,
                        "duration_mins": m.duration_mins or 60,
                        "cost_eur": getattr(m, "cost_eur", 0.0),
                        "cost_is_estimated": m.cost_is_estimated,
                        "cost_source": m.cost_source,
                        "wikidata_id": m.wikidata_id,
                        "wikipedia_title": m.wikipedia_title,
                        "sitelinks_count": m.sitelinks_count or 0,
                        "pageviews_30d": m.pageviews_30d or 0,
                        "wikivoyage_listed": False,
                        "neighborhood": m.neighborhood,
                        "metadata": meta,
                        "tags": tags,
                    }

                    facets = FacetExtractor.extract_facets(poi_dict)
                    m.facets = facets.model_dump()
                    poi_dict["controlled_facets"] = m.facets
                    m.doc_quality = FacetExtractor.compute_doc_quality(
                        poi=poi_dict,
                        has_wikidata=bool(m.wikidata_id),
                        has_wikipedia=bool(m.wikipedia_title),
                        has_wikivoyage=False,
                        has_hours=bool(m.hours_known),
                        has_price=not bool(m.cost_is_estimated),
                    )

                    doc_text = PoiDocumentBuilder.build_document(m)
                    doc_hash = PoiDocumentBuilder.compute_hash(doc_text)
                    m.embedding_text = doc_text

                    if (
                        m.embedding is None
                        or m.embedding_text_hash != doc_hash
                        or m.embedding_model != embed_model_name
                        or m.embedding_version < PoiDocumentBuilder.VERSION
                    ):
                        m.embedding_text_hash = doc_hash
                        texts_to_embed.append(doc_text)
                        models_to_embed.append(m)
                    else:
                        m.hydration_status = "EMBEDDED"
                        m.embedding_version = PoiDocumentBuilder.VERSION

                if texts_to_embed:
                    try:
                        vectors = await embed_provider.embed_batch(
                            texts_to_embed, batch_size=32
                        )
                        for model, vec in zip(models_to_embed, vectors):
                            model.embedding = vec
                            model.embedding_model = embed_model_name
                            model.embedding_version = PoiDocumentBuilder.VERSION
                            model.embedded_at = func.now()
                            model.hydration_status = "EMBEDDED"
                    except Exception as ee:
                        logger.warning(
                            f"Long-tail batch embedding failed for chunk {chunk_idx}: {ee}"
                        )

                await session.commit()

                prog = 0.60 + 0.39 * ((chunk_idx + 1) / total_chunks)
                _publish_city_hydration_event(
                    "HYDRATION_PROGRESS",
                    city_id=cid,
                    city_name=name,
                    stage="ENRICHING_LONG_TAIL",
                    progress=prog,
                    chunk=chunk_idx + 1,
                    total_chunks=total_chunks,
                )

            await session.execute(
                update(CityModel)
                .where(
                    or_(
                        CityModel.id == cid,
                        func.lower(CityModel.name) == city_lower,
                    )
                )
                .values(ingested_at=func.now())
            )
            await session.commit()

            _publish_city_hydration_event(
                "HYDRATION_COMPLETED",
                city_id=cid,
                city_name=name,
                stage="COMPLETED",
                progress=1.0,
                total_remaining=total_remaining,
            )
            return {
                "city_name": name,
                "city_id": cid,
                "total_enriched": total_remaining,
                "status": "completed",
            }
    finally:
        await task_engine.dispose()
        from app.infrastructure.providers.onnx_embedding_provider import (
            OnnxEmbeddingProvider,
        )

        OnnxEmbeddingProvider.clear_cached_models()
        _release_worker_memory()


@app.task(bind=True, name="app.tasks.ingest_city_pois_task", queue="poi_hydration")
def ingest_city_pois_task(self, city_name: str, force: bool = False):
    """Stage 1: Ingestion task."""
    return _run_async(_run_ingest_city_pois(city_name, force=force))


@app.task(
    bind=True,
    name="app.tasks.enrich_tier12_city_pois_task",
    queue="poi_hydration",
)
def enrich_tier12_city_pois_task(self, city_name: str, city_id: str | None = None):
    """Stage 2: Priority enrichment task."""
    return _run_async(_run_enrich_tier12_city_pois(city_name, city_id=city_id))


@app.task(
    bind=True,
    name="app.tasks.enrich_long_tail_city_pois_task",
    queue="poi_hydration",
)
def enrich_long_tail_city_pois_task(self, city_name: str, city_id: str | None = None):
    """Stage 3: Long-tail background enrichment task."""
    return _run_async(_run_enrich_long_tail_city_pois(city_name, city_id=city_id))


@app.task(bind=True, name="app.tasks.hydrate_city_pipeline_task", queue="poi_hydration")
def hydrate_city_pipeline_task(self, city_name: str, force: bool = False):
    """
    Master chained Celery workflow for City POI Hydration:
    Stage 1: INGESTING (10k+ POIs extracted, spatial deduplicated, raw upsert)
    Stage 2: ENRICHING_TIER12 (Wikimedia authority, pricing cascade, doc builder, batch embed)
    Stage 3: ENRICHING_LONG_TAIL (Remaining Tier 3/4 venues in chunks of 500)
    """
    logger.info(
        f"Task {self.request.id}: Hydration pipeline initiated for {city_name} (force={force})"
    )

    city_clean = city_slug(city_name)

    import redis

    redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
    r = redis.from_url(redis_url)
    lock = r.lock(f"paladio:lock:hydrate_city:{city_clean}", timeout=1800)

    acquired = lock.acquire(blocking=False)
    if not acquired:
        logger.warning(
            f"Hydration for {city_name} is already in progress on another worker."
        )
        return {"status": "in_progress", "city": city_name}

    try:
        r.set(f"paladio:city_hydration_active:{city_clean}", "1", ex=1800)
    except Exception:
        pass

    try:
        _publish_city_hydration_event(
            "HYDRATION_STARTED",
            city_id=city_clean,
            city_name=city_name,
            stage="STARTED",
            progress=0.0,
        )

        stage1_result = _run_async(_run_ingest_city_pois(city_name, force=force))
        city_id = stage1_result.get("city_id", city_clean)

        stage2_result = _run_async(
            _run_enrich_tier12_city_pois(city_name, city_id=city_id)
        )

        stage3_result = _run_async(
            _run_enrich_long_tail_city_pois(city_name, city_id=city_id)
        )

        _publish_city_hydration_event(
            "HYDRATION_COMPLETED",
            city_id=city_id,
            city_name=city_name,
            stage="COMPLETED",
            progress=1.0,
            raw_count=stage1_result.get("raw_count", 0),
        )

        return {
            "status": "success",
            "city": city_name,
            "city_id": city_id,
            "stage1": stage1_result,
            "stage2": stage2_result,
            "stage3": stage3_result,
        }
    except Exception as exc:
        logger.exception("Hydration pipeline failed for %s", city_name)
        _publish_city_hydration_event(
            "HYDRATION_FAILED",
            city_id=city_clean,
            city_name=city_name,
            stage="FAILED",
            progress=0.0,
            error=str(exc),
        )
        raise
    finally:
        try:
            r.delete(f"paladio:city_hydration_active:{city_clean}")
        except Exception:
            pass
        try:
            lock.release()
        except Exception:
            pass


async def _run_prepare_trip_city_resources(
    city_name: str, trip_id: str | None = None
) -> dict[str, Any]:
    """Triggers GTFS transit download and ensures city POI readiness in background."""
    from app.adapters.repositories.sql_poi_repository import SqlPoiRepository
    from app.engine.city_readiness import ensure_city_ready

    session_maker, task_engine = _get_task_session_maker()
    gtfs_triggered = False
    poi_ready = False
    try:
        async with session_maker() as session:
            try:
                gtfs_triggered = await async_trigger_city_gtfs_download_if_needed(
                    city_name=city_name,
                    trip_id=trip_id,
                    session=session,
                )
            except Exception as gtfs_err:
                logger.warning(
                    f"Background GTFS check failed for '{city_name}': {gtfs_err}"
                )

            try:
                poi_repo = SqlPoiRepository(session)
                await ensure_city_ready(city_name, poi_repo)
                poi_ready = True
            except Exception as poi_err:
                logger.warning(
                    f"Background city readiness check failed for '{city_name}': {poi_err}"
                )
    finally:
        await task_engine.dispose()
        _release_worker_memory()

    return {
        "city": city_name,
        "trip_id": trip_id,
        "gtfs_triggered": gtfs_triggered,
        "poi_ready": poi_ready,
    }


@app.task(
    bind=True,
    name="app.tasks.prepare_trip_city_resources_task",
    queue="poi_hydration",
)
def prepare_trip_city_resources_task(self, city_name: str, trip_id: str | None = None):
    """Background Celery task to trigger GTFS + city POI seeding after trip creation."""
    return _run_async(_run_prepare_trip_city_resources(city_name, trip_id=trip_id))


@app.task(bind=True, name="app.tasks.refresh_city_pois_task", queue="poi_hydration")
def refresh_city_pois_task(self, city_name: str):
    """Backwards-compatible wrapper delegating to hydrate_city_pipeline_task."""
    return hydrate_city_pipeline_task(city_name)


# Optional override map for direct custom GTFS URLs; dynamic resolution handles any world city via GTFSResolverService
CITY_GTFS_MAP: dict[str, str] = {}


def sanitize_gtfs_feed(
    gtfs_dir: str,
    bounds: dict[str, float] | None = None,
    center_lat: float | None = None,
    center_lon: float | None = None,
    max_radius_km: float = 70.0,
) -> None:
    """
    Sanitizes GTFS feeds to protect Valhalla from fatal crashes:
    1. Renames pathways.txt to pathways.txt.disabled to prevent missing egress pointer crashes.
    2. Discards location_type == '2' (station entrances/exits) to prevent Valhalla in/egress null-pointer segfaults.
    3. If bounds or center coordinates are specified, clips stops.txt, stop_times.txt, trips.txt, and transfers.txt
       to remove terminus rail/bus stations lying in neighboring regions outside the OSM road boundary.
    """
    if not os.path.exists(gtfs_dir):
        return

    # 1. Disable pathways.txt
    for root, _, files in os.walk(gtfs_dir):
        if "pathways.txt" in files:
            src_pathway = os.path.join(root, "pathways.txt")
            dst_pathway = os.path.join(root, "pathways.txt.disabled")
            logger.info(
                f"Auto-Sanitization: Renaming {src_pathway} to {dst_pathway} to prevent Valhalla segfault."
            )
            try:
                os.rename(src_pathway, dst_pathway)
            except OSError as rename_err:
                logger.warning(f"Could not rename pathways.txt: {rename_err}")

    # 2. Prune entrances and out-of-bounds/out-of-radius stops if filters provided
    if not bounds and (center_lat is None or center_lon is None):
        return

    stops_file = os.path.join(gtfs_dir, "stops.txt")
    stop_times_file = os.path.join(gtfs_dir, "stop_times.txt")
    trips_file = os.path.join(gtfs_dir, "trips.txt")
    transfers_file = os.path.join(gtfs_dir, "transfers.txt")

    if not os.path.exists(stops_file) or not os.path.exists(stop_times_file):
        return

    min_lat = bounds["min_lat"] if bounds else None
    max_lat = bounds["max_lat"] if bounds else None
    min_lon = bounds["min_lon"] if bounds else None
    max_lon = bounds["max_lon"] if bounds else None

    from app.engine.transit_matrix import haversine_distance

    try:
        kept_stops = {}
        with open(stops_file, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            fieldnames_stops = reader.fieldnames
            for r in reader:
                # Discard entrances (location_type == 2) to eliminate in/egress null pointer crashes in Valhalla
                if r.get("location_type") == "2":
                    continue
                try:
                    lat = float(r["stop_lat"])
                    lon = float(r["stop_lon"])

                    in_bounds = True
                    if (
                        min_lat is not None
                        and max_lat is not None
                        and min_lon is not None
                        and max_lon is not None
                    ):
                        in_bounds = (
                            min_lat <= lat <= max_lat and min_lon <= lon <= max_lon
                        )

                    in_radius = True
                    if center_lat is not None and center_lon is not None:
                        in_radius = (
                            haversine_distance(lat, lon, center_lat, center_lon)
                            <= max_radius_km
                        )

                    if in_bounds and in_radius:
                        kept_stops[r["stop_id"]] = r
                except (ValueError, KeyError):
                    pass

        valid_stop_ids = set(kept_stops.keys())

        with open(stops_file + ".tmp", "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames_stops)
            writer.writeheader()
            for sid in valid_stop_ids:
                row = kept_stops[sid]
                # If parent_station is not among valid kept stops, clear it to avoid broken foreign keys
                if (
                    row.get("parent_station")
                    and row["parent_station"] not in valid_stop_ids
                ):
                    row["parent_station"] = ""
                writer.writerow(row)

        trip_stops_count: dict[str, int] = {}
        with open(stop_times_file, "r", encoding="utf-8") as in_f:
            reader = csv.DictReader(in_f)
            fieldnames_stop_times = reader.fieldnames
            for r in reader:
                if r["stop_id"] in valid_stop_ids:
                    tid = r["trip_id"]
                    trip_stops_count[tid] = trip_stops_count.get(tid, 0) + 1

        valid_trip_ids = {tid for tid, count in trip_stops_count.items() if count >= 2}

        with (
            open(stop_times_file, "r", encoding="utf-8") as in_f,
            open(stop_times_file + ".tmp", "w", encoding="utf-8", newline="") as out_f,
        ):
            reader = csv.DictReader(in_f)
            writer = csv.DictWriter(out_f, fieldnames=fieldnames_stop_times)
            writer.writeheader()
            for r in reader:
                if r["trip_id"] in valid_trip_ids and r["stop_id"] in valid_stop_ids:
                    writer.writerow(r)

        valid_shape_ids: set[str] = set()
        if os.path.exists(trips_file):
            with (
                open(trips_file, "r", encoding="utf-8") as in_f,
                open(trips_file + ".tmp", "w", encoding="utf-8", newline="") as out_f,
            ):
                reader = csv.DictReader(in_f)
                writer = csv.DictWriter(out_f, fieldnames=reader.fieldnames)
                writer.writeheader()
                for r in reader:
                    if r["trip_id"] in valid_trip_ids:
                        writer.writerow(r)
                        sh_id = (r.get("shape_id") or "").strip()
                        if sh_id:
                            valid_shape_ids.add(sh_id)

        shapes_file = os.path.join(gtfs_dir, "shapes.txt")
        if os.path.exists(shapes_file) and valid_shape_ids:
            with (
                open(shapes_file, "r", encoding="utf-8", errors="replace") as in_f,
                open(shapes_file + ".tmp", "w", encoding="utf-8", newline="") as out_f,
            ):
                reader = csv.DictReader(in_f)
                writer = csv.DictWriter(out_f, fieldnames=reader.fieldnames)
                writer.writeheader()
                for r in reader:
                    if (r.get("shape_id") or "").strip() in valid_shape_ids:
                        writer.writerow(r)

        if os.path.exists(transfers_file):
            with (
                open(transfers_file, "r", encoding="utf-8") as in_f,
                open(
                    transfers_file + ".tmp", "w", encoding="utf-8", newline=""
                ) as out_f,
            ):
                reader = csv.DictReader(in_f)
                writer = csv.DictWriter(out_f, fieldnames=reader.fieldnames)
                writer.writeheader()
                for r in reader:
                    if (
                        r["from_stop_id"] in valid_stop_ids
                        and r["to_stop_id"] in valid_stop_ids
                    ):
                        writer.writerow(r)

        for fname in [
            "stops.txt",
            "stop_times.txt",
            "trips.txt",
            "transfers.txt",
            "shapes.txt",
        ]:
            tmp_f = os.path.join(gtfs_dir, fname + ".tmp")
            dest_f = os.path.join(gtfs_dir, fname)
            if os.path.exists(tmp_f):
                os.replace(tmp_f, dest_f)

        logger.info(
            f"Auto-Sanitization: Pruned perimeter stops (bounds={bounds}, center=({center_lat}, {center_lon}), radius={max_radius_km}km). "
            f"Kept {len(valid_stop_ids)} stops, {len(valid_trip_ids)} trips."
        )
    except Exception as e:
        logger.warning(f"Could not complete GTFS boundary sanitization: {e}")


def _publish_transit_event(
    event_name: str,
    city_clean: str,
    city_name: str,
    trip_id: str | None = None,
    **extra: Any,
) -> None:
    try:
        import json

        import redis

        redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        r = redis.from_url(redis_url)
        event_payload = json.dumps(
            {
                "event": event_name,
                "city": city_clean,
                "city_name": city_name.strip().title()
                if city_name
                else city_clean.title(),
                "trip_id": trip_id,
                **extra,
            }
        )
        r.publish("paladio:events", event_payload)
        logger.info(f"Published {event_name} for {city_name} to Redis.")
    except (redis.RedisError, OSError, RuntimeError) as r_err:
        logger.warning(f"Could not publish {event_name} event: {r_err}")


def is_transit_task_alive(city_clean: str) -> bool:
    """
    Checks if a GTFS/transit task for city_clean is genuinely active.
    Returns False if the Celery task has terminated or is not running on any worker,
    if no task_id is tracked, or if cancelled flag is active in Redis.
    Performs auto-cleanup of stale Redis tracking keys if the task is dead.
    """
    city_clean = city_slug(city_clean) or city_clean.strip().lower()
    try:
        import redis

        from app.celery_app import app as celery_app

        redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        r = redis.from_url(redis_url)

        if r.get(f"paladio:transit_cancelled:{city_clean}"):
            return False

        task_id = r.get(f"paladio:transit_task_id:{city_clean}")
        task_id_str = (
            task_id.decode("utf-8", errors="ignore")
            if isinstance(task_id, bytes)
            else (str(task_id) if task_id else None)
        )

        # Inspect Celery worker active and reserved task lists directly
        inspector = celery_app.control.inspect(timeout=0.5)
        active_map = inspector.active() or {} if inspector else {}
        reserved_map = inspector.reserved() or {} if inspector else {}

        running_tasks = [
            t
            for t_list in list(active_map.values()) + list(reserved_map.values())
            for t in t_list
        ]

        is_running = any(
            (task_id_str and t.get("id") == task_id_str)
            or (
                t.get("args")
                and len(t["args"]) > 0
                and city_slug(str(t["args"][0])) == city_clean
            )
            or (
                isinstance(t.get("kwargs"), dict)
                and t["kwargs"].get("city_name")
                and city_slug(str(t["kwargs"]["city_name"])) == city_clean
            )
            for t in running_tasks
            if t.get("name")
            in (
                "app.tasks.build_city_gtfs_task",
                "app.tasks.build_city_map_task",
            )
        )

        if is_running:
            return True

        # Task is not actively running in Celery worker pool: self-heal stale tracking
        if task_id_str:
            r.delete(f"paladio:transit_task_id:{city_clean}")
        curr = r.get("paladio:transit_compiler_current_city")
        if curr and (
            (
                hasattr(curr, "decode")
                and curr.decode("utf-8", errors="ignore") == city_clean
            )
            or curr == city_clean
            or curr == city_clean.encode()
        ):
            r.delete("paladio:transit_compiler_current_city")
            try:
                r.delete("paladio:transit_compiler_lock")
            except Exception:
                pass

        return False
    except Exception as exc:
        logger.warning(f"Error checking transit task liveness for {city_clean}: {exc}")
        return False


async def async_trigger_next_queued_city(session: Any | None = None) -> str | None:
    """
    Checks if there are any cities in TransitCacheModel marked QUEUED,
    and dispatches build_city_gtfs_task for the oldest queued city
    if it is not already actively running or in the transit_build queue.
    """
    try:
        from sqlalchemy import select

        from app.db.models import TransitCacheModel

        async def _find_next(db_session):
            stmt = (
                select(TransitCacheModel.city)
                .where(TransitCacheModel.gtfs_status == "QUEUED")
                .order_by(TransitCacheModel.updated_at.asc())
            )
            res = await db_session.execute(stmt)
            return res.scalars().all()

        if session is not None:
            queued_cities = await _find_next(session)
        else:
            session_maker, task_engine = _get_task_session_maker()
            try:
                async with session_maker() as new_session:
                    queued_cities = await _find_next(new_session)
            finally:
                await task_engine.dispose()

        if not queued_cities:
            return None

        import os

        import redis
        from celery.result import AsyncResult

        from app.celery_app import app as celery_app

        redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        r = redis.from_url(redis_url)

        compiler_lock = r.lock("paladio:transit_compiler_lock", timeout=7200)
        curr = r.get("paladio:transit_compiler_current_city")
        curr_str = (
            curr.decode("utf-8", errors="ignore")
            if isinstance(curr, bytes)
            else str(curr or "")
        )

        for q_city in queued_cities:
            # Check if this city is already holding the lock
            if compiler_lock.locked() and curr_str == q_city:
                return q_city

            # Check if this city is already waiting in Celery transit_build queue
            raw_tasks = r.lrange("transit_build", 0, -1)
            in_queue = any(q_city.encode() in t for t in raw_tasks)

            task_id = r.get(f"paladio:transit_task_id:{q_city}")
            task_failed = False
            if task_id:
                task_id_str = (
                    task_id.decode("utf-8", errors="ignore")
                    if isinstance(task_id, bytes)
                    else str(task_id)
                )
                res = AsyncResult(task_id_str, app=celery_app)
                if res.ready() and res.state in ("FAILURE", "REVOKED"):
                    task_failed = True

            # If not in transit_build queue, or if the task previously failed:
            if not in_queue or task_failed:
                logger.info(f"Advancing queue: triggering queued city '{q_city}'")
                task = build_city_gtfs_task.delay(city_name=q_city)
                try:
                    r.set(f"paladio:transit_task_id:{q_city}", task.id, ex=86400)
                except Exception:
                    pass
                return q_city
            else:
                return q_city
        return None
    except Exception as exc:
        logger.warning(f"Error checking next queued city: {exc}")
        return None


def trigger_next_queued_city() -> str | None:
    """Synchronous wrapper for async_trigger_next_queued_city."""
    return _run_async(async_trigger_next_queued_city())


async def async_trigger_city_gtfs_download_if_needed(
    city_name: str,
    trip_id: str | None = None,
    session: Any | None = None,
) -> bool:
    """
    Checks if GTFS data for the city is already READY and valid.
    If not, asynchronously kicks off build_city_gtfs_task and publishes
    telemetry event to Redis so frontend is notified.
    Returns True if compilation/download was initiated, False if already READY or compiling.
    """
    if not city_name:
        return False

    city_clean = city_slug(city_name)

    try:
        import redis

        redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        r_chk = redis.from_url(redis_url)
        if r_chk.get(f"paladio:transit_cancelled:{city_clean}"):
            logger.info(
                f"Skipping GTFS auto-trigger for recently cancelled/deleted city: {city_clean}"
            )
            return False
    except Exception:
        pass

    # Check if feed exists dynamically or via override
    gtfs_override = CITY_GTFS_MAP.get(city_clean)
    if not gtfs_override:
        from app.services.gtfs_resolver_service import GTFSResolverService

        feed_info = await GTFSResolverService.resolve_gtfs_feed(city_name.strip())
        if not feed_info:
            reason_code = await GTFSResolverService.diagnose_unavailable_reason(
                city_name.strip()
            )
            msg = _unavailable_transit_message(city_name.strip(), reason_code)
            logger.info(
                f"No open GTFS transit schedule feed found for city: {city_name} ({reason_code})"
            )
            await _async_update_transit_cache(
                city_name=city_clean,
                status=TransitCacheStatus.READY.value,
                gtfs_status="UNAVAILABLE",
                quality={"unavailable_reason": reason_code},
            )
            _publish_transit_event(
                "TRANSIT_UNAVAILABLE",
                city_clean,
                city_name,
                trip_id,
                reason_code=reason_code,
                message=msg,
            )
            return False

    from sqlalchemy import select

    from app.db.models import TransitCacheModel

    async def _do_check_and_trigger(db_session):
        stmt = select(TransitCacheModel).where(TransitCacheModel.city == city_clean)
        res = await db_session.execute(stmt)
        entry = res.scalar_one_or_none()

        now = datetime.now(timezone.utc)
        if (
            entry
            and entry.gtfs_status == "READY"
            and entry.valid_until
            and entry.valid_until > now
        ):
            logger.info(
                f"GTFS data for {city_clean} is already READY and valid until {entry.valid_until}."
            )
            return False, False

        if entry and entry.gtfs_status in ("BUILDING", "QUEUED"):
            if is_transit_task_alive(city_clean):
                logger.info(
                    f"GTFS compilation for {city_clean} is already in progress ({entry.gtfs_status})."
                )
                return False, False
            else:
                logger.warning(
                    f"Detected stale/dead GTFS task for {city_clean} ({entry.gtfs_status}). Auto-recovering and triggering build."
                )

        # Determine if compilation lock is currently held or another city is compiling
        initial_status = TransitCacheStatus.BUILDING.value
        initial_gtfs = "BUILDING"
        is_locked = False
        try:
            import redis

            redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
            r = redis.from_url(redis_url)
            compiler_lock = r.lock("paladio:transit_compiler_lock", timeout=7200)
            is_locked = compiler_lock.locked()
        except (redis.RedisError, OSError):
            pass

        # Also check if any other city is currently actively BUILDING or QUEUED in DB
        stmt_active = select(TransitCacheModel).where(
            TransitCacheModel.city != city_clean,
            TransitCacheModel.gtfs_status.in_(["BUILDING", "QUEUED"]),
        )
        res_active = await db_session.execute(stmt_active)
        other_active_records = res_active.scalars().all()
        has_active_compilation = any(
            is_transit_task_alive(ar.city) for ar in other_active_records
        )

        if is_locked or has_active_compilation:
            initial_status = TransitCacheStatus.QUEUED.value
            initial_gtfs = "QUEUED"

        if not entry:
            entry = TransitCacheModel(
                city=city_clean,
                status=initial_status,
                osm_status="PENDING",
                gtfs_status=initial_gtfs,
            )
            db_session.add(entry)
        else:
            entry.status = initial_status
            entry.gtfs_status = initial_gtfs
        await db_session.commit()
        return True, initial_gtfs == "QUEUED"

    try:
        if session is not None:
            should_trigger, is_queued = await _do_check_and_trigger(session)
        else:
            session_maker, task_engine = _get_task_session_maker()
            try:
                async with session_maker() as new_session:
                    should_trigger, is_queued = await _do_check_and_trigger(new_session)
            finally:
                await task_engine.dispose()

        if not should_trigger:
            return False

        task = build_city_gtfs_task.delay(city_name=city_name.strip(), trip_id=trip_id)
        try:
            import redis

            redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
            r = redis.from_url(redis_url)
            r.set(f"paladio:transit_task_id:{city_clean}", task.id, ex=86400)
        except Exception:
            pass

        if is_queued:
            try:
                import redis

                redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
                r_q = redis.from_url(redis_url)
                r_q.set(f"paladio:transit_queued_notified:{city_clean}", "1", ex=3600)
            except Exception:
                pass
            _publish_transit_event("TRANSIT_QUEUED", city_clean, city_name, trip_id)
        return True
    except Exception as e:
        logger.error(f"Error checking/triggering GTFS download for {city_name}: {e}")
        return False


def trigger_city_gtfs_download_if_needed(
    city_name: str,
    trip_id: str | None = None,
) -> bool:
    """Synchronous wrapper for async_trigger_city_gtfs_download_if_needed."""
    return _run_async(async_trigger_city_gtfs_download_if_needed(city_name, trip_id))


def extract_gtfs_expiry(gtfs_dir: str) -> datetime:
    """
    Parses feed_info.txt or calendar.txt inside the unzipped GTFS directory
    to find when the schedule expires. Bounded by a maximum of 180 days.
    """
    now = datetime.now(timezone.utc)
    max_expiry = now + timedelta(days=180)
    candidate_date = None

    feed_info_path = os.path.join(gtfs_dir, "feed_info.txt")
    if os.path.exists(feed_info_path):
        try:
            with open(feed_info_path, mode="r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    end_str = row.get("feed_end_date")
                    if end_str:
                        candidate_date = datetime.strptime(
                            end_str.strip(), "%Y%m%d"
                        ).replace(tzinfo=timezone.utc)
                        break
        except (OSError, csv.Error, ValueError, KeyError) as e:
            logger.warning(f"Failed parsing feed_info.txt: {e}")

    if not candidate_date:
        calendar_path = os.path.join(gtfs_dir, "calendar.txt")
        if os.path.exists(calendar_path):
            try:
                with open(calendar_path, mode="r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    max_cal_date = None
                    for row in reader:
                        end_str = row.get("end_date")
                        if end_str:
                            dt = datetime.strptime(end_str.strip(), "%Y%m%d").replace(
                                tzinfo=timezone.utc
                            )
                            if max_cal_date is None or dt > max_cal_date:
                                max_cal_date = dt
                    candidate_date = max_cal_date
            except (OSError, csv.Error, ValueError, KeyError) as e:
                logger.warning(f"Failed parsing calendar.txt: {e}")

    if candidate_date:
        return min(max(candidate_date, now + timedelta(days=7)), max_expiry)

    return now + timedelta(days=90)


async def _city_exists_in_transit_cache(city_name: str) -> bool:
    from sqlalchemy import select

    from app.db.models import TransitCacheModel

    session_maker, task_engine = _get_task_session_maker()
    try:
        async with session_maker() as session:
            stmt = select(TransitCacheModel.city).where(
                TransitCacheModel.city == city_name
            )
            res = await session.execute(stmt)
            return res.scalar_one_or_none() is not None
    finally:
        await task_engine.dispose()


async def _async_update_transit_cache(
    city_name: str,
    status: str | None = None,
    osm_status: str | None = None,
    gtfs_status: str | None = None,
    derived_status: str | None = None,
    valid_until: datetime | None = None,
    feed_name: str | None = None,
    quality: dict[str, Any] | None = None,
    create_if_missing: bool = True,
):
    from sqlalchemy import select

    from app.db.models import TransitCacheModel

    session_maker, task_engine = _get_task_session_maker()
    try:
        async with session_maker() as session:
            stmt = select(TransitCacheModel).where(TransitCacheModel.city == city_name)
            res = await session.execute(stmt)
            record = res.scalar_one_or_none()
            if not record:
                if not create_if_missing:
                    return
                record = TransitCacheModel(
                    city=city_name,
                    status=status or TransitCacheStatus.BUILDING.value,
                    osm_status=osm_status or "PENDING",
                    gtfs_status=gtfs_status or "PENDING",
                    derived_status=derived_status or "PENDING",
                    valid_until=valid_until,
                    gtfs_feed_name=feed_name,
                    quality=quality,
                )
                session.add(record)
            else:
                if status is not None:
                    record.status = status
                if osm_status is not None:
                    record.osm_status = osm_status
                if gtfs_status is not None:
                    record.gtfs_status = gtfs_status
                if derived_status is not None:
                    record.derived_status = derived_status
                if valid_until is not None:
                    record.valid_until = valid_until
                if feed_name is not None:
                    record.gtfs_feed_name = feed_name
                if quality is not None:
                    existing_q = dict(record.quality or {})
                    existing_q.update(quality)
                    record.quality = existing_q
            await session.commit()
    finally:
        await task_engine.dispose()


@app.task(
    bind=True,
    name="app.tasks.build_city_map_task",
    autoretry_for=(httpx.RequestError,),
    retry_backoff=True,
    max_retries=1,
)
def build_city_map_task(self, city_name: str, trip_id: str | None = None):
    """
    Downloads OSM road data for the city and queues the asynchronous GTFS schedule task.
    """
    logger.info(f"Task {self.request.id}: Starting OSM road ingestion for {city_name}")

    city_lower = city_slug(city_name)

    # 1. Mark cache status in DB
    try:
        _run_async(
            _async_update_transit_cache(
                city_name=city_lower,
                status=TransitCacheStatus.BUILDING.value,
                osm_status="BUILDING",
            )
        )
    except (SQLAlchemyError, OSError, RuntimeError) as e:
        logger.warning(f"Could not set transit_cache BUILDING status: {e}")

    try:
        from app.services.osm_map_service import OSMMapService

        url, file_name = _run_async(
            OSMMapService.resolve_osm_pbf_url(city_name.strip())
        )
        osm_dir = os.environ.get("OSM_PBF_DIR", "/custom_files")
        dest_path = os.path.join(osm_dir, file_name)

        # Download OSM .pbf if not present
        if not os.path.exists(dest_path) or os.path.getsize(dest_path) == 0:
            logger.info(f"Downloading {url} to {dest_path}...")
            urllib.request.urlretrieve(url, dest_path)
            logger.info(f"Successfully downloaded {file_name}.")
        else:
            logger.info(f"OSM file {file_name} already present at {dest_path}.")

        # Mark OSM road network as READY
        _run_async(
            _async_update_transit_cache(
                city_name=city_lower,
                osm_status="READY",
                feed_name=file_name,
            )
        )

        # Trigger background GTFS schedule compilation
        build_city_gtfs_task.delay(city_name=city_name.strip(), trip_id=trip_id)

        return {
            "status": "success",
            "city": city_lower,
            "osm_status": "READY",
            "file": file_name,
        }

    except (
        urllib.error.URLError,
        OSError,
        ValueError,
        httpx.HTTPError,
        RuntimeError,
        KeyError,
    ) as exc:
        logger.error(f"Failed to ingest OSM map for {city_name}: {exc}")
        try:
            asyncio.run(
                _async_update_transit_cache(
                    city_name=city_lower,
                    status=TransitCacheStatus.FAILED.value,
                    osm_status="FAILED",
                )
            )
        except (SQLAlchemyError, OSError, RuntimeError) as db_err:
            logger.warning(f"Could not update status to FAILED in DB: {db_err}")
        raise


def cleanup_city_gtfs_resources(city_clean: str) -> None:
    """
    Cleans up all resources associated with a city's GTFS build:
    1. Removes extracted GTFS feeds directory and temporary zip files.
    2. Cleans Valhalla container transit tiles and kills lingering compilation commands.
    3. Releases compiler locks and deletes cancellation/task tracking keys in Redis.
    """
    import redis

    safe_city = city_slug(os.path.basename(city_clean))
    if not safe_city:
        return

    gtfs_base = os.path.realpath(os.environ.get("GTFS_BASE_DIR", "/gtfs_feeds"))
    gtfs_base_prefix = os.path.join(gtfs_base, "")
    gtfs_dest_dir = os.path.realpath(os.path.join(gtfs_base, safe_city))
    if (
        gtfs_dest_dir.startswith(gtfs_base_prefix)
        and gtfs_dest_dir != gtfs_base
        and os.path.commonpath([gtfs_base, gtfs_dest_dir]) == gtfs_base
    ) and os.path.exists(gtfs_dest_dir):
        shutil.rmtree(gtfs_dest_dir, ignore_errors=True)
        logger.info(f"Removed GTFS feed directory: {gtfs_dest_dir}")

    tmp_base = os.path.realpath("/tmp")
    tmp_base_prefix = os.path.join(tmp_base, "")
    zip_tmp = os.path.realpath(os.path.join(tmp_base, f"{safe_city}_gtfs.zip"))
    if (
        zip_tmp.startswith(tmp_base_prefix)
        and zip_tmp != tmp_base
        and os.path.commonpath([tmp_base, zip_tmp]) == tmp_base
    ) and os.path.exists(zip_tmp):
        try:
            os.remove(zip_tmp)
        except OSError:
            pass

    # Valhalla container restart no longer needed (transit compilation decommissioned)

    # Redis cleanup
    try:
        redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
        r = redis.from_url(redis_url)
        # Note: do not delete paladio:transit_cancelled:{city_clean} here so in-flight tasks abort
        r.delete(f"paladio:transit_task_id:{city_clean}")
        curr = r.get("paladio:transit_compiler_current_city")
        if curr and (
            curr.decode("utf-8", errors="ignore") == city_clean
            or curr == city_clean.encode()
        ):
            r.delete("paladio:transit_compiler_lock")
            r.delete("paladio:transit_compiler_current_city")
    except Exception as r_err:
        logger.debug(f"Redis cleanup note for {city_clean}: {r_err}")


@app.task(
    bind=True,
    name="app.tasks.cleanup_city_gtfs_task",
)
def cleanup_city_gtfs_task(self, city_name: str):
    """Celery task to execute full GTFS cleanup for a city on the worker container."""
    city_clean = city_slug(city_name)
    cleanup_city_gtfs_resources(city_clean)
    return {"status": "cleaned", "city": city_clean}


@app.task(
    bind=True,
    name="app.tasks.build_city_gtfs_task",
    autoretry_for=(httpx.RequestError,),
    retry_backoff=True,
    max_retries=1,
)
def build_city_gtfs_task(self, city_name: str, trip_id: str | None = None):
    """
    Downloads GTFS public transit data in the background, sanitizes feed files,
    dispatches database transit derivation, and publishes telemetry notifications to Redis.
    """
    import redis

    logger.info(
        f"Task {self.request.id}: Starting sequential GTFS compilation for {city_name}"
    )

    city_lower = city_slug(city_name)

    redis_url = os.getenv("REDIS_URL", "redis://redis:6379/0")
    r = redis.from_url(redis_url)

    # 0. Early check: abort if cancelled or if record was deleted from database
    if r.get(f"paladio:transit_cancelled:{city_lower}"):
        logger.info(
            f"Task {self.request.id}: Aborting build for {city_lower} - cancelled flag active."
        )
        return {"status": "cancelled", "city": city_lower}

    if not _run_async(_city_exists_in_transit_cache(city_lower)):
        logger.info(
            f"Task {self.request.id}: Aborting build for {city_lower} - city not found in transit_cache (deleted)."
        )
        return {"status": "cancelled", "city": city_lower}

    try:
        task_id = getattr(self.request, "id", None)
        if task_id:
            r.set(f"paladio:transit_task_id:{city_lower}", task_id, ex=86400)
    except Exception:
        pass
    lock = r.lock("paladio:transit_compiler_lock", timeout=7200, blocking_timeout=None)

    # 1. Distributed lock handling: check if another compilation holds lock
    acquired = lock.acquire(blocking=False)
    if not acquired:
        current_city_raw = r.get("paladio:transit_compiler_current_city")
        current_city = (
            current_city_raw.decode("utf-8", errors="ignore")
            if hasattr(current_city_raw, "decode")
            else (str(current_city_raw) if current_city_raw else None)
        )
        if current_city and current_city == city_lower:
            logger.info(
                f"Duplicate task for {city_lower} detected while {city_lower} is already compiling. Cleanly exiting duplicate."
            )
            return {"status": "duplicate_aborted", "city": city_lower}

        # Auto-recover if lock is orphaned by a dead worker task
        if current_city and not is_transit_task_alive(current_city):
            logger.warning(
                f"Detected orphaned transit compiler lock held for dead task {current_city}. Breaking lock and proceeding."
            )
            try:
                r.delete("paladio:transit_compiler_lock")
                r.delete("paladio:transit_compiler_current_city")
            except Exception:
                pass
            acquired = lock.acquire(blocking=False)

        if not acquired:
            if r.get(f"paladio:transit_cancelled:{city_lower}") or not _run_async(
                _city_exists_in_transit_cache(city_lower)
            ):
                logger.info(
                    f"Aborting build for {city_lower} before queueing - cancelled or deleted."
                )
                return {"status": "cancelled", "city": city_lower}

            logger.info(
                f"Transit compiler lock is held by another process. Marking {city_lower} as QUEUED."
            )
            _run_async(
                _async_update_transit_cache(
                    city_name=city_lower,
                    status=TransitCacheStatus.QUEUED.value,
                    gtfs_status="QUEUED",
                    create_if_missing=False,
                )
            )
            try:
                already_notified = r.get(
                    f"paladio:transit_queued_notified:{city_lower}"
                )
                if not already_notified:
                    r.set(f"paladio:transit_queued_notified:{city_lower}", "1", ex=3600)
                    _publish_transit_event(
                        "TRANSIT_QUEUED", city_lower, city_name, trip_id
                    )
            except Exception:
                _publish_transit_event("TRANSIT_QUEUED", city_lower, city_name, trip_id)

            # Loop-wait with short timeout so cancellation, deletion, or lock-holder death recovers promptly
            while not acquired:
                if r.get(f"paladio:transit_cancelled:{city_lower}"):
                    logger.info(
                        f"Transit build for {city_lower} was cancelled while waiting in queue."
                    )
                    return {"status": "cancelled", "city": city_lower}
                curr_city_raw = r.get("paladio:transit_compiler_current_city")
                curr_city = (
                    curr_city_raw.decode("utf-8", errors="ignore")
                    if hasattr(curr_city_raw, "decode")
                    else (str(curr_city_raw) if curr_city_raw else None)
                )
                if curr_city and not is_transit_task_alive(curr_city):
                    logger.warning(
                        f"Lock holder {curr_city} died while in queue. Breaking lock."
                    )
                    try:
                        r.delete("paladio:transit_compiler_lock")
                        r.delete("paladio:transit_compiler_current_city")
                    except Exception:
                        pass
                acquired = lock.acquire(blocking=True, blocking_timeout=2)
                if acquired:
                    logger.info(
                        f"Acquired transit compiler lock for {city_lower} after queue wait."
                    )

    # Check if compilation was cancelled while waiting in queue
    try:
        if r.get(f"paladio:transit_cancelled:{city_lower}") or not _run_async(
            _city_exists_in_transit_cache(city_lower)
        ):
            logger.info(
                f"Transit build for {city_lower} was cancelled/deleted while in queue."
            )
            cleanup_city_gtfs_resources(city_lower)
            try:
                lock.release()
            except Exception:
                pass
            return {"status": "cancelled", "city": city_lower}
        r.set("paladio:transit_compiler_current_city", city_lower, ex=7200)
    except Exception:
        pass

    try:
        # 2. Lock is acquired: update status to BUILDING and publish events
        _run_async(
            _async_update_transit_cache(
                city_name=city_lower,
                status=TransitCacheStatus.BUILDING.value,
                gtfs_status="BUILDING",
                derived_status="BUILDING",
                create_if_missing=False,
            )
        )
        try:
            r.delete(f"paladio:transit_queued_notified:{city_lower}")
        except Exception:
            pass
        _publish_transit_event(
            "TRANSIT_DOWNLOAD_STARTED", city_lower, city_name, trip_id
        )

        # 3. Resolve GTFS feed URL dynamically (or via override map)
        gtfs_url = CITY_GTFS_MAP.get(city_lower)
        if not gtfs_url:
            from app.services.gtfs_resolver_service import GTFSResolverService

            feed_info = _run_async(
                GTFSResolverService.resolve_gtfs_feed(city_name.strip())
            )
            if feed_info:
                gtfs_url = feed_info.download_url
            else:
                reason_code = _run_async(
                    GTFSResolverService.diagnose_unavailable_reason(city_name.strip())
                )
                msg = _unavailable_transit_message(city_name.strip(), reason_code)
                logger.warning(
                    f"No open GTFS schedule feed found in global catalog for {city_name} ({reason_code}). "
                    "Skipping GTFS compilation cleanly without mocked fallbacks."
                )
                _run_async(
                    _async_update_transit_cache(
                        city_name=city_lower,
                        gtfs_status="UNAVAILABLE",
                        derived_status="UNAVAILABLE",
                        status=TransitCacheStatus.UNAVAILABLE.value,
                        quality={"unavailable_reason": reason_code},
                        create_if_missing=False,
                    )
                )
                _publish_transit_event(
                    "TRANSIT_UNAVAILABLE",
                    city_lower,
                    city_name,
                    trip_id,
                    reason_code=reason_code,
                    message=msg,
                )
                return {"status": "unavailable", "city": city_lower}

        gtfs_base = os.environ.get("GTFS_BASE_DIR", "/gtfs_feeds")
        gtfs_dest_dir = f"{gtfs_base}/{city_lower}"
        valid_until = datetime.now(timezone.utc) + timedelta(days=90)

        os.makedirs(gtfs_dest_dir, exist_ok=True)
        zip_tmp = f"/tmp/{city_lower}_gtfs.zip"
        logger.info(f"Downloading GTFS feed from {gtfs_url} to {zip_tmp}...")
        try:
            download_headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                ),
                "Accept": "application/zip, application/octet-stream, */*",
            }
            with (
                httpx.Client(follow_redirects=True, timeout=60.0) as client,
                client.stream("GET", gtfs_url, headers=download_headers) as resp,
            ):
                resp.raise_for_status()
                with open(zip_tmp, "wb") as out_f:
                    out_f.writelines(resp.iter_bytes(chunk_size=65536))

            with zipfile.ZipFile(zip_tmp, "r") as zip_ref:
                target_base = os.path.abspath(gtfs_dest_dir)
                for member in zip_ref.infolist():
                    member_path = os.path.abspath(
                        os.path.join(target_base, member.filename)
                    )
                    if os.path.commonpath([target_base, member_path]) != target_base:
                        raise ValueError(
                            f"Zip Slip attempt detected in member: {member.filename}"
                        )
                    zip_ref.extract(member, target_base)
            if os.path.exists(zip_tmp):
                os.remove(zip_tmp)
            valid_until = extract_gtfs_expiry(gtfs_dest_dir)
        except (
            httpx.HTTPError,
            urllib.error.URLError,
            OSError,
            zipfile.BadZipFile,
            ValueError,
        ) as gtfs_err:
            logger.warning(f"Could not extract GTFS feed for {city_name}: {gtfs_err}")
            _run_async(
                _async_update_transit_cache(
                    city_name=city_lower,
                    gtfs_status="UNAVAILABLE",
                    derived_status="UNAVAILABLE",
                    status=TransitCacheStatus.UNAVAILABLE.value,
                    create_if_missing=False,
                )
            )
            _publish_transit_event(
                "TRANSIT_UNAVAILABLE",
                city_lower,
                city_name,
                trip_id,
                message=f"Failed to download or extract GTFS feed for {city_name}: {gtfs_err}",
            )
            return {"status": "unavailable", "city": city_lower}

        # 4. Auto-Sanitization: dynamically resolve bounds and metropolitan coordinates
        if os.path.exists(gtfs_dest_dir):
            from app.services.osm_map_service import OSMMapService

            dynamic_bounds = _run_async(
                OSMMapService.get_city_extract_bounds(city_name)
            )

            center_lat, center_lon = None, None
            try:
                from app.adapters.repositories.sql_city_repository import (
                    SqlCityRepository,
                )

                async def _get_city_coords():
                    s_maker, eng = _get_task_session_maker()
                    try:
                        async with s_maker() as s:
                            c_repo = SqlCityRepository(s)
                            c_ent = await c_repo.find_by_name_or_alias(
                                city_name.strip()
                            )
                            if not c_ent and city_lower != city_name.strip().lower():
                                c_ent = await c_repo.find_by_name_or_alias(city_lower)
                            if c_ent:
                                return c_ent.center_lat, c_ent.center_lon
                        return None, None
                    finally:
                        await eng.dispose()

                center_lat, center_lon = _run_async(_get_city_coords())
            except Exception as coord_err:
                logger.debug(f"City repo lookup skipped for GTFS pruning: {coord_err}")

            if center_lat is None or center_lon is None:
                try:
                    from app.infrastructure.providers.osm_city_ingest import (
                        geocode_city,
                    )

                    query_name = city_name.strip().replace("_", " ").replace("-", " ")
                    geo = _run_async(geocode_city(query_name))
                    center_lat, center_lon = geo.lat, geo.lon
                except Exception as geo_err:
                    logger.debug(f"Geocoding skipped for GTFS pruning: {geo_err}")

            sanitize_gtfs_feed(
                gtfs_dest_dir,
                bounds=dynamic_bounds,
                center_lat=center_lat,
                center_lon=center_lon,
                max_radius_km=70.0,
            )

            # Check if any valid stops remain after sanitization
            stops_file = os.path.join(gtfs_dest_dir, "stops.txt")
            has_stops = False
            if os.path.exists(stops_file):
                try:
                    with open(stops_file, "r", encoding="utf-8") as sf:
                        reader = csv.DictReader(sf)
                        for _ in reader:
                            has_stops = True
                            break
                except Exception:
                    has_stops = False

            if not has_stops:
                logger.warning(
                    f"No valid transit stops found for {city_name}. Marking transit as UNAVAILABLE."
                )
                _run_async(
                    _async_update_transit_cache(
                        city_name=city_lower,
                        gtfs_status="UNAVAILABLE",
                        derived_status="UNAVAILABLE",
                        status=TransitCacheStatus.UNAVAILABLE.value,
                        quality={"unavailable_reason": "NO_VALID_STOPS"},
                        create_if_missing=False,
                    )
                )
                _publish_transit_event(
                    "TRANSIT_UNAVAILABLE",
                    city_lower,
                    city_name,
                    trip_id,
                    reason_code="NO_VALID_STOPS",
                    message=_unavailable_transit_message(
                        city_name.strip(), "NO_VALID_STOPS"
                    ),
                )
                return {"status": "unavailable", "city": city_lower}

        # 4a. Queue database transit derivation immediately after download and pruning
        try:
            derive_city_transit_task.delay(city_name=city_lower, trip_id=trip_id)
            logger.info(f"Dispatched derive_city_transit_task for {city_lower}")
        except Exception as derive_dispatch_err:
            logger.warning(
                f"Could not dispatch derive_city_transit_task for {city_lower}: {derive_dispatch_err}"
            )

        # 4b. Update cache and publish download completion
        logger.info(
            f"GTFS download and sanitization complete for {city_lower}. Updating cache to READY."
        )

        _run_async(
            _async_update_transit_cache(
                city_name=city_lower,
                status=TransitCacheStatus.READY.value,
                osm_status="READY",
                gtfs_status="READY",
                derived_status="BUILDING",
                valid_until=valid_until,
                create_if_missing=False,
            )
        )
        _publish_transit_event("TRANSIT_TILES_READY", city_lower, city_name, trip_id)

        return {
            "status": "success",
            "city": city_lower,
            "gtfs_status": "READY",
            "valid_until": valid_until.isoformat() if valid_until else None,
        }

    except Exception as exc:
        logger.error(f"Failed GTFS compilation for {city_name}: {exc}")
        try:
            _run_async(
                _async_update_transit_cache(
                    city_name=city_lower,
                    status=TransitCacheStatus.FAILED.value,
                    gtfs_status="FAILED",
                    derived_status="FAILED",
                    create_if_missing=False,
                )
            )
        except (SQLAlchemyError, OSError, RuntimeError) as db_err:
            logger.warning(f"Could not update gtfs_status to FAILED: {db_err}")
        _publish_transit_event(
            "TRANSIT_COMPILE_FAILED", city_lower, city_name, trip_id, error=str(exc)
        )
        raise
    finally:
        try:
            curr = r.get("paladio:transit_compiler_current_city")
            if curr and (
                curr.decode("utf-8", errors="ignore") == city_lower
                or curr == city_lower.encode()
            ):
                r.delete("paladio:transit_compiler_current_city")
            r.delete(f"paladio:transit_task_id:{city_lower}")
        except Exception:
            pass
        try:
            lock.release()
            logger.info(f"Cleanly released transit compiler lock for {city_name}.")
        except (redis.exceptions.LockError, redis.RedisError) as lock_err:
            logger.debug(f"Lock release note for {city_name}: {lock_err}")
        try:
            trigger_next_queued_city()
        except Exception as q_err:
            logger.debug(f"Queue advancement note for {city_name}: {q_err}")


@app.task(
    bind=True,
    name="app.tasks.derive_city_transit_task",
    max_retries=2,
    default_retry_delay=10,
)
def derive_city_transit_task(
    self, city_name: str, trip_id: str | None = None
) -> dict[str, Any]:
    """
    Derives compact, high-performance PostgreSQL tables from the pruned GTFS feed
    for the specified city. Operates safely with versioned builds and atomic active_build_id swap.
    """
    from sqlalchemy import select

    from app.db.models import TransitCacheModel
    from app.services.transit_derivation_service import TransitDerivationService

    city_lower = city_slug(city_name)
    gtfs_base = os.getenv("GTFS_BASE_DIR", "/gtfs_feeds")
    logger.info(f"Task {self.request.id}: Starting transit derivation for {city_lower}")

    async def _derive():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                service = TransitDerivationService(session, gtfs_base_dir=gtfs_base)
                result = await service.derive_city(city_lower)
                _publish_transit_event(
                    "TRANSIT_DERIVATION_READY",
                    city_lower,
                    city_name,
                    trip_id,
                    build_id=result.get("build_id"),
                )
                return result
            except Exception as e:
                logger.error(f"Transit derivation failed for {city_lower}: {e}")
                # Update derived_status to FAILED without altering active_build_id
                try:
                    await session.rollback()
                    q_cache = await session.execute(
                        select(TransitCacheModel).where(
                            TransitCacheModel.city == city_lower
                        )
                    )
                    c_row = q_cache.scalars().first()
                    if c_row:
                        c_row.derived_status = "FAILED"
                        await session.commit()
                except Exception as db_err:
                    logger.warning(
                        f"Failed to record FAILED derived_status for {city_lower}: {db_err}"
                    )

                _publish_transit_event(
                    "TRANSIT_DERIVATION_FAILED",
                    city_lower,
                    city_name,
                    trip_id,
                    error=str(e),
                )
                raise
            finally:
                await engine.dispose()

    return _run_async(_derive())


@app.task(name="app.tasks.daily_flight_sweep_task")
def daily_flight_sweep_task(
    pilot_routes: list[list[str]] | None = None,
    spread_across_day: bool = True,
) -> dict[str, Any]:
    """Celery task running daily forward calendar flight sweep."""
    from app.engine.market.config import config
    from app.engine.market.sweep import run_daily_flight_sweep

    if not config.ENABLE_SWEEP:
        logger.info(
            "[Daily Sweep] Flight sweep stage disabled by kill switch (MARKET_ENABLE_SWEEP)."
        )
        return {"status": "disabled", "routes_ok": 0, "ticks_inserted": 0}

    async def _sweep():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                converted = [tuple(p) for p in pilot_routes] if pilot_routes else None
                return await run_daily_flight_sweep(
                    session=session,
                    pilot_routes=converted,
                    spread_across_day=spread_across_day,
                )
            finally:
                await engine.dispose()

    return _run_async(_sweep())


@app.task(name="app.tasks.daily_baseline_compute_task")
def daily_baseline_compute_task(*args, **kwargs) -> dict[str, Any]:
    """Celery task computing statistical route baselines."""
    from app.engine.market.baselines import compute_route_baselines
    from app.engine.market.config import config

    if not config.ENABLE_BASELINES:
        logger.info(
            "[Daily Baselines] Baseline stage disabled by kill switch (MARKET_ENABLE_BASELINES)."
        )
        return {"status": "disabled", "baselines_computed": 0}

    async def _compute():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                count = await compute_route_baselines(session)
                return {"status": "completed", "baselines_computed": count}
            finally:
                await engine.dispose()

    return _run_async(_compute())


@app.task(name="app.tasks.daily_deal_detection_task")
def daily_deal_detection_task(*args, **kwargs) -> dict[str, Any]:
    """Celery task executing deal detection, live verification, and lodging gates."""
    from app.engine.market.config import config
    from app.engine.market.detector import run_deal_detection_scan

    if not config.ENABLE_DETECTION:
        logger.info(
            "[Daily Detection] Detection stage disabled by kill switch (MARKET_ENABLE_DETECTION)."
        )
        return {"status": "disabled", "deals_detected": 0}

    async def _detect():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                deals = await run_deal_detection_scan(session)
                return {"status": "completed", "deals_detected": len(deals)}
            finally:
                await engine.dispose()

    return _run_async(_detect())


@app.task(name="app.tasks.daily_market_pipeline_task")
def daily_market_pipeline_task(
    pilot_routes: list[list[str]] | None = None,
    spread_across_day: bool = True,
) -> dict[str, Any]:
    """
    Daily orchestrated market pipeline task:
    sweep -> baselines -> detection (including verification & hotels).
    Guarded by Redis lock 'paladio:market:daily_chain_lock' to prevent overlapping runs.
    """
    import redis

    from app.celery_app import redis_url
    from app.engine.market.baselines import compute_route_baselines
    from app.engine.market.config import config
    from app.engine.market.detector import run_deal_detection_scan
    from app.engine.market.sweep import run_daily_flight_sweep

    r = redis.Redis.from_url(redis_url)
    lock = r.lock("paladio:market:daily_chain_lock", timeout=82800, blocking=False)
    acquired = lock.acquire()
    if not acquired:
        logger.warning(
            "[Daily Pipeline] Another market pipeline run is currently in progress. "
            "Skipping to prevent overlapping execution."
        )
        return {"status": "skipped", "reason": "lock_acquired"}

    try:

        async def _run_pipeline():
            session_maker, engine = _get_task_session_maker()
            try:
                # Stage 1: Sweep
                sweep_res: dict[str, Any] = {}
                if not config.ENABLE_SWEEP:
                    logger.info("[Daily Pipeline] Sweep disabled by kill switch.")
                    sweep_res = {
                        "status": "disabled",
                        "routes_ok": 0,
                        "ticks_inserted": 0,
                    }
                else:
                    converted = (
                        [tuple(p) for p in pilot_routes] if pilot_routes else None
                    )
                    try:
                        async with session_maker() as session:
                            sweep_res = await run_daily_flight_sweep(
                                session=session,
                                pilot_routes=converted,
                                spread_across_day=spread_across_day,
                            )
                    except Exception as sweep_err:
                        logger.error(f"[Daily Pipeline] Sweep stage error: {sweep_err}")
                        sweep_res = {"status": "failed", "error": str(sweep_err)}

                # Stage 2: Baselines
                baselines_res: dict[str, Any] = {}
                if not config.ENABLE_BASELINES:
                    logger.info("[Daily Pipeline] Baselines disabled by kill switch.")
                    baselines_res = {"status": "disabled", "baselines_computed": 0}
                else:
                    try:
                        async with session_maker() as session:
                            b_count = await compute_route_baselines(session)
                            baselines_res = {
                                "status": "completed",
                                "baselines_computed": b_count,
                            }
                    except Exception as base_err:
                        logger.error(
                            f"[Daily Pipeline] Baselines stage error: {base_err}"
                        )
                        baselines_res = {"status": "failed", "error": str(base_err)}

                # Stage 3: Detection & Verification & Hotels
                detection_res: dict[str, Any] = {}
                if not config.ENABLE_DETECTION:
                    logger.info("[Daily Pipeline] Detection disabled by kill switch.")
                    detection_res = {"status": "disabled", "deals_detected": 0}
                else:
                    try:
                        async with session_maker() as session:
                            deals = await run_deal_detection_scan(session)
                            detection_res = {
                                "status": "completed",
                                "deals_detected": len(deals),
                            }
                    except Exception as det_err:
                        logger.error(
                            f"[Daily Pipeline] Detection stage error: {det_err}"
                        )
                        detection_res = {"status": "failed", "error": str(det_err)}

                pipeline_status = (
                    "failed"
                    if (
                        sweep_res.get("status") == "failed"
                        and baselines_res.get("status") == "failed"
                    )
                    else "completed"
                )
                return {
                    "status": pipeline_status,
                    "sweep": sweep_res,
                    "baselines": baselines_res,
                    "detection": detection_res,
                }
            finally:
                await engine.dispose()

        return _run_async(_run_pipeline())
    finally:
        try:
            lock.release()
        except Exception as lock_err:
            logger.warning(f"[Daily Pipeline] Failed to release Redis lock: {lock_err}")


@app.task(name="app.tasks.backfill_route_corpus_task")
def backfill_route_corpus_task(
    origin_iata: str, destination_code: str, months_ahead: int | None = None
) -> dict[str, Any]:
    """Celery background task performing multi-month forward calendar sweep for a route."""
    from app.engine.market.corpus import backfill_route_corpus

    async def _backfill():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                res = await backfill_route_corpus(
                    session=session,
                    origin_iata=origin_iata,
                    destination_code=destination_code,
                    months_ahead=months_ahead,
                )
                try:
                    prewarm_route_lodging_task.delay(
                        origin_iata, destination_code, top_n=5
                    )
                except Exception as ex:
                    logger.warning(
                        f"Could not enqueue prewarm_route_lodging_task: {ex}"
                    )
                return res
            finally:
                await engine.dispose()

    return _run_async(_backfill())


@app.task(name="app.tasks.prewarm_route_lodging_task")
def prewarm_route_lodging_task(
    origin_iata: str, destination_code: str, top_n: int = 5
) -> dict[str, Any]:
    """
    Celery background task that pre-warms authentic hotel observations
    exclusively for the top candidate flight deal dates.
    Zero hardcoded data, zero mock data.
    """
    from datetime import date, timedelta

    from app.engine.market.adapters import OpenLodgingFeed
    from app.engine.market.corpus import get_top_candidate_deal_dates
    from app.engine.market.ingest import ingest_lodging_ticks

    async def _prewarm():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                dates = await get_top_candidate_deal_dates(
                    session, origin_iata, destination_code, limit=top_n
                )
                if not dates:
                    return {"status": "skipped", "reason": "no candidate flight dates"}

                feed = OpenLodgingFeed()
                total_ingested = 0
                for d_str in dates:
                    cin = date.fromisoformat(d_str)
                    cout = cin + timedelta(days=3)
                    try:
                        count = await ingest_lodging_ticks(
                            session=session,
                            destination_code=destination_code,
                            check_in=cin,
                            check_out=cout,
                            feed=feed,
                        )
                        total_ingested += count
                    except Exception as err:
                        logger.warning(f"[Lodging Prewarm] Date {cin} failed: {err}")

                return {
                    "status": "completed",
                    "destination_code": destination_code,
                    "dates_scanned": dates,
                    "ticks_ingested": total_ingested,
                }
            finally:
                await engine.dispose()

    return _run_async(_prewarm())


@app.task(
    bind=True,
    name="app.tasks.reconcile_interrupted_transit_builds",
)
def reconcile_interrupted_transit_builds(self):
    """
    Scans the transit_cache database for cities that were interrupted mid-compilation
    (status BUILDING or QUEUED) when containers crashed or were restarted, and re-queues them.
    Ensures safe, automatic resumption of the sequential GTFS compilation pipeline.
    """
    from sqlalchemy import select

    from app.db.models import TransitCacheModel

    logger.info("Scanning for interrupted transit builds to resume...")

    async def _scan():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                stmt = select(TransitCacheModel).where(
                    TransitCacheModel.status.in_(
                        [
                            TransitCacheStatus.BUILDING.value,
                            TransitCacheStatus.QUEUED.value,
                        ]
                    )
                )
                res = await session.execute(stmt)
                return [row.city for row in res.scalars().all()]
            finally:
                await engine.dispose()

    interrupted_cities = _run_async(_scan())
    resumed = []

    for city in interrupted_cities:
        # Check if a task is already alive for this city
        if not is_transit_task_alive(city):
            logger.info(f"Resuming interrupted transit build for city: {city}")
            build_city_gtfs_task.delay(city_name=city)
            resumed.append(city)
        else:
            logger.info(f"Task for city {city} is already active, skipping re-queue.")

    return {"status": "reconciled", "resumed_cities": resumed}


@app.task(
    name="app.tasks.periodic_autoupdate_check_task",
    queue="celery",
)
def periodic_autoupdate_check_task() -> dict[str, Any]:
    """
    Checks the GitHub repository for updates and discovers new release notes and features.
    If auto_update_enabled is set to True in the configuration, automatically downloads it;
    otherwise records the update in the database so the user is notified with patch notes and prompted to install.
    """
    from app.services.updater_service import UpdaterService

    async def _run():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                logger.info("Running periodic GitHub update check...")
                result = await UpdaterService.check_for_updates(
                    session=session, force_download=False
                )
                return {"status": "completed", "result": result}
            finally:
                await engine.dispose()

    return _run_async(_run())


@app.task(
    name="app.tasks.retrain_taste_profiles_task",
    queue="celery",
)
def retrain_taste_profiles_task(max_users: int = 100) -> dict[str, Any]:
    """
    Periodic Celery Beat job that ingests kept stops from completed trips
    and refits per-user CPU TasteRankerModel weights from accumulated taste events.
    """
    from app.application.taste.taste_service import TasteService

    async def _run():
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                stats = await TasteService.retrain_active_profiles(
                    session=session, max_users=max_users
                )
                return {"status": "completed", **stats}
            finally:
                await engine.dispose()

    return _run_async(_run())


@app.task(
    name="app.tasks.guardian_check_active_trips_task",
    queue="celery",
)
def guardian_check_active_trips_task() -> dict[str, Any]:
    """
    Periodic Celery Beat job that scans upcoming trips (<=14 days) strictly for
    users who opted into Trip Guardian AND have an LLM configured. Zero-LLM users
    are skipped immediately with no overhead.
    """
    from datetime import date, timedelta

    from sqlalchemy import select

    from app.db.models import TripModel, UserModel
    from app.swarm.llm_gate import check_llm_agent_capability

    async def _run() -> dict[str, Any]:
        session_maker, engine = _get_task_session_maker()
        async with session_maker() as session:
            try:
                cap = await check_llm_agent_capability(session=session)
                if not cap.available:
                    return {
                        "status": "skipped",
                        "reason": cap.reason,
                        "checked_trips": 0,
                    }

                today = date.today()
                horizon = today + timedelta(days=14)
                stmt = (
                    select(TripModel, UserModel)
                    .join(UserModel, TripModel.user_id == UserModel.id)
                    .where(
                        TripModel.start_date >= today,
                        TripModel.start_date <= horizon,
                    )
                )
                rows = (await session.execute(stmt)).all()
                eligible = 0
                for _trip, user in rows:
                    prefs = (
                        user.preferences if isinstance(user.preferences, dict) else {}
                    )
                    if not prefs.get("guardian_enabled"):
                        continue
                    eligible += 1
                return {
                    "status": "completed",
                    "checked_trips": eligible,
                }
            finally:
                await engine.dispose()

    return _run_async(_run())
