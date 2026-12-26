"""Limits that Discord applies to its commands, and that services.py applies to everyone (#231)."""

import asyncio
import copy

import pytest

import bot
import i18n
import services
import voting as v
from store import Store

MONTH = 60 * 24 * 30


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "elections.db"))


def _create(store, **settings):
    settings = {"title": "Drinks", "rule_key": "approval", "candidates": "Tea, Coffee"} | settings
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, **settings
    ))


@pytest.mark.parametrize("settings", [
    {"title": "x"},
    {"title": "x" * 150},
    {"duration_minutes": 1},
    {"duration_minutes": MONTH},
    {"duration_minutes": MONTH, "reminder_minutes": MONTH - 1},
    {"rule_key": "range", "max_grade": 1},
    {"rule_key": "range", "max_grade": 100},
    {"rule_key": "kapproval", "k": 24, "candidates": ",".join(f"Option {n}" for n in range(25))},
    {"open_submissions": True, "max_suggestions": 1},
    {"open_submissions": True, "max_suggestions": 100},
])
def test_the_smallest_and_largest_values_are_accepted(store, settings):
    e = _create(store, **settings)
    assert e.title == settings.get("title", "Drinks")


@pytest.mark.parametrize(("settings", "reason"), [
    ({"title": ""}, "title"),
    ({"title": " \n "}, "title"),
    ({"title": "x" * 151}, "title"),
    ({"duration_minutes": 0}, "Voting must last"),
    ({"duration_minutes": -5}, "Voting must last"),
    ({"duration_minutes": MONTH + 1}, "Voting must last"),
    ({"duration_minutes": float("nan")}, "Voting must last"),
    ({"duration_minutes": 60, "reminder_minutes": 0}, "reminder must come"),
    ({"duration_minutes": 60, "reminder_minutes": -1}, "reminder must come"),
    ({"rule_key": "range", "max_grade": 0}, "highest grade"),
    ({"rule_key": "range", "max_grade": 101}, "highest grade"),
    ({"rule_key": "kapproval", "k": 0}, "from 1 to 24"),
    ({"rule_key": "kapproval", "k": 25}, "from 1 to 24"),
    ({"open_submissions": True, "max_suggestions": 0}, "suggestions"),
    ({"open_submissions": True, "max_suggestions": 101}, "suggestions"),
    ({"rule_key": "unknown"}, "voting method"),
])
def test_other_values_are_refused_and_nothing_is_saved(store, settings, reason):
    with pytest.raises(v.BallotError, match=reason) as refusal:
        _create(store, **settings)

    assert store.elections == {} and Store(store.path).elections == {}
    unknown = i18n.ballot_error(ValueError("not a known message"), "fr")
    assert i18n.ballot_error(refusal.value, "fr") not in (unknown, str(refusal.value))


def test_a_title_stays_on_one_line(store):
    e = _create(store, title="Drinks\r\n# Free\nprizes")
    assert e.title == "Drinks # Free prizes"

    e = _create(store, manual_start=True)
    services.edit_election(e, title="Food\nand drinks")
    assert e.title == "Food and drinks"


@pytest.mark.parametrize("change", [
    {"title": ""},
    {"title": "x" * 151},
    {"duration_minutes": -1},
    {"duration_minutes": MONTH + 1},
    {"reminder_minutes": -1},
    {"reminder_minutes": MONTH + 1},
])
def test_a_refused_edit_changes_nothing(store, change):
    e = _create(store, manual_start=True, duration_minutes=60, reminder_minutes=10)
    def state():
        fields = ("title", "options", "status", "starts_at", "reminder_minutes")
        return {name: copy.copy(getattr(e, name)) for name in fields}

    before = state()

    # With another change, which must not be kept either.
    with pytest.raises(v.BallotError):
        services.edit_election(e, **{"title": "Food", "start_at": "2999-01-01T00:00Z"} | change)

    assert state() == before


def test_an_edit_can_still_remove_the_duration_and_the_reminder(store):
    e = _create(store, manual_start=True, duration_minutes=60, reminder_minutes=10)

    services.edit_election(e, reminder_minutes=0)
    assert e.reminder_minutes is None
    services.edit_election(e, duration_minutes=0)
    assert e.options["duration_minutes"] is None


def test_discord_applies_the_same_limits():
    """The limits written in the messages are those of the code, and of the commands."""
    def limits(command):
        return {p.name: (p.min_value, p.max_value) for p in command.parameters}

    create, edit = limits(bot.create), limits(bot.edit)
    assert create["title"] == edit["title"] == (1, 150)
    assert create["duration_minutes"] == create["reminder_minutes"] == (1, MONTH)
    assert edit["duration_minutes"] == edit["reminder_minutes"] == (0, MONTH)
    assert create["max_grade"] == (1, 100)
    assert create["k"] == (1, 24)
    assert create["max_suggestions"] == (1, 100)
