import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import rules
from app.db import get_db
from app.errors import NotFound
from app.models import EventSession
from app.routers.events import get_event_or_404
from app.schemas import SessionCreate, SessionRead

router = APIRouter(tags=["sessions"])


@router.post(
    "/events/{event_id}/sessions", response_model=SessionRead, status_code=status.HTTP_201_CREATED
)
def add_session(
    event_id: uuid.UUID, body: SessionCreate, db: Session = Depends(get_db)
) -> EventSession:
    # Lock the event row: two concurrent inserts for the same event now run one after
    # the other, so both can't pass the overlap check and then both insert.
    event = get_event_or_404(db, event_id, lock=True)

    starts_at = rules.to_event_tz(body.starts_at, event.timezone)
    ends_at = rules.to_event_tz(body.ends_at, event.timezone)

    rules.check_time_range(starts_at, ends_at)
    rules.check_within_event(starts_at, ends_at, event.start_date, event.end_date, event.timezone)
    rules.check_room_free(db, event, body.room, starts_at, ends_at)
    if body.speaker_id is not None:
        rules.check_speaker_in_event(db, event.id, body.speaker_id)
        rules.check_speaker_free(db, event, body.speaker_id, starts_at, ends_at)

    session = EventSession(
        event_id=event.id,
        title=body.title,
        description=body.description,
        starts_at=starts_at,
        ends_at=ends_at,
        room=body.room,
        speaker_id=body.speaker_id,
    )
    db.add(session)
    db.commit()
    return session


@router.get("/events/{event_id}/sessions", response_model=list[SessionRead])
def list_sessions(event_id: uuid.UUID, db: Session = Depends(get_db)) -> list[EventSession]:
    get_event_or_404(db, event_id)
    stmt = (
        select(EventSession)
        .where(EventSession.event_id == event_id)
        .order_by(EventSession.starts_at, EventSession.room)
    )
    return list(db.scalars(stmt).all())


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_session(session_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    session = db.get(EventSession, session_id)
    if session is None:
        raise NotFound("Session", session_id)
    db.delete(session)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
