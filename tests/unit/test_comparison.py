"""The comparison of methods says what it counts, and leaves nothing out (issue #195)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
import voting
from store import Store

# Invented ballots: C > A = B = D and B > A > C > D
OLDER = [[["C"], ["A", "B", "D"]], [["B"], ["A"], ["C"], ["D"]]]
SIMPLE = [[["A"], ["B"], ["C"]]] * 2 + [[["B"], ["A"], ["C"]]]
EARLIER = "This comparison uses the earlier rules"
CURRENT = "This comparison uses the current rules"
LEFT_OUT = "Older ballots don't show which options were left out"


@pytest.fixture
def store(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.sqlite3"))
    monkeypatch.setattr(bot, "store", store)
    return store


def _election(store, ballots, *, rule_key="borda", options=None, language="en",
              version=voting.CURRENT_RULES, candidates=("A", "B", "C"), title="Poll"):
    asyncio.run(store.set_guild_setting(1, "language", language))
    election = asyncio.run(
        store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title=title,
            rule_key=rule_key,
            ballot_kind="ranking",
            candidates=list(candidates),
            options=options or {},
            closes_at=None,
        )
    )
    election.rules_version = version
    election.status = "closed"
    election.ballots = {str(100 + i): ballot for i, ballot in enumerate(ballots)}
    return election


def _compare(election, *, recompute=False):
    """Run `/election results` with `compare`, and return the embed of the comparison."""
    interaction = MagicMock(guild_id=1, channel_id=10)
    interaction.user.id = 99
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    asyncio.run(
        bot.results.callback(interaction, election.id, compare=True, recompute=recompute)
    )
    return interaction.followup.send.await_args_list[-1].kwargs["embed"]


def _heading_of(embed, method):
    return next(f.name for f in embed.fields if f"• {method}" in f.value.splitlines())


@pytest.mark.parametrize("recompute, said, not_said", [
    (False, EARLIER, CURRENT), (True, CURRENT, EARLIER),
])
def test_an_older_poll_says_which_rules_are_compared(store, recompute, said, not_said):
    election = _election(store, OLDER, version=0, candidates=("A", "B", "C", "D"))

    embed = _compare(election, recompute=recompute)

    assert said in embed.description and not_said not in embed.description
    assert (LEFT_OUT in embed.description) == recompute
    bucklin = _heading_of(embed, voting.RULES["bucklin_rounds"].label)
    assert bucklin.startswith("C  " if recompute else "A / B (tie)")


def test_the_rules_are_named_in_french(store):
    election = _election(store, OLDER, version=0, language="fr", candidates=("A", "B", "C", "D"))

    assert "les règles antérieures" in _compare(election).description
    assert "les règles actuelles, et non" in _compare(election, recompute=True).description


@pytest.mark.parametrize("recompute", [False, True])
def test_a_current_poll_says_nothing_about_rules(store, recompute):
    embed = _compare(_election(store, SIMPLE), recompute=recompute)

    assert "rules" not in embed.description


@pytest.mark.parametrize(
    "rule_key, options, language, line",
    [
        ("kapproval", {"k": 2}, "en", "k-Approval (k = 2)"),
        ("kapproval", {"k": 2}, "fr", "Vote par k-approbation (k = 2)"),
        ("positional", {"points": [5, 3, 0]}, "en",
         "Positional scoring (custom points) (points: 5, 3, 0)"),
        ("positional", {"points": [5, 3, 0]}, "fr",
         "Décompte positionnel (barème personnalisé) (barème : 5, 3, 0)"),
    ],
)
def test_the_poll_method_is_compared_with_its_settings(store, rule_key, options, language, line):
    election = _election(store, SIMPLE, rule_key=rule_key, options=options, language=language)
    if language == "fr":
        line = bot._rule_line(election)

    embed = _compare(election)

    winners = bot.tally(election).winners
    assert _heading_of(embed, line).startswith(" / ".join(winners))


def test_the_settings_are_used():
    ballots = [[["A"], ["B"], ["C"]]] * 3 + [[["B"], ["C"], ["A"]]] * 2

    def winners(k):
        compared = voting.compare_rankings(
            ballots, ["A", "B", "C"], rule_key="kapproval", options={"k": k}
        )
        return compared[voting.RULES["kapproval"].label].winners

    assert (winners(1), winners(2)) == (["A"], ["B"])


def test_a_method_without_settings_is_listed_once(store):
    embed = _compare(_election(store, SIMPLE))

    lines = "\n".join(f.value for f in embed.fields).splitlines()
    assert lines.count(f"• {voting.RULES['borda'].label}") == 1


def test_an_option_named_like_an_error_is_a_winner(store):
    winner = "⚠️ error"
    election = _election(store, [[[winner], ["B"]]] * 3, candidates=(winner, "B"))

    embed = _compare(election)

    assert embed.description == "Every method gives the same result."
    assert embed.fields[0].name.startswith(f"{winner}  (")


def test_errors_are_listed_apart_from_winners(store):
    election = _election(store, SIMPLE, candidates=("⚠️ error", "B", "C"))
    results = {
        voting.RULES["borda"].label: voting.Outcome("borda", ["⚠️ error"], [["⚠️ error"]], None),
        voting.RULES["black"].label: voting.Outcome("black", [], [], None, error="Boom"),
    }

    embed = bot.compare_embed(election, results)

    assert embed.description == "Every method gives the same result."
    assert [(f.name, f.value) for f in embed.fields] == [
        ("⚠️ error  (1)", f"• {voting.RULES['borda'].label}"),
        ("⚠️ error  (1)", f"• {voting.RULES['black'].label}"),
    ]
    only_errors = bot.compare_embed(
        election, {"x": voting.Outcome("black", [], [], None, error="Boom")}
    )
    assert only_errors.description == "None of the methods gave a result."


@pytest.mark.parametrize("language", ["en", "fr"])
@pytest.mark.parametrize("title", ["x" * 150 + "y" * 100, "*" * 150])
def test_a_long_title_is_shortened_with_an_ellipsis(store, language, title):
    election = _election(store, SIMPLE, language=language, title=title)

    shown = _compare(election).title

    assert len(shown) <= 256 and shown.endswith("…")
    assert not shown.endswith("\\…")
