"""Business rules. The API enforces these — never the agent.

Each check raises RuleViolation(code, detail). Codes are part of the API contract.
"""

import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import RuleViolation
from app.models import Booth, Event, EventSession, Speaker


def to_event_tz(dt: datetime, tz_name: str) -> datetime:
    """Return `dt` as an aware datetime in the event's timezone.

    Naive input is assumed to already be event-local wall-clock time.
    """
    tz = ZoneInfo(tz_name)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def check_date_range(start_date: date, end_date: date) -> None:
    if end_date < start_date:
        raise RuleViolation(
            "invalid_date_range",
            f"end_date {end_date} is before start_date {start_date}",
        )


def check_time_range(starts_at: datetime, ends_at: datetime) -> None:
    if ends_at <= starts_at:
        raise RuleViolation(
            "invalid_time_range",
            f"ends_at {ends_at.isoformat()} must be after starts_at {starts_at.isoformat()}",
        )


def check_within_event(
    starts_at: datetime, ends_at: datetime, start_date: date, end_date: date, tz_name: str
) -> None:
    """Both ends of the session must fall on an event day, in the event's timezone."""
    local_start = to_event_tz(starts_at, tz_name)
    local_end = to_event_tz(ends_at, tz_name)
    if local_start.date() < start_date or local_end.date() > end_date:
        raise RuleViolation(
            "session_outside_event_dates",
            f"Session {local_start:%Y-%m-%d %H:%M}–{local_end:%Y-%m-%d %H:%M} ({tz_name}) "
            f"is outside event dates {start_date} to {end_date}",
        )


def check_room_free(
    db: Session,
    event: Event,
    room: str,
    starts_at: datetime,
    ends_at: datetime,
) -> None:
    """No two sessions in the same room may overlap. Rooms compare case-insensitively.

    Intervals are half-open [start, end): a session ending at 11:00 does not clash
    with one starting at 11:00.
    """
    clash = db.scalars(
        select(EventSession)
        .where(
            EventSession.event_id == event.id,
            func.lower(EventSession.room) == room.lower(),
            EventSession.starts_at < ends_at,
            EventSession.ends_at > starts_at,
        )
        .order_by(EventSession.starts_at)
        .limit(1)
    ).first()
    if clash is not None:
        s = to_event_tz(clash.starts_at, event.timezone)
        e = to_event_tz(clash.ends_at, event.timezone)
        raise RuleViolation(
            "session_overlap",
            f"{clash.room} already booked {s:%Y-%m-%d %H:%M}–{e:%H:%M} ({event.timezone}) "
            f"by session '{clash.title}' (id {clash.id})",
        )


def check_speaker_in_event(db: Session, event_id: uuid.UUID, speaker_id: uuid.UUID) -> None:
    speaker = db.get(Speaker, speaker_id)
    if speaker is None:
        raise RuleViolation("speaker_not_found", f"Speaker {speaker_id} does not exist")
    if speaker.event_id != event_id:
        raise RuleViolation(
            "speaker_not_in_event",
            f"Speaker {speaker_id} ('{speaker.full_name}') belongs to a different event",
        )


def check_speaker_free(
    db: Session,
    event: Event,
    speaker_id: uuid.UUID,
    starts_at: datetime,
    ends_at: datetime,
) -> None:
    """A speaker can't be in two sessions at once, whatever the rooms.

    Same half-open [start, end) intervals as check_room_free, so back-to-back is fine.
    Speakers belong to one event, so matching on speaker_id is enough.
    """
    clash = db.scalars(
        select(EventSession)
        .where(
            EventSession.speaker_id == speaker_id,
            EventSession.starts_at < ends_at,
            EventSession.ends_at > starts_at,
        )
        .order_by(EventSession.starts_at)
        .limit(1)
    ).first()
    if clash is not None:
        speaker = db.get_one(Speaker, speaker_id)
        s = to_event_tz(clash.starts_at, event.timezone)
        e = to_event_tz(clash.ends_at, event.timezone)
        raise RuleViolation(
            "speaker_double_booked",
            f"Speaker '{speaker.full_name}' is already booked {s:%Y-%m-%d %H:%M}–{e:%H:%M} "
            f"({event.timezone}) in session '{clash.title}' (id {clash.id})",
        )


def check_booth_number_free(db: Session, event_id: uuid.UUID, booth_number: str) -> None:
    existing = db.scalars(
        select(Booth).where(Booth.event_id == event_id, Booth.booth_number == booth_number)
    ).first()
    if existing is not None:
        raise RuleViolation(
            "duplicate_booth_number",
            f"Booth number {booth_number} is already taken by '{existing.sponsor_name}' "
            f"(id {existing.id})",
        )


def check_sessions_fit_dates(
    db: Session, event: Event, start_date: date, end_date: date, tz_name: str
) -> None:
    """When an event's dates/timezone change, existing sessions must still fit."""
    sessions = db.scalars(select(EventSession).where(EventSession.event_id == event.id)).all()
    outside = []
    for s in sessions:
        try:
            check_within_event(s.starts_at, s.ends_at, start_date, end_date, tz_name)
        except RuleViolation:
            outside.append(f"'{s.title}' (id {s.id})")
    if outside:
        raise RuleViolation(
            "sessions_outside_dates",
            f"Changing dates to {start_date}–{end_date} ({tz_name}) would leave "
            f"{len(outside)} session(s) outside the event: {', '.join(outside)}",
        )
