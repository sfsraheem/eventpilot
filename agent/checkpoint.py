"""Checkpointer setup. Every checkpointer must use SERDE.

LangGraph stores state with msgpack and only rebuilds classes it has been told about.
Unlisted classes log "Deserializing unregistered type" today and will be blocked in a
future version, which would break resume. Add any new Pydantic model kept in state here.
"""

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

STATE_TYPES = [("agent.state", "Step"), ("agent.state", "Failure")]

SERDE = JsonPlusSerializer(allowed_msgpack_modules=STATE_TYPES)


def memory_checkpointer() -> InMemorySaver:
    """In-process checkpointer (Milestone 4a). Milestone 4b adds a Postgres one."""
    return InMemorySaver(serde=SERDE)
