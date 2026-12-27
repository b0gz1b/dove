import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
from store import Store


def _interaction(user_id, channel_id, manage_guild=False):
    interaction = MagicMock(guild_id=1, channel_id=channel_id)
    interaction.user = SimpleNamespace(id=user_id, display_name="Someone")
    interaction.permissions = SimpleNamespace(
        manage_guild=manage_guild, read_message_history=True
    )
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


@pytest.fixture
def poll(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "elections.db"))
    monkeypatch.setattr(bot, "store", store)
    ballots = {str(n): [["A" * 60], ["B" * 60]] for n in range(40)}  # long enough for two messages
    return asyncio.run(
        store.create(
            guild_id=1, channel_id=10, creator_id=99, title="Secret", rule_key="borda",
            ballot_kind="ranking", candidates=["A" * 60, "B" * 60], ballots=ballots,
            option_descriptions={"A" * 60: "About A"}, status="closed",
        )
    )


@pytest.mark.parametrize(
    "user_id, channel_id, manage_guild, private",
    [(300, 10, False, False), (300, 20, False, True), (99, 20, False, False),
     (300, 20, True, False)],
)
def test_results_are_private_outside_the_poll_channel(
    poll, user_id, channel_id, manage_guild, private
):
    interaction = _interaction(user_id, channel_id, manage_guild)
    asyncio.run(bot.results.callback(interaction, poll.id, compare=True))

    interaction.response.defer.assert_awaited_once_with(ephemeral=private)
    sent = interaction.followup.send.await_args_list
    assert len(sent) >= 2 and all(call.kwargs["ephemeral"] is private for call in sent)


@pytest.mark.parametrize("channel_id, private", [(10, False), (20, True)])
def test_ballots_and_descriptions_are_private_outside_the_poll_channel(poll, channel_id, private):
    ballots, info = _interaction(99, channel_id), _interaction(99, channel_id)
    asyncio.run(bot.ballots.callback(ballots, poll.id))
    asyncio.run(bot.option_info.callback(info, poll.id, 1))

    sent = [
        *ballots.response.send_message.await_args_list,
        *ballots.followup.send.await_args_list,
        *info.response.send_message.await_args_list,
    ]
    assert len(sent) >= 3 and all(call.kwargs["ephemeral"] is private for call in sent)
