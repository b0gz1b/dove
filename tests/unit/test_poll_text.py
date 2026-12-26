"""What polls, their results and `/election learn` tell people."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import bot
import voting
from store import Store

NOTES = {
    "en": "An option left out of a ballot gets no support from it.",
    "fr": "Une option omise d'un bulletin n'en reçoit aucun soutien.",
}
INSTRUCTIONS = {
    "en": "Options you leave out get no support from you.",
    "fr": "Les options que vous omettez ne reçoivent aucun soutien de votre part.",
}
COME_LAST = {
    "en": "Options you leave out come last.",
    "fr": "Les options omises sont classées dernières.",
}


@pytest.fixture(params=["en", "fr"])
def language(request, tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    asyncio.run(store.set_guild_setting(1, "language", request.param))
    monkeypatch.setattr(bot, "store", store)
    return request.param


def _poll(rule_key="bucklin_rounds", options=None, **changes):
    election = asyncio.run(
        bot.store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title="Poll",
            rule_key=rule_key,
            ballot_kind=voting.RULES[rule_key].ballot,
            candidates=["A", "B", "C", "D"],
            options=options or {},
            rules_version=voting.CURRENT_RULES,
        )
    )
    for name, value in changes.items():
        setattr(election, name, value)
    return election


def _method_field(embed):
    return next(f.value for f in embed.fields if f.name in ("Voting method", "Méthode de vote"))


def _learn(rule_key):
    send = AsyncMock()
    interaction = SimpleNamespace(guild_id=1, response=SimpleNamespace(send_message=send))
    asyncio.run(bot.learn.callback(interaction, SimpleNamespace(value=rule_key)))
    return send.await_args.kwargs["embed"]


def test_bucklin_by_rounds_poll_says_left_out_options_get_no_support(language):
    embed = bot.poll_embed(_poll())

    assert INSTRUCTIONS[language] in embed.description
    assert COME_LAST[language] not in embed.description
    assert NOTES[language] in _method_field(embed)


def test_bucklin_by_rounds_poll_with_earlier_rules_says_left_out_options_come_last(language):
    embed = bot.poll_embed(_poll(rules_version=0))

    assert COME_LAST[language] in embed.description
    assert INSTRUCTIONS[language] not in embed.description
    assert NOTES[language] not in _method_field(embed)


def test_other_ranked_methods_keep_their_instruction(language):
    embed = bot.poll_embed(_poll("borda"))

    assert COME_LAST[language] in embed.description
    assert INSTRUCTIONS[language] not in embed.description


def test_learn_explains_left_out_options_of_bucklin_by_rounds(language):
    embed = _learn("bucklin_rounds")

    assert NOTES[language] in embed.description
    how_to_vote = next(f.value for f in embed.fields if f.name in ("How to vote", "Comment voter"))
    assert INSTRUCTIONS[language] in how_to_vote
    assert INSTRUCTIONS[language] not in str(_learn("borda").to_dict())


def test_method_descriptions_and_links():
    assert voting.RULES["condorcet"].blurb.startswith("An option that beats")
    assert voting.RULES["maximin"].wikipedia_url.endswith("/Minimax_Condorcet_method")


def test_proxies_command_describes_its_parameter():
    parameter = bot.proxies.parameters[0]

    assert parameter.description == "The poll number / Numéro du sondage"


CLOSED = {"en": "This poll is closed.", "fr": "Ce sondage est clôturé."}
SETTINGS = [
    ("kapproval", {"k": 2}, {"en": "(k = 2)", "fr": "(k = 2)"}),
    ("positional", {"points": [5, 3, 1]}, {"en": "(points: 5, 3, 1)", "fr": "(points : 5, 3, 1)"}),
]


@pytest.mark.parametrize("rule_key", ["plurality", "veto", "approval", "range", "borda"])
def test_closed_poll_says_it_is_closed_instead_of_how_to_vote(language, rule_key):
    embed = bot.poll_embed(_poll(rule_key, status="closed"))

    assert embed.description == CLOSED[language]


@pytest.mark.parametrize("status", ["draft", "scheduled", "open", "closed", "cancelled"])
@pytest.mark.parametrize("rule_key,options,shown", SETTINGS)
def test_poll_always_shows_the_method_settings(language, status, rule_key, options, shown):
    embed = bot.poll_embed(_poll(rule_key, options, status=status))

    assert shown[language] in _method_field(embed)


@pytest.mark.parametrize("rule_key,options,shown", SETTINGS)
def test_results_show_the_method_settings(language, rule_key, options, shown):
    election = _poll(rule_key, options, status="closed")
    election.ballots = {"100": [["A"], ["B"], ["C"], ["D"]]}

    embed = bot.results_embed(election, bot.tally(election))

    assert shown[language] in _method_field(embed)


@pytest.mark.parametrize("status", ["submitting", "cancelled"])
@pytest.mark.parametrize(
    "rule_key,options,shown",
    [
        ("kapproval", {"pending_k": 3}, "(k = 3)"),
        ("kapproval", {"pending_k": None}, None),
        ("positional", {"pending_points": "5; 3 1"}, "(points: 5, 3, 1)"),
    ],
)
def test_poll_collecting_options_shows_its_settings(status, rule_key, options, shown):
    field = _method_field(bot.poll_embed(_poll(rule_key, options, status=status)))
    assert shown in field if shown else "k =" not in field
