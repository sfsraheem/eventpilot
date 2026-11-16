from fastapi.testclient import TestClient

from tests.conftest import make_event, make_speaker, session_body


# ---------- speakers ----------
def test_create_list_delete_speaker(client: TestClient) -> None:
    event = make_event(client)
    speaker = make_speaker(client, event["id"])
    listed = client.get(f"/events/{event['id']}/speakers").json()
    assert [s["full_name"] for s in listed] == ["Ali Khan"]
    assert client.delete(f"/speakers/{speaker['id']}").status_code == 204
    assert client.get(f"/events/{event['id']}/speakers").json() == []


def test_speaker_assigned_to_a_session_cannot_be_deleted(client: TestClient) -> None:
    # RESTRICT, not SET NULL: deleting must not silently unassign someone's session.
    event = make_event(client)
    speaker = make_speaker(client, event["id"])
    session = client.post(f"/events/{event['id']}/sessions", json=session_body(speaker_id=speaker["id"])).json()
    r = client.delete(f"/speakers/{speaker['id']}")
    assert r.status_code == 409 and r.json()["error"] == "speaker_in_use"
    assert client.get(f"/events/{event['id']}/sessions").json()[0]["speaker_id"] == speaker["id"]
    # Once the session is gone, the speaker can be deleted.
    client.delete(f"/sessions/{session['id']}")
    assert client.delete(f"/speakers/{speaker['id']}").status_code == 204


def test_speaker_on_missing_event(client: TestClient) -> None:
    r = client.post(
        "/events/00000000-0000-0000-0000-000000000000/speakers", json={"full_name": "X"}
    )
    assert r.status_code == 404


# ---------- booths ----------
def _booth(client: TestClient, event_id: str, number: str = "A1", sponsor: str = "Acme"):
    return client.post(
        f"/events/{event_id}/booths",
        json={"sponsor_name": sponsor, "tier": "gold", "booth_number": number},
    )


def test_create_list_delete_booth(client: TestClient) -> None:
    event = make_event(client)
    booth = _booth(client, event["id"]).json()
    assert [b["booth_number"] for b in client.get(f"/events/{event['id']}/booths").json()] == ["A1"]
    assert client.delete(f"/booths/{booth['id']}").status_code == 204
    assert client.get(f"/events/{event['id']}/booths").json() == []


def test_duplicate_booth_number_rejected(client: TestClient) -> None:
    event = make_event(client)
    _booth(client, event["id"])
    r = _booth(client, event["id"], sponsor="Globex")
    assert r.status_code == 422
    assert r.json()["error"] == "duplicate_booth_number"
    assert "Acme" in r.json()["detail"]


def test_same_booth_number_allowed_in_other_event(client: TestClient) -> None:
    e1, e2 = make_event(client), make_event(client, name="Other")
    _booth(client, e1["id"])
    assert _booth(client, e2["id"]).status_code == 201


def test_invalid_tier(client: TestClient) -> None:
    event = make_event(client)
    r = client.post(
        f"/events/{event['id']}/booths",
        json={"sponsor_name": "Acme", "tier": "platinum", "booth_number": "A1"},
    )
    assert r.status_code == 422
    assert r.json()["error"] == "validation_error"
    assert r.json()["fields"][0]["field"] == "tier"
