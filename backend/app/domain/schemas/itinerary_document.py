from __future__ import annotations

import uuid
from math import isfinite
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


def read_trip_budget(
    constraints: dict[str, Any] | None,
) -> tuple[float | None, str]:
    """Read the canonical nested travel budget and its currency."""
    constraints = constraints or {}
    raw_amount = constraints.get("budget")
    try:
        amount = float(raw_amount) if raw_amount is not None else None
    except (TypeError, ValueError):
        amount = None
    if amount is not None and not isfinite(amount):
        amount = None
    raw_currency = constraints.get("currency")
    currency = (
        raw_currency.strip().upper()
        if isinstance(raw_currency, str) and raw_currency.strip()
        else "EUR"
    )
    return amount, currency


class TransitStep(BaseModel):
    model_config = ConfigDict(extra="allow")

    instruction: str | None = None
    distance_km: float | None = None
    duration_minutes: float | None = None
    street_name: str | None = None


class TransitLeg(BaseModel):
    model_config = ConfigDict(extra="allow")

    mode: str = "walk"
    duration_minutes: float = 0.0
    distance_km: float = 0.0
    cost_usd: float = 0.0
    steps: list[TransitStep | dict[str, Any]] = Field(default_factory=list)
    geometry: str | list[Any] | None = None
    from_poi_name: str | None = None
    to_poi_name: str | None = None
    route_short_name: str | None = None
    headsign: str | None = None
    cost_is_estimated: bool | None = False


class Stop(BaseModel):
    model_config = ConfigDict(extra="allow")

    stop_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    poi: dict[str, Any] = Field(default_factory=dict)
    scheduled_start: int | str | None = None
    scheduled_end: int | str | None = None
    duration: int | None = 60
    transit_from_previous: TransitLeg | dict[str, Any] | None = None
    is_locked: bool | None = False
    is_fixed: bool | None = False
    notes: str | None = None
    custom_stop: bool | None = False

    @model_validator(mode="before")
    @classmethod
    def ensure_stop_id(cls, values: Any) -> Any:
        if isinstance(values, dict) and not values.get("stop_id"):
            values["stop_id"] = str(uuid.uuid4())
        return values


class DayItinerary(BaseModel):
    model_config = ConfigDict(extra="allow")

    path: list[Stop] = Field(default_factory=list)
    total_time: float | int | None = 0
    total_cost: float | int | None = 0.0
    total_distance_km: float | int | None = 0.0


class DayPlan(BaseModel):
    model_config = ConfigDict(extra="allow")

    day: int = 1
    date: str | None = None
    itinerary: DayItinerary = Field(default_factory=DayItinerary)
    flight_info: dict[str, Any] | None = None
    lodging: dict[str, Any] | None = None
    hotel_depot: dict[str, Any] | None = None
    theme: str | None = None
    anchor: str | None = None
    locked_stops: list[str] | None = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_day(cls, values: Any) -> Any:
        if isinstance(values, dict):
            if "day" not in values and "day_number" in values:
                values["day"] = values["day_number"]
            if "day" not in values:
                values["day"] = 1
        return values


class ItineraryDocument(BaseModel):
    model_config = ConfigDict(extra="allow")

    days: list[DayPlan] = Field(default_factory=list)
    travel_constraints: dict[str, Any] | None = None
    photos: list[dict[str, Any] | str] | None = None
    participants: list[dict[str, Any] | str] | None = None
    metadata: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_document(cls, values: Any) -> Any:
        if isinstance(values, dict):
            days_val = values.get("days")
            if isinstance(days_val, int):
                values["days"] = [{"day": i + 1} for i in range(days_val)]
            elif not isinstance(days_val, list):
                values["days"] = []
        return values

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> tuple[ItineraryDocument, bool]:
        """
        Parses itinerary dictionary into ItineraryDocument.
        Returns a tuple of (ItineraryDocument, was_modified).
        was_modified is True if any stop was missing a stop_id and had one generated.
        """
        was_modified = False
        if not isinstance(data, dict):
            return cls(), False

        days = data.get("days", [])
        if isinstance(days, list):
            for d in days:
                if isinstance(d, dict):
                    itin = d.get("itinerary")
                    if isinstance(itin, dict):
                        path = itin.get("path")
                        if isinstance(path, list):
                            for s in path:
                                if isinstance(s, dict) and not s.get("stop_id"):
                                    was_modified = True
                                    s["stop_id"] = str(uuid.uuid4())

        doc = cls.model_validate(data)
        return doc, was_modified

    def to_dict(self) -> dict[str, Any]:
        """Serializes back to a clean dictionary matching JSONB requirements."""
        return self.model_dump(mode="json", exclude_none=False)

    def find_stop(self, stop_id: str) -> tuple[int | None, int | None, Stop | None]:
        """
        Finds a stop by its stop_id.
        Returns (day_index, stop_index, Stop) or (None, None, None).
        """
        for d_idx, day_plan in enumerate(self.days):
            for s_idx, stop in enumerate(day_plan.itinerary.path):
                if stop.stop_id == stop_id:
                    return d_idx, s_idx, stop
        return None, None, None
