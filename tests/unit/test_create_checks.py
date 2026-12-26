"""Who suggested each option (#198), and refusals when creating a poll (#200, #188)."""

import asyncio
from types import SimpleNamespace

import pytest
from test_election_features import _election, _interaction

import bot
import i18n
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
    "k": (
        {"k": 1},
        "k-Approval, Phragmén (several winners)",
        "Vote par k-approbation, Phragmén (plusieurs élus)",
    ),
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


def _same_score(count, points):
    return {
        "en": f"With {count} options, the points `{points}` give every option the same score, "
              "whatever people vote. Use points that differ, such as `5,3,1`.",
        "fr": f"Avec {count} options, les points `{points}` donnent le même score à toutes les "
              "options, quels que soient les votes. Utilisez des points différents, par exemple "
              "`5,3,1`.",
    }


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("points", ["1001,1", "1" + "0" * 1100])
def test_points_above_1000_are_refused(store, language, points):
    message = {
        "en": "Points can't be more than 1000.",
        "fr": "Les points ne peuvent pas dépasser 1000.",
    }[language]

    assert _refusal(store, language, rule_key="positional", points=points) == message


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("points", ["5,5", "0", "0,0"])
def test_points_that_cannot_rank_anything_are_refused(store, language, points):
    reply = _refusal(store, language, rule_key="positional", points=points)

    assert reply == _same_score(2, points)[language]


@pytest.mark.parametrize(
    ("points", "scale"),
    [("1000", [1000, 0, 0]), ("5,5", [5, 5, 0]), ("3,2,1", [3, 2, 1]), ("1,0", [1, 0, 0])],
)
def test_points_are_completed_with_zeros(store, points, scale):
    election = _create(
        store, rule_key="positional", candidates="Tea, Coffee, Water", points=points
    )

    assert election.options == {"points": scale}


@pytest.mark.parametrize("language", ["en", "fr"])
def test_points_are_checked_again_with_the_final_number_of_options(store, language):
    election = _create(
        store, rule_key="positional", candidates=None, points="5,5", open_submissions=True
    )
    assert election.options["pending_points"] == "5,5"
    election.candidates.extend(["Tea", "Coffee"])

    with pytest.raises(voting.BallotError) as refusal:
        services.start_election(election)

    assert i18n.ballot_error(refusal.value, language) == _same_score(2, "5,5")[language]
    assert election.status == "submitting"
    election.candidates.append("Water")
    services.start_election(election)
    assert election.options == {"points": [5, 5, 0]}


@pytest.mark.parametrize("points", [[5, 5], [0], [10**1100, 0], [3]])
def test_polls_saved_with_points_now_refused_still_load_and_count(tmp_path, points):
    path = str(tmp_path / "elections.db")
    election = _election(
        Store(path),
        rule_key="positional",
        ballot_kind="ranking",
        options={"points": points},
        status="draft",
    )
    election = Store(path).get(election.id)

    services.start_election(election)
    election.ballots = {"1": [["Alpha"], ["Beta"]]}
    services.close_election(election)
    outcome = bot.tally(election)

    assert election.options == {"points": points}
    assert outcome.error is None
    ranked_apart = len(set(points + [0] * (2 - len(points)))) > 1
    assert (outcome.winners == ["Alpha"]) is ranked_apart
