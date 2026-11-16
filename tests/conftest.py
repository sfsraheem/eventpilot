"""Tests run against a real Postgres database (eventpilot_test), migrated with Alembic.

Real Postgres, not SQLite, because the rules rely on timestamptz, row locks and
pgvector, none of which SQLite has.
"""

from collections.abc import Iterator

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db import get_db
from app.main import app

TEST_URL = get_settings().test_database_url
TABLES = "agent_actions, agent_runs, chunks, documents, sessions, booths, speakers, events"


@pytest.fixture(scope="session")
def engine():
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", TEST_URL)
    command.downgrade(cfg, "base")  # clean slate, also exercises the downgrade path
    command.upgrade(cfg, "head")
    eng = create_engine(TEST_URL)
    yield eng
    eng.dispose()


@pytest.fixture()
def api_app(engine) -> Iterator[FastAPI]:
    """The Event API wired to the test DB. Tables are emptied after each test."""
    TestSession = sessionmaker(bind=engine, expire_on_commit=False)

    def _get_test_db() -> Iterator[Session]:
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _get_test_db
    yield app
    app.dependency_overrides.clear()
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))


@pytest.fixture()
def client(api_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(api_app) as c:
        yield c


@pytest.fixture()
def anyio_backend() -> str:
    return "asyncio"


# ---------- small factories ----------
def make_event(client: TestClient, **overrides) -> dict:
    body = {
        "name": "DevSummit",
        "description": "Tech conference",
        "start_date": "2027-03-10",
        "end_date": "2027-03-11",
        "timezone": "Asia/Dubai",
    } | overrides
    r = client.post("/events", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def make_speaker(client: TestClient, event_id: str, name: str = "Ali Khan") -> dict:
    r = client.post(f"/events/{event_id}/speakers", json={"full_name": name, "company": "Acme"})
    assert r.status_code == 201, r.text
    return r.json()


def session_body(**overrides) -> dict:
    return {
        "title": "Keynote",
        "starts_at": "2027-03-10T10:00:00",
        "ends_at": "2027-03-10T11:00:00",
        "room": "Room A",
    } | overrides


@pytest.fixture()
def session_factory(engine) -> Iterator[sessionmaker]:
    """Sessions on the test DB for code that writes directly (e.g. RunLogger)."""
    yield sessionmaker(bind=engine, expire_on_commit=False)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
