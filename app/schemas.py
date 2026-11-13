import uuid
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

EventStatus = Literal["draft", "ready"]
BoothTier = Literal["gold", "silver", "bronze"]


def _check_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown timezone '{value}' (use an IANA name like 'Asia/Dubai')")
    return value


class _Input(BaseModel):
    # Strip whitespace so "Room A " and "Room A" are the same room.
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class _Output(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- Events ----------
class EventCreate(_Input):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    start_date: date
    end_date: date
    timezone: str = "UTC"

    _tz = field_validator("timezone")(_check_timezone)


class EventUpdate(_Input):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    timezone: str | None = None
    status: EventStatus | None = None

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str | None) -> str | None:
        return None if v is None else _check_timezone(v)


class EventRead(_Output):
    id: uuid.UUID
    name: str
    description: str | None
    start_date: date
    end_date: date
    timezone: str
    status: EventStatus
    created_at: datetime


class EventDetail(EventRead):
    speaker_count: int
    session_count: int
    booth_count: int


# ---------- Speakers ----------
class SpeakerCreate(_Input):
    full_name: str = Field(min_length=1, max_length=200)
    title: str | None = None
    company: str | None = None
    bio: str | None = None
    email: str | None = None


class SpeakerRead(_Output):
    id: uuid.UUID
    event_id: uuid.UUID
    full_name: str
    title: str | None
    company: str | None
    bio: str | None
    email: str | None


# ---------- Sessions ----------
class SessionCreate(_Input):
    title: str = Field(min_length=1, max_length=300)
    description: str | None = None
    # Naive datetimes are interpreted in the event's timezone (see rules.to_event_tz).
    starts_at: datetime
    ends_at: datetime
    room: str = Field(min_length=1, max_length=100)
    speaker_id: uuid.UUID | None = None


class SessionRead(_Output):
    id: uuid.UUID
    event_id: uuid.UUID
    title: str
    description: str | None
    starts_at: datetime
    ends_at: datetime
    room: str
    speaker_id: uuid.UUID | None


# ---------- Booths ----------
class BoothCreate(_Input):
    sponsor_name: str = Field(min_length=1, max_length=200)
    tier: BoothTier
    booth_number: str = Field(min_length=1, max_length=20)


class BoothRead(_Output):
    id: uuid.UUID
    event_id: uuid.UUID
    sponsor_name: str
    tier: BoothTier
    booth_number: str
