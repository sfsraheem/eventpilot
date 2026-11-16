"""restrict deletes and pending actions

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-16 16:07:17.600567

Hand-written (autogenerate left the new constraints unnamed and can't see enum changes):
- children of an event (speakers, sessions, booths) and sessions.speaker_id switch to
  ON DELETE RESTRICT, so deleting something still in use fails (409 in the API)
  instead of cascading;
- action_status gains 'pending' for write-ahead logging.
Constraint names keep Postgres's defaults, so the schema looks the same as before.
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (constraint, table, column, referred table, ondelete before -> after)
FKS = [
    ("speakers_event_id_fkey", "speakers", "event_id", "events", "CASCADE"),
    ("sessions_event_id_fkey", "sessions", "event_id", "events", "CASCADE"),
    ("booths_event_id_fkey", "booths", "event_id", "events", "CASCADE"),
    ("sessions_speaker_id_fkey", "sessions", "speaker_id", "speakers", "SET NULL"),
]


def _set_ondelete(rule_for: dict[str, str]) -> None:
    for name, table, column, referred, old_rule in FKS:
        op.drop_constraint(name, table, type_="foreignkey")
        op.create_foreign_key(name, table, referred, [column], ["id"], ondelete=rule_for.get(name, old_rule))


def upgrade() -> None:
    _set_ondelete({name: "RESTRICT" for name, *_ in FKS})
    # Postgres can add an enum value in a transaction (it just can't be used in the same one).
    op.execute("ALTER TYPE action_status ADD VALUE IF NOT EXISTS 'pending' BEFORE 'ok'")


def downgrade() -> None:
    _set_ondelete({})  # back to each FK's old rule
    # Postgres can't drop an enum value: rebuild the type without 'pending'.
    op.execute("UPDATE agent_actions SET status = 'error' WHERE status = 'pending'")
    op.execute("ALTER TYPE action_status RENAME TO action_status_old")
    op.execute("CREATE TYPE action_status AS ENUM ('ok', 'error', 'skipped')")
    op.execute("ALTER TABLE agent_actions ALTER COLUMN status TYPE action_status "
               "USING status::text::action_status")
    op.execute("DROP TYPE action_status_old")
