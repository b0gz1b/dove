"""Polls about dates, shown in each reader's own time (issue #213)."""

import asyncio
import dataclasses
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_election_features import _interaction

import bot
import dates
import i18n
import services
import store as store_module
import voting as v
from store import Store

PARIS = "Europe/Paris"
FIRST = "Sat 9 Jan 2100 20:00 (Europe/Paris)"
SECOND = "Sun 10 Jan 2100 18:30 (Europe/Paris)"
TYPED = "2100-01-09 20:00\n2100-01-10 18:30"


def _timestamp(line, zone=PARIS):
    return dates.parse_date(line, zone, "en")[1]


# The written days of the week above must be those of 2100.
def _name(line, language="en"):
    return dates.parse_date(line, PARIS, language)[0]


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", lambda *_: None)
    return store


def _poll(store, **settings):
    settings = {"rule_key": "approval", "option_lines": TYPED, "time_zone": PARIS} | settings
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Game night", **settings
    ))


@pytest.mark.parametrize(
    "line",
    [
        "2030-01-05 20:00", "2030-01-05T20:00", "5 January 2030 8pm", "January 5, 2030 at 8:00 p.m.",
        "Saturday 5 Jan 2030 20:00", "samedi 5 janvier 2030 à 20h", "sam. 5 janv. 2030 20h00",
        "Sat 5 Jan 2030 20:00 (Europe/Paris)",
    ],
)
def test_french_and_english_input(line):
    assert dates.parse_date(line, PARIS, "en") == (
        "Sat 5 Jan 2030 20:00 (Europe/Paris)", 1893870000
    )


def test_every_month_written_is_read_again():
    for month in range(1, 13):
        for language in ("en", "fr"):
            timestamp = _timestamp(f"2100-{month:02}-01 00:00")
            name = dates.label(timestamp, PARIS, language)
            assert dates.parse_date(name, PARIS, language) == (name, timestamp)


def test_slash_dates():
    assert dates.parse_date("05/02/2100 20h", PARIS, "fr")[1] == _timestamp("2100-02-05 20:00")
    assert dates.parse_date("12/25/2100 20:00", PARIS, "en")[1] == _timestamp("2100-12-25 20:00")
    with pytest.raises(v.BallotError, match="two ways"):
        dates.parse_date("05/02/2100 20:00", PARIS, "en")


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("Saturday 8 pm", "Couldn't read"),
        ("2100-02-30 20:00", "Couldn't read"),
        ("0001-01-01 00:00", "Couldn't read"),
        ("2100-01-09", "Couldn't read"),
        ("9 jui 2100 20:00", "Couldn't read"),
        ("2100-01-09 25:00", "Couldn't read"),
        ("2000-01-09 20:00", "in the past"),
        ("2030-03-31 02:30", "doesn't exist"),
        ("2030-10-27 02:30", "happens twice"),
        ("Friday 5 January 2030 20:00", "day of the week"),
        ("2100-01-09 20:00 (America/Montreal)", "another time zone"),
    ],
)
def test_refused_dates(line, message):
    with pytest.raises(v.BallotError, match=message) as error:
        dates.parse_date(line, PARIS, "en")
    assert i18n.ballot_error(error.value, "fr") != i18n.ballot_error(ValueError("?"), "fr")


def test_the_same_date_written_twice():
    with pytest.raises(v.BallotError, match="listed twice"):
        dates.parse_dates("2100-01-09 20:00\n9 janvier 2100 à 20h", PARIS, "en")


@pytest.mark.parametrize("language", ["en", "fr"])
def test_the_longest_names_are_valid_options(language):
    zone = max(dates.zones().values(), key=len)
    for month in range(1, 13):
        name = dates.label(_timestamp(f"2100-{month:02}-28 20:00", zone), zone, language)
        assert v.parse_candidate_name(name) == name


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"rule_key": "plurality"}, "Approval voting"),
        ({"time_zone": "Paris"}, "Unknown time zone"),
        ({"open_submissions": True}, "can't collect options"),
        ({"candidates": "A, B", "option_lines": None}, "one date per line"),
    ],
)
def test_refused_settings(store, settings, message):
    with pytest.raises(v.BallotError, match=message):
        _poll(store, **settings)
    assert store.elections == {}


def test_the_poll_and_its_results_show_timestamps(store):
    e = _poll(store, time_zone="europe/paris")
    first, second = e.candidates
    stamp = f"<t:{_timestamp('2100-01-09 20:00')}:F>"

    assert (first, second) == (_name("2100-01-09 20:00"), _name("2100-01-10 18:30"))
    embed = bot.poll_embed(e)
    assert f"{first} · {stamp}" in embed.fields[0].value.replace("\\", "")
    assert "every date that suits you" in embed.description
    e.ballots["100"] = [first]
    services.close_election(e)
    results = bot.results_embed(e, bot.tally(e))
    assert stamp in results.description
    assert stamp in results.fields[0].value
    assert bot.export_data(e, bot.tally(e), identified=False)["poll"]["options"] == [first, second]


def test_the_command_opens_a_form_for_dates(store):
    interaction = _interaction(99)
    interaction.response.send_modal = AsyncMock()

    asyncio.run(bot.create.callback(
        interaction, title="Games", rule=SimpleNamespace(value="approval"), time_zone=PARIS
    ))

    form = interaction.response.send_modal.await_args.args[0]
    assert (form.field.label, form.field.placeholder) == ("Dates, one per line", "2027-01-09 20:00")
    typed = asyncio.run(bot._time_zones(interaction, "europe/par"))
    assert [choice.value for choice in typed] == [PARIS]


def test_a_copy_is_about_dates_too(store):
    source = _poll(store)

    poll, names, _ = services.copy_poll(source)
    copy = _poll(store, option_lines="\n".join(names), time_zone=poll["time_zone"])

    assert copy.date_options == source.date_options


def test_corrections_follow_the_date(store):
    e = _poll(store, manual_start=True, option_lines=TYPED + "\n2100-01-11 20:00")
    first, second, third = e.candidates

    undo, _ = services.rename_option(e, first, "2100-02-01 19:00")
    renamed = e.candidates[0]
    assert dates.time_of(e.date_options, renamed) == _timestamp("2100-02-01 19:00")
    assert first not in e.date_options["times"]
    undo()
    assert dates.time_of(e.date_options, first) == _timestamp("2100-01-09 20:00")
    with pytest.raises(v.BallotError, match="already in the poll"):
        services.rename_option(e, first, "10 January 2100 18:30", "fr")
    with pytest.raises(v.BallotError, match="as a date"):
        services.rename_option(e, first, "Later")
    services.remove_option(e, third, "99")
    assert list(e.date_options["times"]) == [first, second]


def _saved(path):
    with sqlite3.connect(path) as connection:
        return json.loads(connection.execute("SELECT metadata FROM elections").fetchone()[0])


def test_polls_saved_by_older_versions_still_load(store):
    e = _poll(store, time_zone=None, option_lines="A1\nB1")
    data = _saved(store.path)
    del data["date_options"]
    with sqlite3.connect(store.path) as connection:
        connection.execute("UPDATE elections SET metadata = ?", (json.dumps(data),))

    old = Store(store.path).get(e.id)

    assert old.date_options == {}
    assert bot.poll_embed(old).fields[0].value == "`1.` A1\n`2.` B1"


def test_a_version_without_the_field_keeps_it(store, monkeypatch):
    e = _poll(store)
    with monkeypatch.context() as older:
        older.setattr(store_module, "fields", lambda item: [
            f for f in dataclasses.fields(item) if f.name != "date_options"
        ])
        old = Store(store.path)
        assert old.get(e.id).candidates == e.candidates
        old.get(e.id).title = "Changed"
        asyncio.run(old.save())

    again = Store(store.path).get(e.id)

    assert (again.title, again.date_options) == ("Changed", e.date_options)
    # Renamed by a version that doesn't know the field: no wrong time is shown.
    again.date_options["times"]["Friday"] = again.date_options["times"][again.candidates[0]]
    assert dates.time_of(again.date_options, "Friday") is None


def test_voting_cannot_open_after_the_first_date(store, monkeypatch):
    late = "2199-01-01 10:00 +00:00"
    with pytest.raises(v.BallotError, match="before the first date"):
        _poll(store, start_at=late)
    assert store.elections == {}

    e = _poll(store, manual_start=True)
    with pytest.raises(v.BallotError, match="before the first date"):
        services.edit_election(e, title="New", start_at=late)
    assert (e.title, e.status, e.starts_at) == ("Game night", "draft", None)

    first = min(e.date_options["times"].values())
    services.check_before_dates(e, first - 1)
    with pytest.raises(v.BallotError, match="before the first date"):
        services.check_before_dates(e, first)


def test_a_date_cannot_be_moved_before_the_opening(store):
    e = _poll(store, start_at="2050-01-01 10:00 +00:00")
    with pytest.raises(v.BallotError, match="before the first date"):
        services.rename_option(e, e.candidates[0], "2049-01-01 20:00")


def test_a_draft_is_not_started_after_its_first_date(store, monkeypatch):
    e = _poll(store, manual_start=True)
    e.date_options["times"] = {name: 1 for name in e.candidates}
    monkeypatch.setattr(bot, "_get", AsyncMock(return_value=e))
    monkeypatch.setattr(bot, "can_manage", lambda *_: True)
    interaction = MagicMock()
    interaction.response.defer = interaction.followup.send = AsyncMock()

    asyncio.run(bot.start.callback(interaction, e.id))

    assert "before the first date" in interaction.followup.send.await_args.args[0]
    assert e.status == "draft"
