"""Who suggested each option (#198), and refusals when creating a poll (#200, #188)."""

import asyncio
from types import SimpleNamespace

import pytest
from test_election_features import _election, _interaction

import bot
import services
import voting
from store import Store


@pytest.mark.parametrize(
    ("language", "colon", "erased"), [("en", ": ", "*erased*"), ("fr", " : ", "*effacé*")]
)
def test_candidates_names_who_suggested_each_option(tmp_path, monkeypatch, language, colon, erased):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = _election(
        store,
        option_submitters={"Alpha": "201", "Beta": services.ERASED_PREFIX + "0123456789abcdef"},
    )
    interaction = _interaction(99)

    asyncio.run(bot.candidates.callback(interaction, election.id))

    reply = interaction.response.send_message.await_args
    assert reply.args[0] == f"**Alpha**{colon}<@201>\n**Beta**{colon}{erased}"
    assert reply.kwargs["allowed_mentions"].to_dict() == {"parse": []}


def _create(store, **kwargs):
    kwargs = {"rule_key": "approval", "candidates": "Tea, Coffee", **kwargs}
    return asyncio.run(services.create_election(
        store, guild_id=1, channel_id=10, creator_id=99, title="Drinks", **kwargs
    ))


def _refusal(store, language, **kwargs):
    """Create a poll with the command, and return its refusal as the creator reads it."""
    asyncio.run(store.set_guild_setting(1, "language", language))
    interaction = _interaction(99)
    arguments = {"candidates": "Tea, Coffee", **kwargs}
    rule = arguments.pop("rule_key", "approval")
    asyncio.run(bot.create.callback(
        interaction, title="Drinks", rule=SimpleNamespace(value=rule), **arguments
    ))
    assert store.elections == {}
    reply = interaction.response.send_message.await_args
    assert reply.kwargs == {"ephemeral": True}
    return reply.args[0]


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    return store


@pytest.mark.parametrize(
    ("language", "message"),
    [
        ("en", "A reminder needs a duration, so that voting has a closing time. Set "
               "`duration_minutes`."),
        ("fr", "Un rappel nécessite une durée, pour que le vote ait une heure de clôture. "
               "Définissez `duration_minutes`."),
    ],
)
def test_a_reminder_without_a_duration_asks_for_one(store, language, message):
    assert _refusal(store, language, reminder_minutes=5) == message


def test_a_poll_collecting_options_can_start_with_one(store):
    election = _create(store, candidates="Tea", open_submissions=True)

    assert election.candidates == ["Tea"]
    with pytest.raises(voting.BallotError, match="at least two options"):
        services.start_election(election)

    election.candidates.append("Coffee")
    services.start_election(election)
    assert election.is_open


@pytest.mark.parametrize(
    ("rule_key", "settings"), [("kapproval", {}), ("positional", {"points": "5,3,1"})]
)
def test_one_option_is_reported_before_settings_that_need_more(store, rule_key, settings):
    election = _create(
        store, rule_key=rule_key, candidates="Tea", open_submissions=True, **settings
    )

    with pytest.raises(voting.BallotError, match="at least two options"):
        services.start_election(election)


def test_a_poll_without_suggestions_still_needs_two_options(store):
    assert _refusal(store, "en", candidates="Tea").startswith("Give between 2 and 25 options")


USED_BY = {
    "k": ({"k": 1}, "k-Approval", "Vote par k-approbation"),
    "points": (
        {"points": "5,3"},
        "Positional scoring (custom points)",
        "Décompte positionnel (barème personnalisé)",
    ),
    "max_grade": (
        {"max_grade": 10},
        "Range voting (Score voting), Majority Judgment",
        "Vote par notes (vote par valeurs), Jugement majoritaire",
    ),
}


@pytest.mark.parametrize("open_submissions", [False, True])
@pytest.mark.parametrize("name", USED_BY)
def test_a_setting_the_method_ignores_is_refused(store, name, open_submissions):
    setting, english, french = USED_BY[name]
    settings = {**setting, "open_submissions": open_submissions}

    assert _refusal(store, "en", **settings) == (
        f"`{name}` only applies to these methods: {english}. Remove it, or choose one of them."
    )
    assert _refusal(store, "fr", **settings) == (
        f"`{name}` ne s'applique qu'à ces méthodes : {french}. Retirez ce paramètre ou "
        "choisissez l'une d'elles."
    )


@pytest.mark.parametrize(("given", "used"), [(None, 10), (5, 5)])
def test_the_highest_grade_is_10_unless_given(store, given, used):
    election = _create(store, rule_key="range", max_grade=given)
    collecting = _create(store, rule_key="range", max_grade=given, open_submissions=True)

    assert election.options == {"max_grade": used}
    assert collecting.options["pending_max_grade"] == used


def test_a_collecting_poll_saved_with_an_unused_setting_still_starts(store):
    election = _election(
        store,
        rule_key="approval",
        ballot_kind="approval",
        status="submitting",
        options={"pending_k": 3, "pending_points": "5,3", "pending_max_grade": 10},
    )

    services.start_election(election)

    assert election.options == {}
