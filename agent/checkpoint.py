"""Checkpointer setup. Every checkpointer must use SERDE.

LangGraph stores state with msgpack and only rebuilds classes it has been told about.
Unlisted classes log "Deserializing unregistered type" today and will be blocked in a
future version, which would break resume. Add any new Pydantic model kept in state here.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

STATE_TYPES = [("agent.state", "Step"), ("agent.state", "Failure")]

SERDE = JsonPlusSerializer(allowed_msgpack_modules=STATE_TYPES)


def memory_checkpointer() -> InMemorySaver:
    """In-process checkpointer, for tests. Real runs use postgres_checkpointer."""
    return InMemorySaver(serde=SERDE)


def libpq_url(sqlalchemy_url: str) -> str:
    """'postgresql+psycopg://...' (SQLAlchemy) -> 'postgresql://...' (psycopg/libpq)."""
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


@asynccontextmanager
async def postgres_checkpointer(database_url: str) -> AsyncIterator[AsyncPostgresSaver]:
    """Durable checkpointer: state survives the process. Creates its tables on first use
    (checkpoint_*; Alembic ignores them, see alembic/env.py)."""
    async with AsyncPostgresSaver.from_conn_string(libpq_url(database_url), serde=SERDE) as saver:
        await saver.setup()
        yield saver
