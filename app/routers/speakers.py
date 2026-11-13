import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import NotFound
from app.models import Speaker
from app.routers.events import get_event_or_404
from app.schemas import SpeakerCreate, SpeakerRead

router = APIRouter(tags=["speakers"])


@router.post(
    "/events/{event_id}/speakers", response_model=SpeakerRead, status_code=status.HTTP_201_CREATED
)
def add_speaker(event_id: uuid.UUID, body: SpeakerCreate, db: Session = Depends(get_db)) -> Speaker:
    get_event_or_404(db, event_id)
    speaker = Speaker(event_id=event_id, **body.model_dump())
    db.add(speaker)
    db.commit()
    return speaker


@router.get("/events/{event_id}/speakers", response_model=list[SpeakerRead])
def list_speakers(event_id: uuid.UUID, db: Session = Depends(get_db)) -> list[Speaker]:
    get_event_or_404(db, event_id)
    stmt = select(Speaker).where(Speaker.event_id == event_id).order_by(Speaker.full_name)
    return list(db.scalars(stmt).all())


@router.delete("/speakers/{speaker_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_speaker(speaker_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    speaker = db.get(Speaker, speaker_id)
    if speaker is None:
        raise NotFound("Speaker", speaker_id)
    db.delete(speaker)  # sessions.speaker_id is ON DELETE SET NULL
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
