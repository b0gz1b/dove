import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import bot
import services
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
    channel.get_partial_message = MagicMock(return_value=message)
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
    assert [item.item.label for item in edit["view"].children] == ["My ballot"]
    _assert_embeds_within_limits([edit["embed"]])
    assert len(channel.send.await_args_list) == 1
    results = [call.kwargs["embed"] for call in channel.send.await_args_list]
    _assert_embeds_within_limits(results)
    assert all(candidate in str(results[0].to_dict()) for candidate in candidates)


def test_large_result_is_paginated_without_losing_candidates(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.json"))
    monkeypatch.setattr(bot, "store", store)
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
            channel_id=10,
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
            channel_id=10,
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
    assert "alphabetical order" in bot.poll_embed(election).footer.text
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "ordre alphabétique" in bot.poll_embed(election).footer.text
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
    names = "\n".join(field.value for field in comparison.fields)
    assert "Plurality (top choice only)" in names and "Veto (last choice only)" in names
    field = next(field for field in comparison.fields if irv_label in field.value)
    assert field.name.startswith("B ")


def test_results_say_when_a_tie_break_decided_the_winner(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    election = _tied_irv_election(store)
    election.status = "closed"
    election.rules_version = voting.CURRENT_RULES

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
    assert "⚖️ = decided by a tie-break" in compare().description
    asyncio.run(store.set_guild_setting(1, "language", "fr"))
    assert "⚖️ = décidé par un départage" in compare().description

    election.ballots["3"] = [["A"], ["B"]]
    assert "⚖️" not in str(compare().to_dict())


def _forbidden():
    return discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Permissions")


def _close_interaction(client):
    interaction = MagicMock(client=client, guild_id=1)
    interaction.user.id = 99
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def _run_loop_at(monkeypatch, client, now):
    monkeypatch.setattr(bot.time, "time", lambda: now)
    asyncio.run(bot.BallotBot.auto_close.coro(client))


@pytest.mark.parametrize("route", ["button", "slash"])
@pytest.mark.parametrize("error", [_forbidden(), ConnectionResetError()])
def test_failed_publication_is_reported_and_retried(tmp_path, monkeypatch, route, error):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _election(store, ["Alpha", "Beta"])
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_publish_retry_at", {})
    client, channel, _ = _client_and_channel()
    channel.send.side_effect = error
    interaction = _close_interaction(client)

    if route == "button":
        asyncio.run(bot.CloseButton(election.id).callback(interaction))
    else:
        asyncio.run(bot.close.callback(interaction, election.id))

    assert election.status == "closed"
    interaction.followup.send.assert_awaited_once()
    assert "couldn't be posted" in interaction.followup.send.await_args.args[0]
    assert len(Store(path).unpublished_elections()) == 1

    channel.send.reset_mock(side_effect=True)
    _run_loop_at(monkeypatch, client, election.closed_at + 30)
    channel.send.assert_not_awaited()
    _run_loop_at(monkeypatch, client, election.closed_at + 90)
    channel.send.assert_awaited_once()
    _run_loop_at(monkeypatch, client, election.closed_at + 9000)
    channel.send.assert_awaited_once()
    assert Store(path).unpublished_elections() == []


def test_results_are_published_after_a_restart_during_closing(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _election(store, ["Alpha", "Beta"])
    services.close_election(election)
    asyncio.run(store.save())

    monkeypatch.setattr(bot, "store", Store(path))
    monkeypatch.setattr(bot, "_publish_retry_at", {})
    client, channel, message = _client_and_channel()
    asyncio.run(bot.BallotBot.auto_close.coro(client))

    channel.send.assert_awaited_once()
    view = message.edit.await_args.kwargs["view"]
    assert [item.item.label for item in view.children] == ["My ballot"]


def test_retry_resumes_after_the_pages_already_posted(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    election = _election(store, ["Alpha", "Beta"])
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_publish_retry_at", {})
    pages = [discord.Embed(title=str(number)) for number in range(3)]
    monkeypatch.setattr(bot, "_result_pages", lambda *_: pages)
    client, channel, _ = _client_and_channel()
    channel.send.side_effect = [None, _forbidden(), None, None]

    asyncio.run(bot.close_election(client, election))
    assert election.pending_results_page == 1
    _run_loop_at(monkeypatch, client, election.closed_at + 90)

    assert [call.kwargs["embed"].title for call in channel.send.await_args_list] == [
        "0", "1", "1", "2",
    ]
    assert election.pending_results_page is None


def test_retries_stop_after_a_day(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    election = _election(store, ["Alpha", "Beta"])
    monkeypatch.setattr(bot, "store", store)
    monkeypatch.setattr(bot, "_publish_retry_at", {})
    client, channel, _ = _client_and_channel()
    channel.send.side_effect = _forbidden()
    asyncio.run(bot.close_election(client, election))

    _run_loop_at(monkeypatch, client, election.closed_at + 25 * 3600)

    channel.send.assert_awaited_once()
    assert store.unpublished_elections() == []


def test_poll_stays_open_when_closing_cannot_be_saved(tmp_path, monkeypatch):
    path = str(tmp_path / "elections.db")
    store = Store(path)
    election = _election(store, ["Alpha", "Beta"])
    asyncio.run(store.save())
    monkeypatch.setattr(bot, "store", store)
    client, channel, _ = _client_and_channel()
    interaction = _close_interaction(client)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_write_snapshot", MagicMock(side_effect=OSError("disk full")))
        asyncio.run(bot.CloseButton(election.id).callback(interaction))

    assert election.is_open
    assert election.tie_break_seed is None
    assert election.ballot_order is None
    assert store.unpublished_elections() == []
    channel.send.assert_not_awaited()
    assert "still open" in interaction.followup.send.await_args.args[0]

    asyncio.run(bot.BallotBot.auto_close.coro(client))
    assert Store(path).get(election.id).status == "closed"
    channel.send.assert_awaited_once()


@pytest.mark.parametrize("count, length", [(12, 26), (25, 60)])
def test_comparison_fits_discord_limits_when_many_options_tie(
    tmp_path, monkeypatch, count, length
):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    names = [name.strip().ljust(length, "x") for name in _candidates(length)[:count]]
    election = _tied_irv_election(store)
    election.candidates = names
    # A cycle: every option loses to another, so the Condorcet rule ties them all.
    election.ballots = {
        str(shift): [[name] for name in names[shift:] + names[:shift]] for shift in range(count)
    }
    election.status = "closed"
    interaction = _close_interaction(MagicMock())

    asyncio.run(bot.results.callback(interaction, election.id, compare=True))

    embeds = [call.kwargs["embed"] for call in interaction.followup.send.await_args_list]
    _assert_embeds_within_limits(embeds)
    comparison = [embed for embed in embeds if "Comparison" in embed.title]
    fields = [field for embed in comparison for field in embed.fields]
    tie = "\n".join(field.value for field in fields if f"{count}-way tie" in field.name)
    assert all(name in tie for name in names)
    text = "\n".join(field.value for field in fields)
    assert all(voting.RULES[key].label in text for key in voting.COMPARABLE_ON_RANKINGS)


def test_round_results_share_the_position_of_tied_options():
    round_result = voting.RoundResult(
        "runoff", [["A", "B"], ["C"]], {"A": "2", "B": "2", "C": "1"}
    )

    assert bot._round_lines(round_result, None) == [
        "`1.` **A** *(tied)* — 2 votes",
        "`1.` **B** *(tied)* — 2 votes",
        "`3.` **C** — 1 vote",
    ]


@pytest.mark.parametrize(
    "share, bar",
    [
        (0, "░░░░░░░░░░"),
        (0.001, "▏░░░░░░░░░"),
        (2 / 10, "██░░░░░░░░"),
        (0.75, "███████▌░░"),
        (0.999, "██████████"),
        (1, "██████████"),
    ],
)
def test_result_bar_length_matches_the_value(share, bar):
    assert bot._bar(share) == bar
