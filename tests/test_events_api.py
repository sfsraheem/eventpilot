from fastapi.testclient import TestClient

from tests.conftest import make_event, session_body


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok", "db": "ok"}


def test_create_get_list_event(client: TestClient) -> None:
    event = make_event(client)
    assert event["status"] == "draft"

    detail = client.get(f"/events/{event['id']}").json()
    assert detail["name"] == "DevSummit"
    assert (detail["speaker_count"], detail["session_count"], detail["booth_count"]) == (0, 0, 0)

    ids = [e["id"] for e in client.get("/events").json()]
    assert event["id"] in ids


def test_create_event_rejects_reversed_dates(client: TestClient) -> None:
    r = client.post(
        "/events", json={"name": "X", "start_date": "2027-03-11", "end_date": "2027-03-10"}
    )
    assert r.status_code == 422
    assert r.json()["error"] == "invalid_date_range"


def test_create_event_rejects_unknown_timezone(client: TestClient) -> None:
    r = client.post(
        "/events",
        json={"name": "X", "start_date": "2027-03-10", "end_date": "2027-03-10", "timezone": "Mars/Base"},
    )
    assert r.status_code == 422
    body = r.json()
    assert body["error"] == "validation_error"
    assert body["fields"][0]["field"] == "timezone"


def test_unknown_fields_are_rejected(client: TestClient) -> None:
    # extra="forbid": an agent sending a typo'd field gets told instead of silently ignored.
    r = client.post(
        "/events",
        json={"name": "X", "start_date": "2027-03-10", "end_date": "2027-03-10", "venue": "Hall 1"},
    )
    assert r.status_code == 422
    assert r.json()["fields"][0]["field"] == "venue"


def test_get_missing_event_returns_404_in_standard_shape(client: TestClient) -> None:
    r = client.get("/events/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404
    assert r.json()["error"] == "not_found"


def test_patch_event(client: TestClient) -> None:
    event = make_event(client)
    r = client.patch(f"/events/{event['id']}", json={"status": "ready", "name": "DevSummit 27"})
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["name"]) == ("ready", "DevSummit 27")


def test_patch_validates_merged_dates(client: TestClient) -> None:
    event = make_event(client)  # 10th–11th
    r = client.patch(f"/events/{event['id']}", json={"end_date": "2027-03-09"})
    assert r.status_code == 422
    assert r.json()["error"] == "invalid_date_range"


def test_patch_cannot_strand_existing_sessions(client: TestClient) -> None:
    event = make_event(client)
    client.post(
        f"/events/{event['id']}/sessions",
        json=session_body(starts_at="2027-03-11T10:00:00", ends_at="2027-03-11T11:00:00"),
    )
    r = client.patch(f"/events/{event['id']}", json={"end_date": "2027-03-10"})
    assert r.status_code == 422
    assert r.json()["error"] == "sessions_outside_dates"
    assert "Keynote" in r.json()["detail"]


def test_delete_empty_event(client: TestClient) -> None:
    event = make_event(client)
    assert client.delete(f"/events/{event['id']}").status_code == 204
    assert client.get(f"/events/{event['id']}").status_code == 404
    assert client.delete(f"/events/{event['id']}").status_code == 404


def test_event_with_children_cannot_be_deleted(client: TestClient) -> None:
    event = make_event(client)
    client.post(f"/events/{event['id']}/sessions", json=session_body())
    client.post(f"/events/{event['id']}/booths", json={"sponsor_name": "A", "tier": "gold", "booth_number": "1"})
    r = client.delete(f"/events/{event['id']}")
    assert r.status_code == 409
    assert r.json()["error"] == "event_has_children"
    assert "1 sessions" in r.json()["detail"] and "1 booths" in r.json()["detail"]
    assert client.get(f"/events/{event['id']}").status_code == 200
