import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
import voting
from store import Store


def _candidates(length):
    return [f"Option {index:02} " + "x" * (length - len(f"Option {index:02} ")) for index in range(25)]


def _election(store, candidates):
    election = asyncio.run(
        store.create(
            guild_id=1,
            channel_id=10,
            creator_id=99,
            title="Large poll",
            rule_key="plurality",
            ballot_kind="single",
            candidates=candidates,
            options={},
            closes_at=time.time() - 1,
        )
    )
    election.message_id = 123
    election.ballots = {"100": candidates[0]}
    return election


def _client_and_channel():
    message = MagicMock()
    message.edit = AsyncMock()
    channel = MagicMock()
    channel.fetch_message = AsyncMock(return_value=message)
    channel.send = AsyncMock()
    client = MagicMock()
    client.get_channel.return_value = channel
    return client, channel, message


def _assert_embeds_within_limits(embeds):
    assert embeds
    for embed in embeds:
        assert len(embed) <= 6000
        assert len(embed.fields) <= 25
        assert len(embed.title or "") <= 256
        assert len(embed.description or "") <= 4096
        assert all(
            len(field.name) <= 256 and len(field.value) <= 1024 for field in embed.fields
        )


def test_close_publishes_large_results_separately_from_poll(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    candidates = _candidates(60)
    election = _election(store, candidates)
    monkeypatch.setattr(bot, "store", store)
    client, channel, message = _client_and_channel()

    asyncio.run(bot.close_election(client, election))

    edit = message.edit.await_args.kwargs
    assert "embed" in edit and "embeds" not in edit
    assert edit["view"] is None
    _assert_embeds_within_limits([edit["embed"]])
    assert len(channel.send.await_args_list) == 1
    results = [call.kwargs["embed"] for call in channel.send.await_args_list]
    _assert_embeds_within_limits(results)
    assert all(candidate in str(results[0].to_dict()) for candidate in candidates)


def test_large_result_is_paginated_without_losing_candidates(tmp_path):
    store = Store(str(tmp_path / "elections.json"))
    candidates = _candidates(150)
    election = _election(store, candidates)
    outcome = voting.Outcome(
        "plurality",
        [candidates[0]],
        [[candidate] for candidate in candidates],
        None,
    )

    client, channel, _ = _client_and_channel()
    asyncio.run(bot._publish_results(client, election, outcome))

    pages = [call.kwargs["embed"] for call in channel.send.await_args_list]
    assert len(pages) > 1
    assert channel.send.await_count == len(pages)
    _assert_embeds_within_limits(pages)
    serialized = "\n".join(str(page.to_dict()) for page in pages)
    assert all(candidate in serialized for candidate in candidates)
    assert "continued" in pages[1].title


@pytest.mark.parametrize("route", ["button", "slash", "scheduled"])
def test_each_close_route_publishes_results_once(tmp_path, monkeypatch, route):
    store = Store(str(tmp_path / "elections.json"))
    election = _election(store, ["Alpha", "Beta"])
    monkeypatch.setattr(bot, "store", store)
    client, channel, _ = _client_and_channel()

    if route == "button":
        interaction = SimpleNamespace(
            client=client,
            guild_id=1,
            user=SimpleNamespace(id=99),
            permissions=SimpleNamespace(manage_guild=False),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        asyncio.run(bot.CloseButton(election.id).callback(interaction))
    elif route == "slash":
        interaction = SimpleNamespace(
            client=client,
            guild_id=1,
            user=SimpleNamespace(id=99),
            permissions=SimpleNamespace(manage_guild=False),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        asyncio.run(bot.close.callback(interaction, election.id))
        interaction.followup.send.assert_awaited_once()
        assert interaction.followup.send.await_args.kwargs["ephemeral"] is True
    else:
        asyncio.run(bot.BallotBot.auto_close.coro(client))

    assert election.status == "closed"
    assert channel.send.await_count == 1
    _assert_embeds_within_limits([channel.send.await_args.kwargs["embed"]])


def _tied_irv_election(store, title="Tied"):
    election = asyncio.run(
        store.create(
            guild_id=1, channel_id=10, creator_id=99, title=title, rule_key="irv",
            ballot_kind="ranking", candidates=["A", "B"], options={},
        )
    )
    election.message_id = 123
    election.ballots = {"1": [["A"], ["B"]], "2": [["B"], ["A"]]}
    return election


def test_saved_seed_gives_the_same_result_after_a_restart(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    monkeypatch.setattr(bot, "store", store)
    winners = set()
    for index in range(30):
        election = _tied_irv_election(store, str(index))
        client, channel, _ = _client_and_channel()
        asyncio.run(bot.close_election(client, election))
        published = channel.send.await_args_list[0].kwargs["embed"]

        reloaded = Store(path).get(election.id)
        assert reloaded.tie_break_seed == election.tie_break_seed is not None
        assert bot.results_embed(reloaded, bot.tally(reloaded)).to_dict() == published.to_dict()
        winners.update(bot.tally(reloaded).winners)
    assert winners == {"A", "B"}


def test_polls_closed_without_a_seed_keep_alphabetical_tie_breaks(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = _tied_irv_election(store)
    assert "random draw" in bot.poll_embed(election).footer.text

    election.status = "closed"
    interaction = MagicMock(guild_id=1)
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    asyncio.run(bot.results.callback(interaction, election.id, compare=True))

    assert election.tie_break_seed is None
    assert bot.tally(election).winners == ["A"]
    assert "option-name order" in bot.poll_embed(election).footer.text
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "ordre lexicographique" in bot.poll_embed(election).footer.text
    election.tie_break_seed = "4821"
    assert "tirage au sort" in bot.poll_embed(election).footer.text


def test_comparison_command_uses_the_saved_seed(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = _tied_irv_election(store)
    election.status = "closed"
    election.tie_break_seed = next(
        seed for seed in map(str, range(100))
        if voting.tie_break_order(["A", "B"], seed) == ["B", "A"]
    )
    interaction = MagicMock(guild_id=1)
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()

    asyncio.run(bot.results.callback(interaction, election.id, compare=True))

    result, comparison = [call.kwargs["embed"] for call in interaction.followup.send.await_args_list]
    assert "**B**" in result.description
    irv_label = voting.RULES["irv"].label
    field = next(field for field in comparison.fields if irv_label in field.value)
    assert field.name.startswith("B ")


def test_results_say_when_a_tie_break_decided_the_winner(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = _tied_irv_election(store)
    election.status = "closed"

    def description():
        return bot.results_embed(election, bot.tally(election)).description

    assert "Result: **A**" in description()
    assert "settled by alphabetical order" in description()
    election.tie_break_seed = "4821"
    assert "settled by random draw (seed `4821`)" in description()

    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "tirage au sort (graine `4821`)" in description()
    election.tie_break_seed = None
    assert "ordre alphabétique" in description()

    asyncio.run(store.set_guild_setting(1, "language", "en"))
    election.ballots["3"] = [["A"], ["B"]]
    assert description() == "Result: **A**"


def test_comparison_marks_methods_decided_by_a_tie_break(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = _tied_irv_election(store)

    def compare():
        ballots = list(election.ballots.values())
        return bot.compare_embed(election, voting.compare_rankings(ballots, ["A", "B"]))

    lines = "\n".join(field.value for field in compare().fields).splitlines()
    assert f"• {voting.RULES['irv'].label} ⚖️" in lines
    assert f"• {voting.RULES['borda'].label}" in lines
    assert "⚖️ = a tie inside the method decided its result" in compare().description
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "⚖️ = une égalité interne" in compare().description

    election.ballots["3"] = [["A"], ["B"]]
    assert "⚖️" not in str(compare().to_dict())
