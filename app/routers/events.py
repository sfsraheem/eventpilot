import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import rules
from app.db import get_db
from app.errors import Conflict, NotFound
from app.models import Booth, Event, EventSession, Speaker
from app.schemas import EventCreate, EventDetail, EventRead, EventUpdate

router = APIRouter(tags=["events"])


def get_event_or_404(db: Session, event_id: uuid.UUID, lock: bool = False) -> Event:
    """Fetch an event. `lock=True` takes a row lock (SELECT ... FOR UPDATE) so that
    concurrent writes to the same event's children are serialized until commit."""
    event = db.get(Event, event_id, with_for_update=lock)
    if event is None:
        raise NotFound("Event", event_id)
    return event


def _count(db: Session, model: type, event_id: uuid.UUID) -> int:
    return db.scalar(select(func.count()).select_from(model).where(model.event_id == event_id)) or 0


def _detail(db: Session, event: Event) -> EventDetail:
    return EventDetail(
        **EventRead.model_validate(event).model_dump(),
        speaker_count=_count(db, Speaker, event.id),
        session_count=_count(db, EventSession, event.id),
        booth_count=_count(db, Booth, event.id),
    )


@router.post("/events", response_model=EventRead, status_code=status.HTTP_201_CREATED)
def create_event(body: EventCreate, db: Session = Depends(get_db)) -> Event:
    rules.check_date_range(body.start_date, body.end_date)
    event = Event(**body.model_dump(), status="draft")
    db.add(event)
    db.commit()
    return event


@router.get("/events", response_model=list[EventRead])
def list_events(db: Session = Depends(get_db)) -> list[Event]:
    return list(db.scalars(select(Event).order_by(Event.created_at.desc())).all())


@router.get("/events/{event_id}", response_model=EventDetail)
def get_event(event_id: uuid.UUID, db: Session = Depends(get_db)) -> EventDetail:
    return _detail(db, get_event_or_404(db, event_id))


@router.patch("/events/{event_id}", response_model=EventDetail)
def update_event(
    event_id: uuid.UUID, body: EventUpdate, db: Session = Depends(get_db)
) -> EventDetail:
    event = get_event_or_404(db, event_id, lock=True)
    changes = body.model_dump(exclude_unset=True)

    # Validate the *merged* state, not just the fields that changed.
    start = changes.get("start_date", event.start_date)
    end = changes.get("end_date", event.end_date)
    tz = changes.get("timezone", event.timezone)
    rules.check_date_range(start, end)
    if {"start_date", "end_date", "timezone"} & changes.keys():
        rules.check_sessions_fit_dates(db, event, start, end, tz)

    for field, value in changes.items():
        setattr(event, field, value)
    db.commit()
    return _detail(db, event)


@router.delete("/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(event_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    """Delete an event that has no speakers, sessions or booths left (409 otherwise)."""
    event = get_event_or_404(db, event_id, lock=True)
    counts = {name: _count(db, model, event.id) for name, model in
              (("speakers", Speaker), ("sessions", EventSession), ("booths", Booth))}
    if any(counts.values()):
        left = ", ".join(f"{n} {name}" for name, n in counts.items() if n)
        raise Conflict("event_has_children", f"Event {event.id} still has {left}; delete those first")
    db.delete(event)
    try:
        db.commit()
    except IntegrityError:  # a child was added after our count: the FK (RESTRICT) refuses
        db.rollback()
        raise Conflict("event_has_children", f"Event {event.id} still has children; delete those first")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
