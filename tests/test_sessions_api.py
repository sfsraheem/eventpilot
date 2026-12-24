from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from tests.conftest import make_event, make_speaker, session_body


def _post(client: TestClient, event_id: str, **overrides):
    return client.post(f"/events/{event_id}/sessions", json=session_body(**overrides))


def test_create_and_list_sessions(client: TestClient) -> None:
    event = make_event(client)
    r = _post(client, event["id"])
    assert r.status_code == 201
    # Naive 10:00 was interpreted as Dubai wall-clock time, i.e. 06:00 UTC.
    starts = datetime.fromisoformat(r.json()["starts_at"])
    assert starts == datetime(2027, 3, 10, 6, 0, tzinfo=timezone.utc)
    assert len(client.get(f"/events/{event['id']}/sessions").json()) == 1
    assert client.get(f"/events/{event['id']}").json()["session_count"] == 1


def test_overlap_in_same_room_is_rejected_with_clear_message(client: TestClient) -> None:
    event = make_event(client)
    assert _post(client, event["id"]).status_code == 201
    r = _post(client, event["id"], title="Panel", starts_at="2027-03-10T10:30:00",
              ends_at="2027-03-10T11:30:00")
    assert r.status_code == 422
    body = r.json()
    assert body["error"] == "session_overlap"
    assert "Room A already booked" in body["detail"]
    assert "10:00–11:00" in body["detail"]
    assert "Keynote" in body["detail"]


def test_room_names_compare_case_insensitively(client: TestClient) -> None:
    event = make_event(client)
    _post(client, event["id"])
    r = _post(client, event["id"], room="  room a ")
    assert r.json()["error"] == "session_overlap"


def test_back_to_back_sessions_do_not_overlap(client: TestClient) -> None:
    event = make_event(client)
    _post(client, event["id"])
    r = _post(client, event["id"], starts_at="2027-03-10T11:00:00", ends_at="2027-03-10T12:00:00")
    assert r.status_code == 201


def test_same_time_different_room_is_fine(client: TestClient) -> None:
    event = make_event(client)
    _post(client, event["id"])
    assert _post(client, event["id"], room="Room B").status_code == 201


def test_overlap_is_scoped_to_one_event(client: TestClient) -> None:
    e1, e2 = make_event(client), make_event(client, name="Other")
    _post(client, e1["id"])
    assert _post(client, e2["id"]).status_code == 201


def test_session_outside_event_dates(client: TestClient) -> None:
    event = make_event(client)
    r = _post(client, event["id"], starts_at="2027-03-12T10:00:00", ends_at="2027-03-12T11:00:00")
    assert r.status_code == 422
    assert r.json()["error"] == "session_outside_event_dates"
    assert "2027-03-10 to 2027-03-11" in r.json()["detail"]


def test_session_outside_dates_once_converted_to_event_timezone(client: TestClient) -> None:
    event = make_event(client)  # Dubai, UTC+4
    # 22:00 UTC on the 11th = 02:00 on the 12th in Dubai.
    r = _post(client, event["id"], starts_at="2027-03-11T22:00:00Z", ends_at="2027-03-11T23:00:00Z")
    assert r.json()["error"] == "session_outside_event_dates"


def test_end_before_start(client: TestClient) -> None:
    event = make_event(client)
    r = _post(client, event["id"], starts_at="2027-03-10T12:00:00", ends_at="2027-03-10T11:00:00")
    assert r.json()["error"] == "invalid_time_range"


def test_speaker_must_belong_to_same_event(client: TestClient) -> None:
    e1, e2 = make_event(client), make_event(client, name="Other")
    foreign = make_speaker(client, e2["id"])
    r = _post(client, e1["id"], speaker_id=foreign["id"])
    assert r.status_code == 422
    assert r.json()["error"] == "speaker_not_in_event"


def test_unknown_speaker(client: TestClient) -> None:
    event = make_event(client)
    r = _post(client, event["id"], speaker_id="00000000-0000-0000-0000-000000000000")
    assert r.json()["error"] == "speaker_not_found"


def test_session_with_valid_speaker(client: TestClient) -> None:
    event = make_event(client)
    speaker = make_speaker(client, event["id"])
    r = _post(client, event["id"], speaker_id=speaker["id"])
    assert r.status_code == 201
    assert r.json()["speaker_id"] == speaker["id"]


def test_speaker_cannot_be_in_two_sessions_at_once(client: TestClient) -> None:
    event = make_event(client)
    speaker = make_speaker(client, event["id"])
    assert _post(client, event["id"], speaker_id=speaker["id"]).status_code == 201  # 10:00-11:00, Room A
    # A different room, so only the speaker clashes.
    r = _post(client, event["id"], title="Panel", room="Room B", speaker_id=speaker["id"],
              starts_at="2027-03-10T10:30:00", ends_at="2027-03-10T11:30:00")
    assert r.status_code == 422
    assert r.json()["error"] == "speaker_double_booked"
    assert "Ali Khan" in r.json()["detail"] and "10:00–11:00" in r.json()["detail"]
    assert len(client.get(f"/events/{event['id']}/sessions").json()) == 1  # nothing was saved


def test_speaker_can_do_back_to_back_sessions(client: TestClient) -> None:
    event = make_event(client)
    speaker = make_speaker(client, event["id"])
    assert _post(client, event["id"], speaker_id=speaker["id"]).status_code == 201  # ends 11:00
    r = _post(client, event["id"], title="Panel", room="Room B", speaker_id=speaker["id"],
              starts_at="2027-03-10T11:00:00", ends_at="2027-03-10T12:00:00")
    assert r.status_code == 201


def test_delete_session_frees_the_room(client: TestClient) -> None:
    event = make_event(client)
    session_id = _post(client, event["id"]).json()["id"]
    assert client.delete(f"/sessions/{session_id}").status_code == 204
    assert _post(client, event["id"]).status_code == 201
    assert client.delete(f"/sessions/{session_id}").status_code == 404


def test_concurrent_bookings_of_same_slot_only_one_wins(client: TestClient) -> None:
    """The event-row lock serializes inserts, so the check-then-insert race can't double-book."""
    event = make_event(client)

    def book(i: int) -> int:
        return _post(client, event["id"], title=f"Talk {i}").status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(book, range(8)))
    assert sorted(codes) == [201] + [422] * 7
