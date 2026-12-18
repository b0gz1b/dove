import asyncio
import os
import uuid
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest


pytestmark = pytest.mark.integration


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
    gateway = asyncio.create_task(client.start(token))
    channel = None
    message = None
    try:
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
        message = await channel.send("DOVE integration smoke test")
        assert message.content == "DOVE integration smoke test"
    finally:
        try:
            if channel is not None:
                try:
                    if message is not None:
                        await message.delete()
                finally:
                    await channel.delete()
        finally:
            try:
                await client.close()
            finally:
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
