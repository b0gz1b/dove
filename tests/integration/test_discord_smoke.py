import asyncio
import importlib
import os
import sys
import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from store import Store


pytestmark = pytest.mark.integration


async def _ranking_form(voter):
    """Return the form behind "Type it instead" in the ranking menu that `voter` just opened."""
    await voter.response.messages[-1][1]["view"].on_type(voter)
    return voter.response.modals[-1]


class _SmokeResponse:
    def __init__(self, client, channel):
        self.client = client
        self.channel = channel
        self.messages = []
        self.edits = []
        self.modals = []
        self.original_message = None
        self.deferred = None

    def is_done(self):
        return bool(self.messages or self.edits or self.modals or self.deferred is not None)

    async def send_message(self, content=None, **kwargs):
        self.messages.append((content, kwargs))
        if not kwargs.get("ephemeral", False):
            message = await self._send_to_channel(content, kwargs)
            if kwargs.get("embed") is not None or kwargs.get("embeds"):
                self.original_message = message
            return SimpleNamespace(message_id=message.id)

    async def defer(self, **kwargs):
        self.deferred = kwargs

    async def edit_message(self, **kwargs):
        self.edits.append(kwargs)

    async def send_modal(self, modal):
        self.modals.append(modal)

    async def _send_to_channel(self, content, kwargs):
        message = await self.channel.send(
            content=content,
            **{key: value for key, value in kwargs.items() if key != "ephemeral"},
        )
        self.client._smoke_messages.append(message)
        return message


class _SmokeInteraction:
    def __init__(self, client, channel, guild_id, user_id, *, manage_guild=False):
        self.client = client
        self.channel_id = channel.id
        self.guild_id = guild_id
        self.user = SimpleNamespace(id=user_id, display_name=f"Test user {user_id}")
        self.permissions = SimpleNamespace(
            manage_guild=manage_guild, read_message_history=True
        )
        self.app_permissions = discord.Permissions.all()
        self.channel = channel
        self.response = _SmokeResponse(client, channel)
        self.followup_messages = []
        # Mock guild with get_member for proxy validation (bot.py uses interaction.guild.get_member)
        self.guild = SimpleNamespace(
            id=guild_id,
            get_member=lambda uid: SimpleNamespace(
                id=uid, display_name=f"Test user {uid}", bot=False
            ),
            get_channel_or_thread=client.get_channel,
        )

        async def send_followup(content=None, **kwargs):
            self.followup_messages.append((content, kwargs))
            if not kwargs.get("ephemeral", False):
                return await self.response._send_to_channel(content, kwargs)
            return SimpleNamespace(id=0, edit=AsyncMock())  # private: not sent to Discord

        self.followup = SimpleNamespace(
            send=AsyncMock(side_effect=send_followup), edit_message=AsyncMock()
        )

    async def edit_original_response(self, **kwargs):
        self.response.edits.append(kwargs)

    async def original_response(self):
        assert self.response.original_message is not None
        return self.response.original_message


def _member(user_id):
    member = MagicMock(spec=discord.Member)
    member.id = user_id
    member.display_name = f"Test user {user_id}"
    member.bot = False
    member._roles = []
    member.is_timed_out.return_value = False
    return member


async def _login_with_fresh_bot(token, database_path):
    """Create a new bot and login session for every retry attempt."""
    for attempt in range(3):
        if "bot" in sys.modules:
            ballot_bot = importlib.reload(sys.modules["bot"])
        else:
            ballot_bot = importlib.import_module("bot")
        ballot_bot.store = Store(database_path)
        client = ballot_bot.bot
        try:
            await client.login(token=token)
            return ballot_bot, client
        except (
            RuntimeError,
            discord.HTTPException,
            discord.ConnectionClosed,
            asyncio.TimeoutError,
        ) as exc:
            await client.close()
            if attempt < 2:
                delay = 2.0 * (2**attempt)
                print(f"Attempt {attempt + 1} failed: {exc}. Retrying in {delay}s...")
                await asyncio.sleep(delay)
            else:
                raise


async def _run_smoke(token, guild_id, database_path):
    os.environ["BALLOTBOT_DB"] = database_path
    os.environ["DEV_GUILD_ID"] = str(guild_id)
    ballot_bot, client = await _login_with_fresh_bot(token, database_path)
    client._smoke_messages = []
    gateway = None
    channel = None
    messages = []
    try:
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
        for menu in ("Copy this poll", "Turn into a DOVE poll"):
            assert commands_by_name[menu].type is discord.AppCommandType.message
        election_commands = {option.name for option in commands_by_name["election"].options}
        assert election_commands == {
            command.name for command in ballot_bot.election.commands
        }
        assert {option.name for option in commands_by_name["settings"].options} == {
            command.name for command in ballot_bot.settings.commands
        }
        assert {option.name for option in commands_by_name["privacy"].options} == {
            command.name for command in ballot_bot.privacy.commands
        }
        assert {option.name for option in commands_by_name["method"].options} == {
            command.name for command in ballot_bot.method.commands
        }

        local_election = ballot_bot.bot.tree.get_command("election")
        assert local_election is not None
        assert local_election.get_command("rules") is not None

        channel = await guild.create_text_channel(f"dove-smoke-{uuid.uuid4().hex[:8]}")
        api_message = await channel.send("DOVE integration smoke test")
        messages.append(api_message)
        assert api_message.content == "DOVE integration smoke test"

        rules_interaction = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.rules.callback(rules_interaction)
        rules_embed = rules_interaction.response.messages[-1][1]["embed"]
        assert len(rules_embed.fields) == len(ballot_bot.v.RULES)

        learn_interaction = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.learn.callback(
            learn_interaction,
            ballot_bot.app_commands.Choice(name="Borda", value="borda"),
        )
        learn_embed = learn_interaction.response.messages[-1][1]["embed"]
        assert "Borda" in learn_embed.title
        assert any(field.name == "Example" for field in learn_embed.fields)

        denied_settings = _SmokeInteraction(client, channel, guild_id, 50002)
        await ballot_bot.set_language.callback(
            denied_settings, ballot_bot.app_commands.Choice(name="Français", value="fr")
        )
        assert "Manage Server" in denied_settings.response.messages[-1][0]
        admin_settings = _SmokeInteraction(client, channel, guild_id, 50001, manage_guild=True)
        await ballot_bot.set_language.callback(
            admin_settings, ballot_bot.app_commands.Choice(name="Français", value="fr")
        )
        assert ballot_bot.store.guild_setting(guild_id, "language") == "fr"
        french_rules = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.rules.callback(french_rules)
        assert french_rules.response.messages[-1][1]["embed"].title != rules_embed.title
        await ballot_bot.set_language.callback(
            admin_settings, ballot_bot.app_commands.Choice(name="English", value="en")
        )
        assert ballot_bot.store.guild_setting(guild_id, "language") == "en"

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

        list_interaction = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.list_.callback(list_interaction)
        assert f"#{election_id}" in list_interaction.response.messages[-1][0]

        await ballot_bot.describe_option.callback(
            creator, election_id, 1, "The existing neighborhood plan."
        )
        refresh = ballot_bot._refresh_tasks.pop(election_id, None)
        if refresh is not None and not refresh.done():
            refresh.cancel()
            await asyncio.gather(refresh, return_exceptions=True)
        option_info = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.option_info.callback(option_info, election_id, 1)
        assert option_info.response.original_message.embeds[0].description == (
            "The existing neighborhood plan."
        )

        proposer = _SmokeInteraction(client, channel, guild_id, 50002)
        await ballot_bot.suggest.callback(
            proposer, election_id, "Community garden", "A shared neighborhood garden."
        )
        messages.append(await channel.fetch_message(election.pending_options[-1].message_id))
        await ballot_bot.suggest.callback(proposer, election_id, "Discarded idea")
        messages.append(await channel.fetch_message(election.pending_options[-1].message_id))
        duplicate = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.suggest.callback(duplicate, election_id, "community garden")
        assert "already in the poll" in duplicate.followup_messages[-1][0]
        assert [candidate.name for candidate in election.pending_options] == [
            "Community garden",
            "Discarded idea",
        ]
        assert election.candidates == ["Current plan", "New park"]

        public_review = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.review_options.callback(public_review, election_id)
        review_text = public_review.response.messages[-1][0]
        assert "A member" in review_text
        assert "<@50002>" not in review_text
        creator_review = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.review_options.callback(creator_review, election_id)
        assert "<@50002>" in creator_review.response.messages[-1][0]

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

        recap = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.option_recap.callback(recap, election_id)
        recap_text = recap.response.messages[-1][0]
        assert "Community garden" in recap_text and "Discarded idea" in recap_text
        assert "Approved" in recap_text and "Rejected" in recap_text
        assert "<@50002>" not in recap_text
        candidates = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.candidates.callback(candidates, election_id)
        assert "Community garden" in candidates.response.messages[-1][0]
        assert "50002" in candidates.response.messages[-1][0]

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
            if field.name.startswith("Options")
        )
        assert "Community garden" in candidate_text
        assert "Discarded idea" not in candidate_text
        assert poll_message.components

        option_info = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.option_info.callback(option_info, election_id, 3)
        assert option_info.response.original_message.embeds[0].description == (
            "A shared neighborhood garden."
        )
        hidden_results = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.results.callback(hidden_results, election_id)
        assert "when the poll closes" in hidden_results.response.messages[-1][0]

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

        my_ballot = _SmokeInteraction(client, channel, guild_id, 50004)
        await ballot_bot.MyBallotButton(election_id).callback(my_ballot)
        assert "Community garden" in my_ballot.response.messages[-1][0]
        await ballot_bot.proxy.callback(
            _SmokeInteraction(client, channel, guild_id, 50005), election_id, _member(50004)
        )
        delegated = _SmokeInteraction(client, channel, guild_id, 50005)
        await ballot_bot.MyBallotButton(election_id).callback(delegated)
        assert "haven't voted yet" in delegated.response.messages[-1][0]
        denied_proxies = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.proxies.callback(denied_proxies, election_id)
        assert "Only the poll creator" in denied_proxies.response.messages[-1][0]
        proxies = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.proxies.callback(proxies, election_id)
        assert "<@50005>" in proxies.response.messages[-1][0]

        close_interaction = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.close.callback(close_interaction, election_id)
        assert election.status == "closed"
        assert close_interaction.followup.send.await_count == 1
        assert close_interaction.followup_messages[-1][1]["ephemeral"] is True
        final_message = await channel.fetch_message(poll_message.id)
        assert len(final_message.embeds) == 1
        assert [b.custom_id for row in final_message.components for b in row.children] == [
            f"ballot:mine:{election_id}"
        ]
        assert Store(database_path).get(election_id, guild_id).ballots == election.ballots

        compared = _SmokeInteraction(client, channel, guild_id, 50003)
        await ballot_bot.results.callback(compared, election_id, compare=True)
        assert len(compared.followup_messages) == 2
        assert "Only polls with ranked ballots" in compared.followup_messages[-1][1]["embed"].description

        identified_denied = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.ballots.callback(identified_denied, election_id, identified=True)
        assert "doesn't allow publishing names" in identified_denied.response.messages[-1][0]
        anonymous_ballots = _SmokeInteraction(client, channel, guild_id, 50001)
        await ballot_bot.ballots.callback(anonymous_ballots, election_id)
        published = client._smoke_messages[-1]
        assert "Community garden" in published.content
        assert "<@50004>" not in published.content

        ballot_modes = [
            ("veto", "veto", "Vote against"),
            ("approval", "approval", "Pick every"),
            ("range", "grades", "Grade each"),
            ("borda", "ranking", "Best to worst"),
        ]
        for index, (rule_key, ballot_kind, prompt) in enumerate(ballot_modes):
            mode_election_id = ballot_bot.store.next_id
            mode_creator = _SmokeInteraction(client, channel, guild_id, 51000 + index)
            await ballot_bot.create.callback(
                mode_creator,
                title=f"Smoke {rule_key} ballot",
                rule=ballot_bot.app_commands.Choice(name=rule_key, value=rule_key),
                candidates="Red, Green, Blue",
                open_submissions=False,
                k=None,
                points=None,
                max_grade=None,
                duration_minutes=None,
                public_ballots=True,
                dummy=False,
            )
            mode_election = ballot_bot.store.get(mode_election_id, guild_id)
            assert mode_election is not None
            assert mode_election.ballot_kind == ballot_kind
            mode_poll = await mode_creator.original_response()
            messages.append(mode_poll)

            mode_voter_id = 52000 + index
            mode_voter = _SmokeInteraction(client, channel, guild_id, mode_voter_id)
            await ballot_bot.VoteButton(mode_election_id).callback(mode_voter)
            if ballot_kind in ("single", "veto"):
                selection = mode_voter.response.messages[-1][1]["view"]
                assert prompt.lower() in selection.select.placeholder.lower()
                selection.select._values = ["0"]
                await selection.on_select(
                    _SmokeInteraction(client, channel, guild_id, mode_voter_id)
                )
            elif ballot_kind == "approval":
                selection = mode_voter.response.messages[-1][1]["view"]
                assert prompt.lower() in selection.select.placeholder.lower()
                selection.select._values = ["0", "2"]
                await selection.on_select(
                    _SmokeInteraction(client, channel, guild_id, mode_voter_id)
                )
            else:
                modal = (
                    mode_voter.response.modals[-1]
                    if ballot_kind == "grades"
                    else await _ranking_form(mode_voter)
                )
                assert prompt.lower() in modal.field.label.lower()
                modal.field._value = (
                    "Red: 8\nGreen: 5\nBlue: 2" if ballot_kind == "grades" else "1 > 2 > 3"
                )
                await modal.on_submit(_SmokeInteraction(client, channel, guild_id, mode_voter_id))
            refresh = ballot_bot._refresh_tasks.pop(mode_election_id, None)
            if refresh is not None and not refresh.done():
                refresh.cancel()
                await asyncio.gather(refresh, return_exceptions=True)
            assert str(mode_voter_id) in mode_election.ballots

            mode_close = _SmokeInteraction(client, channel, guild_id, 51000 + index)
            await ballot_bot.close.callback(mode_close, mode_election_id)
            assert mode_election.status == "closed"
            mode_final = await channel.fetch_message(mode_poll.id)
            assert len(mode_final.embeds) == 1
            assert [b.custom_id for row in mode_final.components for b in row.children] == [
                f"ballot:mine:{mode_election_id}"
            ]
            result_messages = [
                message
                async for message in channel.history(limit=100)
                if message.id != mode_poll.id
                and message.embeds
                and message.embeds[0].title == f"{discord.utils.escape_markdown(mode_election.title)}: Results"
            ]
            assert len(result_messages) == 1
            assert len(result_messages[0].embeds) == 1
            identified = _SmokeInteraction(client, channel, guild_id, 51000 + index)
            await ballot_bot.ballots.callback(identified, mode_election_id, identified=True)
            assert f"<@{mode_voter_id}>" in client._smoke_messages[-1].content

            if ballot_kind == "approval":
                asked = _SmokeInteraction(client, channel, guild_id, 51000 + index)
                await ballot_bot.results.callback(asked, mode_election_id)
                shown = await channel.fetch_message(client._smoke_messages[-1].id)
                pair_button = f"results:pair:{mode_election_id}"
                for message, expected in ((result_messages[0], False), (shown, True)):
                    ids = [b.custom_id for row in message.components for b in row.children]
                    assert (pair_button in ids) is expected
                await ballot_bot.PairButton(mode_election_id).callback(asked)
                _, pair_answer = asked.followup_messages[-1]
                assert pair_answer["ephemeral"] is True
                assert "**1 of 1**" in pair_answer["embed"].description

            if ballot_kind == "ranking":
                comparison = _SmokeInteraction(client, channel, guild_id, 53000 + index)
                await ballot_bot.results.callback(comparison, mode_election_id, compare=True)
                assert len(comparison.followup_messages) == 2
                assert "Comparison of voting methods" in (
                    comparison.followup_messages[-1][1]["embed"].title
                )

        native = discord.Poll(question="Smoke native poll", duration=timedelta(hours=1))
        native.add_answer(text="Tea: green, hot", emoji="\N{TEACUP WITHOUT HANDLE}")
        native.add_answer(text="Coffee")
        native_message = await channel.send(poll=native)
        messages.append(native_message)
        converter = _SmokeInteraction(client, channel, guild_id, 56001)
        converter.permissions = discord.Permissions.all()
        await ballot_bot.convert_poll.callback(
            converter, await channel.fetch_message(native_message.id)
        )
        form = converter.response.modals[-1]
        assert form.title_field.default == "Smoke native poll"
        assert form.field.default == "Tea: green, hot\nCoffee"
        form.title_field._value, form.field._value = form.title_field.default, form.field.default
        form.method._values = ["approval"]
        converted_id = ballot_bot.store.next_id
        submitted = _SmokeInteraction(client, channel, guild_id, 56001)
        submitted.permissions = discord.Permissions.all()
        await form.on_submit(submitted)
        converted = ballot_bot.store.get(converted_id, guild_id)
        assert (converted.rule_key, converted.status) == ("approval", "open")
        assert converted.candidates == ["Tea: green, hot", "Coffee"]
        messages.append(await submitted.original_response())

        two_round_id = ballot_bot.store.next_id
        two_round_creator = _SmokeInteraction(client, channel, guild_id, 55001)
        await ballot_bot.create.callback(
            two_round_creator,
            title="Smoke two-round election",
            rule=ballot_bot.app_commands.Choice(name="Two-round system", value="two_round"),
            candidates="Alpha, Beta, Gamma",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=True,
            dummy=False,
        )
        two_round_election = ballot_bot.store.get(two_round_id, guild_id)
        assert two_round_election is not None
        two_round_poll = await two_round_creator.original_response()
        messages.append(two_round_poll)
        # No first-round tie: a random draw would pick the finalists.
        rankings = [
            "Alpha > Beta > Gamma",
            "Alpha > Beta > Gamma",
            "Alpha > Beta > Gamma",
            "Alpha > Beta > Gamma",
            "Beta > Gamma > Alpha",
            "Beta > Gamma > Alpha",
            "Beta > Gamma > Alpha",
            "Gamma > Beta > Alpha",
            "Gamma > Beta > Alpha",
        ]
        for index, ranking in enumerate(rankings):
            voter_id = 55100 + index
            voter = _SmokeInteraction(client, channel, guild_id, voter_id)
            await ballot_bot.VoteButton(two_round_id).callback(voter)
            modal = await _ranking_form(voter)
            modal.field._value = ranking
            await modal.on_submit(_SmokeInteraction(client, channel, guild_id, voter_id))
            refresh = ballot_bot._refresh_tasks.pop(two_round_id, None)
            if refresh is not None and not refresh.done():
                refresh.cancel()
                await asyncio.gather(refresh, return_exceptions=True)
        assert len(two_round_election.ballots) == 9

        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 55001), two_round_id
        )
        two_round_final = await channel.fetch_message(two_round_poll.id)
        assert len(two_round_final.embeds) == 1
        two_round_results = [
            message
            async for message in channel.history(limit=100)
            if message.id != two_round_poll.id
            and message.embeds
            and message.embeds[0].title == f"{discord.utils.escape_markdown(two_round_election.title)}: Results"
        ]
        assert len(two_round_results) == 1
        assert len(two_round_results[0].embeds) == 1
        round_fields = {field.name: field.value for field in two_round_results[0].embeds[0].fields}
        assert round_fields["Round 1: first choices"] == (
            "`1.` **Alpha** — 4 votes\n`2.` **Beta** — 3 votes\n`3.` **Gamma** — 2 votes"
        )
        assert round_fields["Round 2: runoff between the top two"] == (
            "`1.` **Beta** — 5 votes\n`2.` **Alpha** — 4 votes"
        )
        result_interaction = _SmokeInteraction(client, channel, guild_id, 55002)
        await ballot_bot.results.callback(result_interaction, two_round_id)
        result_embed = result_interaction.followup_messages[-1][1]["embed"]
        assert any(field.name.startswith("Round 2") for field in result_embed.fields)
        assert "Beta" in result_embed.description

        dummy_id = ballot_bot.store.next_id
        dummy_creator = _SmokeInteraction(client, channel, guild_id, 54001)
        await ballot_bot.create.callback(
            dummy_creator,
            title="Smoke repeat ballots",
            rule=ballot_bot.app_commands.Choice(name="Plurality", value="plurality"),
            candidates="Oak, Pine",
            open_submissions=False,
            k=None,
            points=None,
            max_grade=None,
            duration_minutes=None,
            public_ballots=False,
            dummy=True,
        )
        dummy_election = ballot_bot.store.get(dummy_id, guild_id)
        assert dummy_election is not None and dummy_election.dummy
        dummy_poll = await dummy_creator.original_response()
        messages.append(dummy_poll)
        for choice in ("0", "1"):
            dummy_voter = _SmokeInteraction(client, channel, guild_id, 54002)
            await ballot_bot.VoteButton(dummy_id).callback(dummy_voter)
            selection = dummy_voter.response.messages[-1][1]["view"]
            selection.select._values = [choice]
            await selection.on_select(_SmokeInteraction(client, channel, guild_id, 54002))
            refresh = ballot_bot._refresh_tasks.pop(dummy_id, None)
            if refresh is not None and not refresh.done():
                refresh.cancel()
                await asyncio.gather(refresh, return_exceptions=True)
        assert dummy_election.ballots == {"54002": ["Oak", "Pine"]}
        assert Store(database_path).get(dummy_id, guild_id).ballots == dummy_election.ballots
        await ballot_bot.close.callback(
            _SmokeInteraction(client, channel, guild_id, 54001), dummy_id
        )
        dummy_results = await channel.fetch_message(dummy_poll.id)
        assert len(dummy_results.embeds) == 1
        assert "Ballots: 2" in dummy_results.embeds[0].footer.text
        dummy_result_messages = [
            message
            async for message in channel.history(limit=100)
            if message.id != dummy_poll.id
            and message.embeds
            and message.embeds[0].title == f"{discord.utils.escape_markdown(dummy_election.title)}: Results"
        ]
        assert len(dummy_result_messages) == 1
        ballot_count = next(
            field.value
            for field in dummy_result_messages[0].embeds[0].fields
            if field.name == "Ballots"
        )
        assert ballot_count == "2"
    finally:
        try:
            refresh_tasks = list(ballot_bot._refresh_tasks.values())
            ballot_bot._refresh_tasks.clear()
            for refresh in refresh_tasks:
                if not refresh.done():
                    refresh.cancel()
            await asyncio.gather(*refresh_tasks, return_exceptions=True)
            if channel is not None:
                try:
                    tracked = {message.id: message for message in messages}
                    tracked.update({message.id: message for message in client._smoke_messages})
                    for message in tracked.values():
                        try:
                            await message.delete()
                        except discord.NotFound:
                            pass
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

    asyncio.run(_run_smoke(token, parsed_guild_id, str(tmp_path / "integration-elections.json")))
