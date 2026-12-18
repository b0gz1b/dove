import asyncio
import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from store import Store


pytestmark = pytest.mark.integration


class _SmokeResponse:
    def __init__(self, channel):
        self.channel = channel
        self.messages = []
        self.edits = []
        self.original_message = None

    async def send_message(self, content=None, **kwargs):
        self.messages.append((content, kwargs))
        if kwargs.get("embed") is not None and not kwargs.get("ephemeral", False):
            self.original_message = await self.channel.send(content=content, **kwargs)

    async def defer(self, **kwargs):
        self.deferred = kwargs

    async def edit_message(self, **kwargs):
        self.edits.append(kwargs)


class _SmokeInteraction:
    def __init__(self, client, channel, guild_id, user_id):
        self.client = client
        self.channel_id = channel.id
        self.guild_id = guild_id
        self.user = SimpleNamespace(id=user_id, display_name=f"Test user {user_id}")
        self.permissions = SimpleNamespace(manage_guild=False)
        self.response = _SmokeResponse(channel)
        self.followup = SimpleNamespace(send=AsyncMock())

    async def original_response(self):
        assert self.response.original_message is not None
        return self.response.original_message


def _contains_option(command, name):
    return any(
        option.name == name or _contains_option(option, name)
        for option in getattr(command, "options", [])
    )


async def _run_smoke(token, guild_id, database_path):
    os.environ["BALLOTBOT_DB"] = database_path
    os.environ["DEV_GUILD_ID"] = str(guild_id)
    import bot as ballot_bot

    client = ballot_bot.bot
    gateway = None
    channel = None
    messages = []
    try:
        await client.login(token)
        gateway = asyncio.create_task(client.connect(reconnect=False))
        await asyncio.wait_for(client.wait_until_ready(), timeout=45)
        guild = client.get_guild(guild_id)
        assert guild is not None, f"Bot is not connected to test guild {guild_id}."

        fetched_guild = await client.fetch_guild(guild_id)
        assert fetched_guild.id == guild_id

        registered = await client.tree.fetch_commands(guild=discord.Object(id=guild_id))
        commands_by_name = {command.name: command for command in registered}
        assert "election" in commands_by_name
        assert "settings" in commands_by_name
        assert _contains_option(commands_by_name["election"], "rules")
        assert _contains_option(commands_by_name["election"], "create")

        local_election = ballot_bot.bot.tree.get_command("election")
        assert local_election is not None
        assert local_election.get_command("rules") is not None
        response = MagicMock()
        response.send_message = AsyncMock()
        interaction = MagicMock()
        interaction.guild_id = guild_id
        interaction.response = response
        await ballot_bot.rules.callback(interaction)
        response.send_message.assert_awaited_once()

        channel = await guild.create_text_channel(f"dove-smoke-{uuid.uuid4().hex[:8]}")
        api_message = await channel.send("DOVE integration smoke test")
        messages.append(api_message)
        assert api_message.content == "DOVE integration smoke test"

        election_id = ballot_bot.store.next_id
        creator = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.create.callback(
            creator,
            title="Integration smoke election",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="Current plan, New park",
            open_submissions=True,
        )
        election = ballot_bot.store.get(election_id, guild_id)
        poll_message = await creator.original_response()
        messages.append(poll_message)
        assert election is not None
        assert election.status == "submitting"
        assert "Community garden" not in election.candidates

        proposer = _SmokeInteraction(client, channel, guild_id, 50002)
        await ballot_bot.suggest.callback(
            proposer, election_id, "Community garden", "A shared neighborhood garden."
        )
        await ballot_bot.suggest.callback(proposer, election_id, "Discarded idea")
        duplicate = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.suggest.callback(duplicate, election_id, "community garden")
        assert "already on the ballot" in duplicate.response.messages[-1][0]
        assert [candidate.name for candidate in election.pending_options] == [
            "Community garden",
            "Discarded idea",
        ]
        assert election.candidates == ["Current plan", "New park"]

        await ballot_bot.approve_option.callback(
            _SmokeInteraction(client, channel, guild_id, 50001), election_id, 1
        )
        await ballot_bot.reject_option.callback(
            _SmokeInteraction(client, channel, guild_id, 50001), election_id, 2
        )
        refresh = ballot_bot._refresh_tasks.pop(election_id, None)
        if refresh is not None and not refresh.done():
            refresh.cancel()
            await asyncio.gather(refresh, return_exceptions=True)

        start_interaction = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.start.callback(start_interaction, election_id)
        assert election.status == "open"
        assert election.candidates == ["Current plan", "New park", "Community garden"]
        persisted = Store(database_path).get(election_id, guild_id)
        assert persisted is not None
        assert persisted.status == "open"
        assert persisted.candidates == election.candidates
        poll_message = await channel.fetch_message(poll_message.id)
        candidate_text = "\n".join(
            field.value
            for field in poll_message.embeds[0].fields
            if field.name.startswith("Candidates")
        )
        assert "Community garden" in candidate_text
        assert "Discarded idea" not in candidate_text
        assert poll_message.components

        voter = _SmokeInteraction(client, channel, guild_id, 50004)
        await ballot_bot.VoteButton(election_id).callback(voter)
        selection = voter.response.messages[-1][1]["view"]
        selection.select._values = ["2"]
        await selection.on_select(_SmokeInteraction(client, channel, guild_id, 50004))
        refresh = ballot_bot._refresh_tasks.pop(election_id, None)
        if refresh is not None and not refresh.done():
            refresh.cancel()
            await asyncio.gather(refresh, return_exceptions=True)
        assert election.ballots == {"50004": "Community garden"}

        close_interaction = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.close.callback(close_interaction, election_id)
        assert election.status == "closed"
        assert close_interaction.followup.send.await_count == 1
        final_message = await channel.fetch_message(poll_message.id)
        assert len(final_message.embeds) == 2
        assert "Community garden" in str(final_message.embeds[1].to_dict())
        assert not final_message.components
        assert Store(database_path).get(election_id, guild_id).ballots == election.ballots
    finally:
        try:
            if channel is not None:
                try:
                    for message in messages:
                        await message.delete()
                finally:
                    await channel.delete()
        finally:
            try:
                await client.close()
            finally:
                if gateway is not None:
                    await asyncio.gather(gateway, return_exceptions=True)


def test_discord_command_registration_and_api_smoke(tmp_path):
    token = os.environ.get("TEST_BOT_TOKEN")
    guild_id = os.environ.get("TEST_GUILD_ID")
    if not token or not guild_id:
        pytest.fail("Set TEST_BOT_TOKEN and TEST_GUILD_ID to run Discord integration tests.")
    try:
        parsed_guild_id = int(guild_id)
    except ValueError as exc:
        pytest.fail(f"TEST_GUILD_ID must be numeric: {exc}")

    asyncio.run(
        _run_smoke(token, parsed_guild_id, str(tmp_path / "integration-elections.json"))
    )
