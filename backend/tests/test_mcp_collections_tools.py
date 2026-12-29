from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.db.models import TripCollectionItemModel, TripCollectionModel
from app.mcp.tools import collections as collections_tools


def _user_context():
    return SimpleNamespace(
        user=SimpleNamespace(id="user_1"),
        session=AsyncMock(),
        check_access=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_list_collections_serializes_item_order_index(monkeypatch):
    """list_collections must read order_index from TripCollectionItemModel."""
    item = TripCollectionItemModel(
        id="item_1",
        collection_id="col_1",
        poi_id="poi_prado",
        notes="Go early",
        order_index=2,
    )
    collection = TripCollectionModel(
        id="col_1",
        trip_id="trip_1",
        name="Museums",
        description="Top art museums",
        color="#0F4C5C",
    )
    collection.items = [item]

    monkeypatch.setattr(
        collections_tools.CollectionService,
        "list_collections",
        AsyncMock(return_value=[collection]),
    )
    monkeypatch.setattr(
        collections_tools,
        "get_user_context",
        AsyncMock(return_value=_user_context()),
    )
    monkeypatch.setattr(collections_tools, "log_agent_action", AsyncMock())

    result = await collections_tools.list_collections(trip_id="trip_1")

    assert result.ok is True
    assert len(result.data["collections"]) == 1
    assert result.data["collections"][0]["item_count"] == 1
    assert result.data["collections"][0]["items"] == [
        {
            "id": "item_1",
            "poi_id": "poi_prado",
            "notes": "Go early",
            "order_index": 2,
        }
    ]
