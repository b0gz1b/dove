"""Live tests of the commands that change, export or erase a poll's data."""

import asyncio
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import closing

import discord
import pytest

from store import Store
from test_discord_smoke import _login_with_fresh_bot, _member, _SmokeInteraction


pytestmark = pytest.mark.integration

ADMIN = 70001
CREATOR = 70002
OUTSIDER = 70003


def _ids_in(data, *user_ids):
    """Return which IDs appear in exported data, as text, as numbers or inside a mention."""
    # The lookbehind skips the decimals of timestamps.
    return set(re.findall(rf"(?<![\w.])(?:{'|'.join(map(str, user_ids))})(?!\w)", json.dumps(data)))


class _Live:
    """The bot connected to a temporary channel, with shortcuts to use it as any member."""

    def __init__(self, ballot_bot, client, channel, guild_id, database_path):
        self.bot = ballot_bot
        self.client = client
        self.channel = channel
        self.guild_id = guild_id
        self.database_path = database_path

    def by(self, user_id, *, manage_guild=False):
        return _SmokeInteraction(
            self.client, self.channel, self.guild_id, user_id, manage_guild=manage_guild
        )

    async def run(self, command, user_id, *args, manage_guild=False, **kwargs):
        """Run a command and return its interaction."""
        interaction = self.by(user_id, manage_guild=manage_guild)
        await command.callback(interaction, *args, **kwargs)
        return interaction

    async def reply(self, command, user_id, *args, **kwargs):
        """Run a command and return the text of its private answer."""
        interaction = await self.run(command, user_id, *args, **kwargs)
        content, options = (interaction.followup_messages or interaction.response.messages)[-1]
        assert options["ephemeral"] is True
        return content

    async def file(self, command, user_id, *args, **kwargs):
        """Run a command, check that Discord takes its files, and return the data of the first."""
        interaction = await self.run(command, user_id, *args, **kwargs)
        _, options = (interaction.followup_messages or interaction.response.messages)[-1]
        assert options["ephemeral"] is True
        files = options["files"] if "files" in options else [options["file"]]
        contents = []
        for file in files:
            contents.append(file.fp.read())
            file.reset()
        message = await self.channel.send(files=files)
        assert [(a.filename, a.size) for a in message.attachments] == [
            (file.filename, len(content)) for file, content in zip(files, contents)
        ]
        return json.loads(contents[0])

    async def confirm(self, interaction):
        """Press the button of a confirmation, as the same person, and return the new text."""
        _, options = interaction.response.messages[-1]
        assert options["ephemeral"] is True
        click = self.by(
            interaction.user.id, manage_guild=interaction.permissions.manage_guild
        )
        await options["view"].children[0].callback(click)
        assert click.response.edits[-1]["view"] is None
        return click.response.edits[-1]["content"]

    async def create(self, title, *, creator=CREATOR, candidates="Oak, Pine", **options):
        poll_id = self.bot.store.next_id
        await self.run(
            self.bot.create,
            creator,
            title=title,
            rule=self.bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates=candidates,
            **options,
        )
        poll = self.bot.store.get(poll_id, self.guild_id)
        assert poll.message_id is not None
        return poll

    async def vote(self, poll, user_id, option, *, giver=None):
        voter = self.by(user_id)
        await self.bot.VoteButton(poll.id).callback(voter)
        if voter.followup_messages:  # a proxy holder first chooses which ballot to cast
            menu = voter.followup_messages[-1][1]["view"]
            menu.select._values = ["self" if giver is None else str(giver)]
            voter = self.by(user_id)
            await menu.on_select(voter)
        menu = voter.response.messages[-1][1]["view"]
        menu.select._values = [str(poll.candidates.index(option))]
        await menu.on_select(self.by(user_id))
        # The delayed update of the poll message would only add requests.
        await self.bot._cancel_refresh(poll)

    async def close(self, poll):
        await self.run(self.bot.close, poll.creator_id, poll.id)
        assert poll.status == "closed"
        assert poll.pending_results_page is None

    def saved(self, poll):
        """Return the poll as a restarted bot would load it."""
        return Store(self.database_path).get(poll.id)

    def rows(self, poll):
        """Return the poll's raw rows in the database: its metadata and its ballots."""
        with closing(sqlite3.connect(self.database_path)) as connection:
            return (
                connection.execute(
                    "SELECT metadata FROM elections WHERE id = ?", (poll.id,)
                ).fetchall(),
                connection.execute(
                    "SELECT user_id, ballot FROM ballots WHERE election_id = ? ORDER BY user_id",
                    (poll.id,),
                ).fetchall(),
            )

    async def message(self, poll):
        return await self.channel.fetch_message(poll.message_id)

    async def results_messages(self, poll):
        title = f"{discord.utils.escape_markdown(poll.title)}: Results"
        return [
            message
            async for message in self.channel.history(limit=100)
            if message.embeds and message.embeds[0].title == title
        ]


async def _check_delete(live):
    poll = await live.create("Poll to delete")
    other = await live.create("Poll to keep")
    for item in (poll, other):
        await live.vote(item, 71001, "Oak")
        await live.vote(item, 71002, "Pine")

    assert "Close or cancel this poll" in await live.reply(live.bot.delete, CREATOR, poll.id)
    await live.close(poll)
    await live.close(other)
    assert "Only the poll creator" in await live.reply(live.bot.delete, OUTSIDER, poll.id)

    kept = live.rows(other)
    before = live.rows(poll)
    assert len(before[0]) == 1 and len(before[1]) == 2
    asked = await live.run(live.bot.delete, CREATOR, poll.id)
    assert "**Poll to delete**" in asked.response.messages[-1][0]
    assert live.rows(poll) == before, "nothing may be deleted before the confirmation"

    assert await live.confirm(asked) == "Poll deleted."
    assert live.bot.store.get(poll.id) is None
    assert live.rows(poll) == ([], [])
    assert "There is no poll" in await live.reply(live.bot.results, CREATOR, poll.id)
    # Its number isn't given to another poll, even after a restart.
    assert Store(live.database_path).next_id > other.id > poll.id

    # The other poll and the messages already posted stay.
    assert live.bot.store.get(other.id) is other
    assert live.rows(other) == kept
    assert (await live.message(poll)).embeds[0].title == "Poll to delete"
    assert len(await live.results_messages(poll)) == 1


async def _check_privacy(live):
    member, giver, voter = 72001, 72002, 72003
    member_id = str(member)
    finished = await live.create("Finished poll", public_ballots=True)
    own = await live.create("Member's own poll", creator=member)
    running = await live.create("Running poll")
    await live.run(live.bot.proxy, giver, finished.id, _member(member))
    await live.vote(finished, member, "Oak")
    await live.vote(finished, member, "Pine", giver=giver)
    await live.vote(finished, voter, "Oak")
    await live.vote(running, member, "Pine")
    await live.close(finished)
    await live.close(own)
    await live.run(live.bot.ballots, CREATOR, finished.id, identified=True)
    published = live.client._smoke_messages[-1]
    assert f"<@{member}>" in published.content

    # The export has all the member's data, and nobody else's identity.
    data = await live.file(live.bot.privacy_export, member)
    assert data["user_id"] == member_id
    polls = {item["poll"]: item for item in data["polls"]}
    assert polls.keys() == {finished.id, own.id, running.id}
    assert polls[finished.id]["ballot"] == "Oak"
    assert polls[finished.id]["proxies_received"] == 1
    assert polls[own.id]["created_this_poll"] is True
    assert polls[running.id]["ballot"] == "Pine"
    assert _ids_in(data, member, giver, voter, CREATOR) == {member_id}
    given = await live.file(live.bot.privacy_export, giver)
    assert [item["ballot_cast_by_proxy"] for item in given["polls"]] == ["Pine"]

    untouched = live.rows(running)
    before = {poll.id: live.rows(poll) for poll in (finished, own)}
    scores = live.bot.tally(finished).scores
    asked = await live.run(live.bot.privacy_erase, member)
    assert "This can't be undone" in asked.response.messages[-1][0]
    assert {poll.id: live.rows(poll) for poll in (finished, own)} == before

    assert await live.confirm(asked) == "Your data was erased from 2 finished polls."
    for poll in (finished, own):
        metadata, ballots = live.rows(poll)
        assert f'"{member_id}"' not in metadata[0][0]
        assert member_id not in {user_id for user_id, _ in ballots}
    assert live.saved(own).creator_id == 0

    # The ballots still count, and the other members' data doesn't change.
    saved = live.saved(finished)
    alias = saved.procurations[str(giver)]
    assert alias.startswith("erased-")
    assert saved.ballots == {alias: "Oak", str(voter): "Oak"}
    assert saved.proxy_ballots == {alias: {str(giver): "Pine"}}
    assert saved.creator_id == CREATOR
    assert live.bot.tally(saved).scores == live.bot.tally(finished).scores == scores

    # The running poll and the messages already posted stay.
    assert live.rows(running) == untouched
    assert (await live.channel.fetch_message(published.id)).content == published.content
    data = await live.file(live.bot.privacy_export, member)
    assert [item["poll"] for item in data["polls"]] == [running.id]
    assert "Only the poll creator" in await live.reply(live.bot.delete, member, own.id)


async def _check_retention(live):
    day = 86400
    old = await live.create("Old closed poll")
    old_cancelled = await live.create("Old cancelled poll")
    recent = await live.create("Recent closed poll")
    running = await live.create("Old running poll")
    for poll in (old, old_cancelled, recent, running):
        await live.vote(poll, 73001, "Oak")
    await live.close(old)
    await live.close(recent)
    await live.confirm(await live.run(live.bot.cancel, CREATOR, old_cancelled.id))
    now = time.time()
    old.closed_at = old_cancelled.closed_at = now - 31 * day
    recent.closed_at = now - 29 * day
    running.created_at = now - 365 * day
    elsewhere = await live.bot.store.create(
        guild_id=live.guild_id + 1,
        channel_id=1,
        creator_id=CREATOR,
        title="Old poll of another server",
        rule_key="plurality",
        ballot_kind="single",
        candidates=["Oak", "Pine"],
        ballots={"73001": "Oak"},
        status="closed",
        closed_at=now - 365 * day,
    )
    await live.bot.store.save()

    everything = {poll_id: live.rows(poll) for poll_id, poll in live.bot.store.elections.items()}
    denied = await live.reply(live.bot.set_retention, OUTSIDER, 30)
    assert "Manage Server" in denied
    asked = await live.run(live.bot.set_retention, ADMIN, 30, manage_guild=True)
    assert "right away: 2." in asked.response.messages[-1][0]
    # Without the confirmation, the bot's regular check deletes nothing.
    await live.client.auto_close()
    assert {
        poll_id: live.rows(poll) for poll_id, poll in live.bot.store.elections.items()
    } == everything

    assert "30 days" in await live.confirm(asked)
    assert Store(live.database_path).guild_setting(live.guild_id, "retention_days") == 30
    await live.client.auto_close()
    for poll in (old, old_cancelled):
        assert live.bot.store.get(poll.id) is None
        assert live.rows(poll) == ([], [])
        assert (await live.message(poll)).embeds[0].title == poll.title
        del everything[poll.id]
    assert {recent.id, running.id, elsewhere.id} <= everything.keys()
    assert {
        poll_id: live.rows(poll) for poll_id, poll in live.bot.store.elections.items()
    } == everything

    # Turned off again, it keeps polls however old they are.
    kept = await live.reply(live.bot.set_retention, ADMIN, 0, manage_guild=True)
    assert kept == "Finished polls are now kept."
    recent.closed_at = now - 365 * day
    await live.client.auto_close()
    assert live.bot.store.get(recent.id) is recent


async def _check_cancel(live):
    collecting = await live.create("Collecting options", open_submissions=True)
    await live.run(live.bot.suggest, 74001, collecting.id, "Birch")
    suggestion_id = collecting.pending_options[0].message_id
    await live.channel.fetch_message(suggestion_id)
    poll = await live.create("Poll to cancel", public_ballots=True)
    await live.vote(poll, 74001, "Oak")

    assert "Only the poll creator" in await live.reply(live.bot.cancel, OUTSIDER, poll.id)
    asked = await live.run(live.bot.cancel, CREATOR, poll.id)
    assert "**Poll to cancel**" in asked.response.messages[-1][0]
    assert live.saved(poll).status == "open"
    assert await live.confirm(asked) == "Poll cancelled."
    await live.confirm(await live.run(live.bot.cancel, CREATOR, collecting.id))

    for item in (poll, collecting):
        assert live.saved(item).status == "cancelled"
        message = await live.message(item)
        assert "This poll was cancelled." in message.embeds[0].description
        assert not message.components
        assert await live.results_messages(item) == []
    with pytest.raises(discord.NotFound):
        await live.channel.fetch_message(suggestion_id)
    assert live.saved(collecting).pending_options == []

    # Its ballots stay until it is deleted, but nobody can vote or see them.
    assert live.saved(poll).ballots == {"74001": "Oak"}
    late = live.by(74002)
    await live.bot.VoteButton(poll.id).callback(late)
    assert late.response.messages[-1][0] == "This poll was cancelled."
    assert await live.reply(live.bot.export, CREATOR, poll.id) == "This poll was cancelled."
    assert await live.reply(live.bot.cancel, CREATOR, poll.id) == "This poll was cancelled."


async def _check_edit(live):
    poll = await live.create("First title", manual_start=True)
    assert "Only the poll creator" in await live.reply(
        live.bot.edit, OUTSIDER, poll.id, title="Hijacked"
    )
    assert "reminder" in await live.reply(live.bot.edit, CREATOR, poll.id, reminder_minutes=10)
    assert live.saved(poll).title == "First title"
    assert live.saved(poll).reminder_minutes is None

    updated = await live.reply(
        live.bot.edit,
        CREATOR,
        poll.id,
        title="Second title",
        duration_minutes=60,
        start_at="2099-01-01T00:00+00:00",
        reminder_minutes=10,
    )
    assert updated == "Poll updated."
    saved = live.saved(poll)
    assert (saved.title, saved.status, saved.reminder_minutes) == ("Second title", "scheduled", 10)
    embed = (await live.message(poll)).embeds[0]
    assert embed.title == "Second title"
    starts = next(field.value for field in embed.fields if field.name == "Starts")
    assert f"<t:{int(saved.starts_at)}:F>" in starts

    await live.run(live.bot.start, CREATOR, poll.id)
    await live.vote(poll, 75001, "Oak")
    assert "Once voting is open" in await live.reply(
        live.bot.edit, CREATOR, poll.id, title="Third title"
    )
    before = time.time()
    await live.reply(live.bot.edit, CREATOR, poll.id, duration_minutes=120)
    saved = live.saved(poll)
    assert before + 7200 <= saved.closes_at <= time.time() + 7200
    assert saved.ballots == {"75001": "Oak"}
    embed = (await live.message(poll)).embeds[0]
    assert embed.title == "Second title"
    closes = next(field.value for field in embed.fields if field.name == "Closes")
    assert closes == f"<t:{int(saved.closes_at)}:R>"

    await live.reply(live.bot.edit, CREATOR, poll.id, duration_minutes=0)
    saved = live.saved(poll)
    assert saved.closes_at is None and saved.reminder_minutes is None
    embed = (await live.message(poll)).embeds[0]
    assert "Closes" not in {field.name for field in embed.fields}


async def _check_export(live):
    voters = {"76001": "Oak", "76002": "Oak", "76003": "Pine"}
    private = await live.create("Export without names")
    public = await live.create("Export with names", public_ballots=True)
    for voter, option in voters.items():
        await live.vote(private, int(voter), option)
        await live.vote(public, int(voter), option)
    assert "once the poll is closed" in await live.reply(live.bot.export, CREATOR, private.id)
    await live.close(private)
    await live.close(public)
    assert "Only the poll creator" in await live.reply(live.bot.export, OUTSIDER, private.id)
    assert "doesn't allow publishing names" in await live.reply(
        live.bot.export, CREATOR, private.id, identified=True
    )

    data = await live.file(live.bot.export, CREATOR, private.id)
    assert data["poll"]["title"] == "Export without names"
    assert data["results"]["winners"] == ["Oak"]
    assert all(ballot.keys() == {"ballot"} for ballot in data["ballots"])
    assert sorted(ballot["ballot"] for ballot in data["ballots"]) == ["Oak", "Oak", "Pine"]
    assert not _ids_in(data, CREATOR, *voters)
    # Without `identified`, a poll that allows names doesn't show them either.
    data = await live.file(live.bot.export, CREATOR, public.id)
    assert not _ids_in(data, CREATOR, *voters)
    data = await live.file(live.bot.export, CREATOR, public.id, identified=True)
    assert {item["voter_id"]: item["ballot"] for item in data["ballots"]} == voters


async def _check_decline_proxy(live):
    giver, holder = 77001, 77002
    poll = await live.create("Proxy to decline")
    await live.run(live.bot.proxy, giver, poll.id, _member(holder))
    await live.vote(poll, holder, "Pine", giver=giver)
    assert live.saved(poll).proxy_ballots == {str(holder): {str(giver): "Pine"}}
    await live.bot._refresh_poll_message(live.client, poll)
    assert "Ballots: 1" in (await live.message(poll)).embeds[0].footer.text
    assert "no longer have this person's proxy" in await live.reply(
        live.bot.decline_proxy, OUTSIDER, poll.id, _member(giver)
    )

    declined = await live.reply(live.bot.decline_proxy, holder, poll.id, _member(giver))
    assert "You declined this proxy" in declined
    # Discord refuses direct messages to test users, who don't exist.
    assert f"<@{giver}> could not be told" in declined
    saved = live.saved(poll)
    assert saved.procurations == {} and saved.proxy_ballots == {}
    assert saved.proxy_declines == {str(holder): [str(giver)]}
    assert saved.proxy_revocations == {}
    # The poll message stops counting the ballot cast by proxy.
    await live.bot._refresh_tasks[poll.id]
    assert "Ballots: 0" in (await live.message(poll)).embeds[0].footer.text

    assert "declined your proxy" in await live.reply(
        live.bot.proxy, giver, poll.id, _member(holder)
    )
    assert "again in this poll" in await live.reply(
        live.bot.decline_proxy, holder, poll.id, _member(giver), undo=True
    )
    await live.run(live.bot.proxy, giver, poll.id, _member(holder))
    assert live.saved(poll).procurations == {str(giver): str(holder)}


async def _run_checks(token, guild_id, database_path):
    ballot_bot, client = await _login_with_fresh_bot(token, database_path)
    client._smoke_messages = []
    gateway = None
    channel = None
    try:
        gateway = asyncio.create_task(client.connect(reconnect=False))
        await asyncio.wait_for(client.wait_until_ready(), timeout=45)
        guild = client.get_guild(guild_id)
        assert guild is not None, f"Bot is not connected to test guild {guild_id}."
        channel = await guild.create_text_channel(f"dove-data-{uuid.uuid4().hex[:8]}")
        live = _Live(ballot_bot, client, channel, guild_id, database_path)
        # The commands that can't be undone come first.
        for check in (
            _check_delete,
            _check_privacy,
            _check_retention,
            _check_cancel,
            _check_edit,
            _check_export,
            _check_decline_proxy,
        ):
            await check(live)
    finally:
        try:
            refresh_tasks = list(ballot_bot._refresh_tasks.values())
            ballot_bot._refresh_tasks.clear()
            for refresh in refresh_tasks:
                refresh.cancel()
            await asyncio.gather(*refresh_tasks, return_exceptions=True)
            if channel is not None:
                await channel.delete()  # with all its messages
        finally:
            try:
                await client.close()
            finally:
                if gateway is not None:
                    await asyncio.gather(gateway, return_exceptions=True)


def test_discord_data_commands(tmp_path, monkeypatch):
    token = os.environ.get("TEST_BOT_TOKEN")
    guild_id = os.environ.get("TEST_GUILD_ID")
    if not token or not guild_id:
        pytest.fail("Set TEST_BOT_TOKEN and TEST_GUILD_ID to run Discord integration tests.")
    if not guild_id.isdecimal():
        pytest.fail("TEST_GUILD_ID must be numeric.")
    database_path = str(tmp_path / "data-commands.db")
    monkeypatch.setenv("BALLOTBOT_DB", database_path)
    monkeypatch.setenv("DEV_GUILD_ID", guild_id)
    asyncio.run(_run_checks(token, int(guild_id), database_path))
