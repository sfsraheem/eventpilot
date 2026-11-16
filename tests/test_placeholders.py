"""Spec for resolve_placeholders ([YOU WRITE]). All of these should pass."""

import copy

import pytest

from agent.placeholders import PlaceholderError, find_references, resolve_placeholders

RESULTS = {
    0: {"id": "event-1", "name": "DevSummit"},
    1: {"id": "speaker-1", "full_name": "Ali Khan", "count": 3},
}


def test_args_without_placeholders_are_unchanged() -> None:
    args = {"name": "DevSummit", "start_date": "2027-03-10"}
    assert resolve_placeholders(args, RESULTS) == args


def test_simple_reference() -> None:
    assert resolve_placeholders({"event_id": "$step0.id"}, RESULTS) == {"event_id": "event-1"}


def test_several_references_to_different_steps() -> None:
    args = {"event_id": "$step0.id", "speaker_id": "$step1.id", "room": "Room A"}
    assert resolve_placeholders(args, RESULTS) == {
        "event_id": "event-1",
        "speaker_id": "speaker-1",
        "room": "Room A",
    }


def test_replacement_keeps_its_type() -> None:
    assert resolve_placeholders({"n": "$step1.count"}, RESULTS) == {"n": 3}


def test_nested_dicts_and_lists_are_resolved() -> None:
    args = {"meta": {"owner": "$step1.id"}, "ids": ["$step0.id", "literal", {"x": "$step1.full_name"}]}
    assert resolve_placeholders(args, RESULTS) == {
        "meta": {"owner": "speaker-1"},
        "ids": ["event-1", "literal", {"x": "Ali Khan"}],
    }


def test_non_string_values_pass_through() -> None:
    args = {"a": 1, "b": None, "c": True, "d": 2.5}
    assert resolve_placeholders(args, RESULTS) == args


def test_embedded_placeholder_text_is_not_a_reference() -> None:
    args = {"description": "Talk by $step1.full_name", "title": "$step0.id is the event"}
    assert resolve_placeholders(args, RESULTS) == args


def test_unknown_step_raises() -> None:
    with pytest.raises(PlaceholderError, match="step5|\\$step5"):
        resolve_placeholders({"event_id": "$step5.id"}, RESULTS)


def test_missing_field_raises() -> None:
    with pytest.raises(PlaceholderError, match="email"):
        resolve_placeholders({"x": "$step1.email"}, RESULTS)


def test_input_is_not_mutated() -> None:
    args = {"event_id": "$step0.id", "nested": {"s": "$step1.id"}, "items": ["$step0.id"]}
    before = copy.deepcopy(args)
    resolve_placeholders(args, RESULTS)
    assert args == before


# find_references is provided (not [YOU WRITE]); tested here for completeness.
def test_find_references() -> None:
    args = {"event_id": "$step0.id", "x": ["$step2.id", {"y": "$step2.name"}], "t": "about $step9.id"}
    assert find_references(args) == {0, 2}
