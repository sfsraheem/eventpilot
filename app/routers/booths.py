import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import rules
from app.db import get_db
from app.errors import NotFound, RuleViolation
from app.models import Booth
from app.routers.events import get_event_or_404
from app.schemas import BoothCreate, BoothRead

router = APIRouter(tags=["booths"])


@router.post(
    "/events/{event_id}/booths", response_model=BoothRead, status_code=status.HTTP_201_CREATED
)
def create_booth(event_id: uuid.UUID, body: BoothCreate, db: Session = Depends(get_db)) -> Booth:
    get_event_or_404(db, event_id)
    # Friendly check first (names the sponsor holding the number)...
    rules.check_booth_number_free(db, event_id, body.booth_number)
    booth = Booth(event_id=event_id, **body.model_dump())
    db.add(booth)
    try:
        db.commit()
    except IntegrityError:
        # ...and the DB unique constraint as the real guarantee if two requests race.
        db.rollback()
        raise RuleViolation(
            "duplicate_booth_number", f"Booth number {body.booth_number} is already taken"
        )
    return booth


@router.get("/events/{event_id}/booths", response_model=list[BoothRead])
def list_booths(event_id: uuid.UUID, db: Session = Depends(get_db)) -> list[Booth]:
    get_event_or_404(db, event_id)
    stmt = select(Booth).where(Booth.event_id == event_id).order_by(Booth.booth_number)
    return list(db.scalars(stmt).all())


@router.delete("/booths/{booth_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_booth(booth_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    booth = db.get(Booth, booth_id)
    if booth is None:
        raise NotFound("Booth", booth_id)
    db.delete(booth)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
