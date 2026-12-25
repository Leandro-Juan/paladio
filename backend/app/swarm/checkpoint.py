import logging
import os
import sys
from contextlib import asynccontextmanager
from typing import Any

import psycopg
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.memory import InMemoryStore
from langgraph.store.postgres import AsyncPostgresStore
from psycopg_pool import AsyncConnectionPool, PoolTimeout

logger = logging.getLogger(__name__)


def normalize_postgres_checkpoint_url(database_url: str) -> str:
    """Convert SQLAlchemy asyncpg/psycopg URLs into a plain libpq/psycopg DSN."""
    if database_url.startswith("postgresql+asyncpg://"):
        return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    if database_url.startswith("postgresql+psycopg://"):
        return database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    return database_url


async def delete_thread_checkpoints(checkpointer: Any, thread_id: str) -> None:
    """Best-effort cleanup of persisted or in-memory checkpoints for a finished thread."""
    if checkpointer is None or not thread_id:
        return
    try:
        if hasattr(checkpointer, "adelete_thread"):
            await checkpointer.adelete_thread(thread_id)
        elif hasattr(checkpointer, "delete_thread"):
            checkpointer.delete_thread(thread_id)
    except Exception as exc:
        logger.debug("Could not delete checkpoints for thread %s: %s", thread_id, exc)


@asynccontextmanager
async def swarm_persistence_lifespan(database_url: str | None = None):
    """Yield (checkpointer, store, is_durable) backed by Postgres when enabled."""
    if os.getenv("SWARM_CHECKPOINTER", "").strip().lower() == "memory":
        yield MemorySaver(), InMemoryStore(), False
        return

    import app.db.session as db_session_module

    raw_url = database_url or db_session_module.DATABASE_URL
    dsn = normalize_postgres_checkpoint_url(raw_url)
    pool = AsyncConnectionPool(
        conninfo=dsn,
        max_size=10,
        kwargs={"autocommit": True, "prepare_threshold": 0, "connect_timeout": 5},
        open=False,
    )
    opened = False
    try:
        await pool.open(wait=True, timeout=5.0)
        opened = True
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        store = AsyncPostgresStore(pool)
        await store.setup()
    except (psycopg.Error, OSError, TimeoutError, PoolTimeout) as exc:
        if opened:
            try:
                await pool.close()
            except Exception:
                pass
        if os.getenv("TESTING") == "1" or "pytest" in sys.modules:
            logger.warning(
                "Falling back to in-memory swarm checkpointer/store in test mode: %s",
                exc,
            )
            yield MemorySaver(), InMemoryStore(), False
            return
        raise

    try:
        yield saver, store, True
    finally:
        await pool.close()
