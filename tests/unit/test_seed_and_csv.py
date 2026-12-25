"""The seed's fingerprint (#217), ballots cast by proxy (#207) and the CSV export (#214)."""

import asyncio
import csv
import hashlib
import io
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from test_election_features import _election, _interaction

import bot
import services
from store import Store

LABELS = ("Ballot", "Voter", "By proxy")


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "schedule_refresh", MagicMock())
    return store


def _create(store, **settings):
    return asyncio.run(services.create_election(store, **{
        "guild_id": 1, "channel_id": 10, "creator_id": 99, "title": "T", "rule_key": "irv",
        "candidates": "A, B, C", **settings,
    }))


def _shown(e):
    embed = bot.poll_embed(e)
    return "\n".join([*(f.value for f in embed.fields), embed.footer.text])


# ---- seed


def test_votes_cast_after_a_failed_closure_are_counted(store):
    e = _create(store)
    e.ballots["1"] = [["A"]]
    services.close_election(e)
    assert asyncio.run(bot.count_closed(e)).winners == ["A"]  # asked while the save waits
    services.undo_close(e)
    e.ballots |= {"2": [["B"]], "3": [["B"]]}
    services.close_election(e)
    assert asyncio.run(bot.count_closed(e)).winners == ["B"]


def test_a_cancelled_poll_does_not_promise_its_seed(store):
    e = _create(store)
    e.status = "cancelled"
    assert "SHA-256" not in _shown(e)


@pytest.mark.parametrize("settings", [{}, {"manual_start": True}, {"open_submissions": True}])
def test_fingerprint_is_shown_from_the_opening_and_matches_the_seed(store, settings):
    e = _create(store, **settings)
    if settings:
        assert e.tie_break_seed is None and "SHA-256" not in _shown(e)
        services.start_election(e)
    asyncio.run(store.save(e))
    e = Store(store.path).get(e.id)
    fingerprint = re.search(r"[0-9a-f]{64}", _shown(e))[0]
    assert e.tie_break_seed not in _shown(e)

    services.close_election(e)
    closed = _shown(e)
    seed = re.search(r"seed: `([\w-]+)`", closed)[1]
    assert hashlib.sha256(seed.encode()).hexdigest() == fingerprint and fingerprint in closed


def test_undone_opening_forgets_the_seed(store):
    e = _create(store, manual_start=True)
    services.start_election(e)()
    assert e.tie_break_seed is None and services.seed_fingerprint(e) is None


def test_poll_opened_by_an_older_version_promises_nothing(store):
    e = _election(store, rule_key="irv", ballot_kind="ranking")
    assert "SHA-256" not in _shown(e) and "at closing" in _shown(e)
    services.close_election(e)
    first = e.tie_break_seed
    assert first and "SHA-256" not in _shown(e)
    services.undo_close(e)
    assert e.tie_break_seed is None


def test_methods_without_a_draw_show_no_fingerprint(store):
    assert "SHA-256" not in _shown(_create(store, rule_key="borda"))


# ---- proxies


def _proxy_poll(store):
    e = _election(store, status="closed", public_ballots=True, candidates=["Alpha", "Beta"],
                  procurations={"200": "100", "300": "100"},
                  ballots={"100": "Alpha", "300": "Beta"},
                  proxy_ballots={"100": {"200": "Beta"}})
    return e


@pytest.mark.parametrize("identified", [True, False])
def test_named_ballots_say_which_were_cast_by_proxy(store, identified):
    e = _proxy_poll(store)
    click = _interaction(99)
    asyncio.run(bot.ballots.callback(click, e.id, identified=identified))
    text = click.response.send_message.await_args.args[0]
    data = bot.export_data(e, bot.tally(e), identified=identified)
    if identified:
        assert [line for line in text.splitlines() if "by proxy" in line][0].count("<@200>") == 1
        assert text.count("by proxy") == 1  # 300 voted before their proxy did
        assert {b["voter_id"]: b["by_proxy"] for b in data["ballots"]} == {
            "100": False, "200": True, "300": False}
    else:
        assert "proxy" not in text and all(set(b) == {"ballot"} for b in data["ballots"])


# ---- CSV


def _table(kind, ballots, options, delimiter=","):
    entries = [b if isinstance(b, dict) and "ballot" in b else {"ballot": b} for b in ballots]
    raw = services.ballots_csv({"poll": {"ballot": kind, "options": options}, "ballots": entries},
                               labels=LABELS, delimiter=delimiter)
    assert raw.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), delimiter=delimiter))


@pytest.mark.parametrize("kind, ballot, cells", [
    ("single", "B", ["0", "1", "0"]),
    ("veto", "C", ["0", "0", "1"]),
    ("approval", ["A", "C"], ["1", "0", "1"]),
    ("approval", [], ["0", "0", "0"]),
    ("grades", {"A": 0, "B": 7, "C": 10}, ["0", "7", "10"]),
    ("ranking", [["B"], ["A", "C"]], ["2", "1", "2"]),
    ("ranking", [["C"]], ["", "", "1"]),
])
def test_csv_row_of_each_kind(kind, ballot, cells):
    assert _table(kind, [ballot], ["A", "B", "C"]) == [["Ballot", "A", "B", "C"], ["1", *cells]]


@pytest.mark.parametrize("delimiter", [",", ";"])
def test_csv_names_are_kept_and_never_run_as_formulas(delimiter):
    names = ['Dune, "2"; é', "=1+1", "+1", "-1", "@SUM", "A;+1;x", "A, -1", "Mid-size"]
    assert _table("single", ["+1"], names, delimiter)[0] == [
        "Ballot", 'Dune, "2"; é', "'=1+1", "'+1", "'-1", "'@SUM", "A;'+1;x", "A,' -1", "Mid-size"]


def test_csv_voters_are_not_rounded():
    voter = "123456789012345678"
    rows = _table("single", [
        {"ballot": "A", "voter_id": voter, "by_proxy": True},
        {"ballot": "A", "voter_id": "erased-1f", "by_proxy": False},
    ], ["A"])
    assert rows == [[*LABELS, "A"], ["1", f"<@{voter}>", "1", "1"], ["2", "erased-1f", "0", "1"]]


@pytest.mark.parametrize("language, header", [("en", "Ballot,"), ("fr", "Bulletin;")])
def test_export_sends_both_files_in_the_same_order(store, language, header):
    asyncio.run(store.set_guild_setting(1, "language", language))
    e = _proxy_poll(store)
    click = _interaction(99)
    click.response.defer = MagicMock(side_effect=lambda **_: asyncio.sleep(0))
    asyncio.run(bot.export.callback(click, e.id))
    sent = click.followup.send.await_args.kwargs
    names = SimpleNamespace(files=[f.filename for f in sent["files"]])
    assert names.files == [f"dove-poll-{e.id}.json", f"dove-poll-{e.id}.csv"]
    text = sent["files"][1].fp.read().decode("utf-8-sig")
    assert text.startswith(header) and len(text.splitlines()) == 4
    assert not {"100", "200", "300"} & set(re.split(r"\W+", text))
