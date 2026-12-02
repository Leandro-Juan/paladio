"""Widen GTFS identifier columns in derived transit tables to Text.

Revision ID: c2d3e4f5a6b7
Revises: c4d5e6f7a8b9
"""

import sqlalchemy as sa
from alembic import op

revision = "c2d3e4f5a6b7"
down_revision = "c4d5e6f7a8b9"
branch_labels = None
depends_on = None

_ALTER_COLUMNS: list[tuple[str, str, sa.types.TypeEngine, bool]] = [
    ("transit_agencies", "agency_id", sa.String(length=128), False),
    ("transit_lines", "line_id", sa.String(length=128), False),
    ("transit_lines", "agency_id", sa.String(length=128), True),
    ("transit_stations", "station_id", sa.String(length=128), False),
    ("transit_patterns", "pattern_id", sa.String(length=64), False),
    ("transit_patterns", "line_id", sa.String(length=128), False),
    ("transit_pattern_stops", "pattern_id", sa.String(length=64), False),
    ("transit_pattern_stops", "station_id", sa.String(length=128), False),
    ("transit_pattern_trips", "pattern_id", sa.String(length=64), False),
    ("transit_pattern_trips", "service_id", sa.String(length=128), False),
    ("transit_pattern_trips", "trip_id", sa.String(length=128), True),
    ("transit_station_lines", "station_id", sa.String(length=128), False),
    ("transit_station_lines", "line_id", sa.String(length=128), False),
    ("transit_service_summary", "station_id", sa.String(length=128), False),
    ("transit_service_summary", "line_id", sa.String(length=128), False),
    ("transit_service_days", "service_id", sa.String(length=128), False),
    ("transit_shapes", "shape_id", sa.String(length=128), False),
    ("transit_shapes", "line_id", sa.String(length=128), True),
    ("transit_transfers", "from_station_id", sa.String(length=128), False),
    ("transit_transfers", "to_station_id", sa.String(length=128), False),
    ("transit_fares", "fare_id", sa.String(length=128), False),
    ("transit_fares", "agency_id", sa.String(length=128), True),
    ("transit_fare_rules", "fare_id", sa.String(length=128), False),
    ("transit_fare_rules", "route_id", sa.String(length=128), True),
    ("transit_fare_rules", "origin_id", sa.String(length=128), True),
    ("transit_fare_rules", "destination_id", sa.String(length=128), True),
    ("transit_fare_rules", "contains_id", sa.String(length=128), True),
]


def upgrade() -> None:
    for table, column, old_type, nullable in _ALTER_COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=old_type,
            type_=sa.Text(),
            existing_nullable=nullable,
        )


def downgrade() -> None:
    for table, column, old_type, nullable in reversed(_ALTER_COLUMNS):
        op.alter_column(
            table,
            column,
            existing_type=sa.Text(),
            type_=old_type,
            existing_nullable=nullable,
        )
