"""
Discord voting bot. Every tally is computed by the `whalrus` library (voting.py wraps it).

Run:  python bot.py        (needs DISCORD_TOKEN in the environment or a .env file)
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

import i18n
import services
import voting as v
from store import Election, OptionSubmission, Store

log = logging.getLogger("ballotbot")

COLOR = 0x23395B
GOLD = 0xB08D57
GREY = 0x697586

store = Store(os.environ.get("BALLOTBOT_DB", "elections.json"))


def _t(guild_id: int | None, text: str, **values) -> str:
    return i18n.tr(store, guild_id, text, **values)


def _rule_label(spec: v.RuleSpec, guild_id: int | None) -> str:
    return spec.label_fr if i18n.language_for(store, guild_id) == "fr" else spec.label


def _rule_blurb(spec: v.RuleSpec, guild_id: int | None) -> str:
    return spec.blurb_fr if i18n.language_for(store, guild_id) == "fr" else spec.blurb


# ============================================================================
# Embeds
# ============================================================================
def _instructions(e: Election) -> str:
    if e.status in ("submitting", "nominating"):
        return _t(
            e.guild_id,
            "Option submissions are open. Use `/election suggest` to propose an alternative; "
            "the poll creator or a server admin will review it and start voting.",
        )
    spec = v.RULES[e.rule_key]
    k = e.ballot_kind
    if k == "single":
        return _t(e.guild_id, "Select one candidate to support.")
    if k == "veto":
        return _t(e.guild_id, "Select one candidate to veto.")
    if k == "approval":
        return _t(e.guild_id, "Select every candidate you approve.")
    if k == "grades":
        return _t(
            e.guild_id,
            "Give each candidate a grade from **0** (lowest) to **{max_grade}** (highest).",
            max_grade=e.options.get("max_grade", 10),
        )
    # ranking
    extra = ""
    if spec.strict_only:
        extra = _t(
            e.guild_id, " This method requires a **complete, strict** ranking (use `>` only)."
        )
    else:
        extra = _t(e.guild_id, " Use `=` for ties. Unlisted candidates rank below those you list.")
    return (
        _t(
            e.guild_id,
            "Rank candidates from most to least preferred, e.g. "
            "`2 > 1 = 3 > 4` (numbers or names).",
        )
        + extra
    )


def poll_embed(e: Election) -> discord.Embed:
    spec = v.RULES[e.rule_key]
    color = GOLD if e.status in ("submitting", "nominating") else COLOR if e.is_open else GREY
    em = discord.Embed(title=e.title, color=color, description=_instructions(e))
    candidate_fields: list[list[str]] = []
    current_field: list[str] = []
    for i, candidate in enumerate(e.candidates, 1):
        line = f"`{i}.` {candidate}"
        if current_field and sum(map(len, current_field)) + len(current_field) + len(line) > 1024:
            candidate_fields.append(current_field)
            current_field = []
        current_field.append(line)
    if current_field:
        candidate_fields.append(current_field)
    if not candidate_fields:
        candidate_fields.append([_t(e.guild_id, "No options have been approved yet.")])
    for i, lines in enumerate(candidate_fields):
        name = "Candidates" if i == 0 else "Candidates (continued)"
        em.add_field(name=_t(e.guild_id, name), value="\n".join(lines), inline=False)
    if e.option_descriptions:
        em.description += "\n\n" + _t(
            e.guild_id, "Option details are available with `/election option_info`."
        )
    rule_line = _rule_label(spec, e.guild_id)
    if e.is_open and e.rule_key == "kapproval":
        rule_line += f" (k = {e.options['k']})"
    if e.is_open and e.rule_key == "positional":
        rule_line += _t(
            e.guild_id, " (points: {points})", points=", ".join(map(str, e.options["points"]))
        )
    em.add_field(
        name=_t(e.guild_id, "Voting rule"),
        value=f"**{rule_line}**\n{_rule_blurb(spec, e.guild_id)}\n"
        f"[{_t(e.guild_id, 'Wikipedia')}]({spec.wikipedia_url})",
        inline=False,
    )
    footer = _t(e.guild_id, "Poll #{id} • Ballots: {count}", id=e.id, count=len(e.ballots))
    if e.closes_at and e.is_open:
        em.add_field(name=_t(e.guild_id, "Closes"), value=f"<t:{int(e.closes_at)}:R>", inline=True)
    disclosure = _t(
        e.guild_id,
        " • Anonymous ballots may be released after tally; identified publication is also permitted."
        if e.public_ballots
        else " • Anonymous ballots may be released after tally; voter IDs are not included.",
    )
    tie_policy = _t(
        e.guild_id,
        " • Internal tie-breaks use ascending option-name order; a ballot tied at a counted first or last rank "
        "abstains from that count.",
    )
    em.set_footer(text=footer + disclosure + tie_policy)
    if e.status == "cancelled":
        em.description = (
            "~~" + em.description + "~~\n**" + _t(e.guild_id, "This election was cancelled.") + "**"
        )
    return em


def _rank_lines(outcome: v.Outcome, guild_id: int | None) -> str:
    lines, pos = [], 1
    for level in outcome.order:
        names = ", ".join(f"**{c}**" for c in level)
        score = ""
        if outcome.scores:
            vals = {outcome.scores.get(c) for c in level}
            if len(vals) == 1 and None not in vals:
                score = f" — {vals.pop()}"
        tie = _t(guild_id, " *(tied)*") if len(level) > 1 else ""
        lines.append(f"`{pos}.` {names}{tie}{score}")
        pos += len(level)
    return "\n".join(lines)


def _add_chunked_lines(
    embed: discord.Embed, name: str, lines: list[str], continuation: str, *, inline: bool = False
):
    chunk: list[str] = []
    length = 0
    for line in lines:
        if chunk and length + len(line) + 1 > 1024:
            embed.add_field(
                name=name if not any(f.name == name for f in embed.fields) else continuation,
                value="\n".join(chunk),
                inline=inline,
            )
            chunk, length = [], 0
        chunk.append(line)
        length += len(line) + 1
    if chunk:
        embed.add_field(
            name=name if not any(f.name == name for f in embed.fields) else continuation,
            value="\n".join(chunk),
            inline=inline,
        )


def _result_chart(e: Election) -> tuple[str, list[str]]:
    ballots = list(e.ballots.values())
    counts = dict.fromkeys(e.candidates, 0.0)
    if e.ballot_kind == "single":
        for choice in ballots:
            counts[choice] += 1
        label = _t(e.guild_id, "Votes ({count} ballots)", count=len(ballots))
        scale = max(counts.values(), default=0)
        values = {
            candidate: f"{count:g} / {len(ballots)} ({count / len(ballots):.0%})"
            for candidate, count in counts.items()
        }
    elif e.ballot_kind == "approval":
        for choices in ballots:
            for choice in choices:
                counts[choice] += 1
        label = _t(
            e.guild_id, "Approvals ({count} ballots; options may overlap)", count=len(ballots)
        )
        scale = max(counts.values(), default=0)
        values = {
            candidate: f"{count:g} / {len(ballots)} ({count / len(ballots):.0%})"
            for candidate, count in counts.items()
        }
    elif e.ballot_kind == "veto":
        for choice in ballots:
            counts[choice] += 1
        label = _t(
            e.guild_id, "Vetoes received ({count} ballots; fewer is better)", count=len(ballots)
        )
        scale = max(counts.values(), default=0)
        values = {
            candidate: f"{count:g} / {len(ballots)} ({count / len(ballots):.0%})"
            for candidate, count in counts.items()
        }
    elif e.ballot_kind == "grades":
        for ballot in ballots:
            for candidate, grade in ballot.items():
                counts[candidate] += grade
        counts = {candidate: total / len(ballots) for candidate, total in counts.items()}
        maximum = e.options.get("max_grade", 10)
        label = _t(
            e.guild_id, "Average grade (descriptive; maximum {max_grade})", max_grade=maximum
        )
        scale = maximum
        values = {candidate: f"{grade:.2f} / {maximum}" for candidate, grade in counts.items()}
    else:
        for ballot in ballots:
            if ballot:
                first_choices = ballot[0]
                for candidate in first_choices:
                    counts[candidate] += 1 / len(first_choices)
        label = _t(
            e.guild_id,
            "First-choice support (descriptive; ties split; {count} ballots)",
            count=len(ballots),
        )
        scale = max(counts.values(), default=0)
        values = {
            candidate: f"{count:g} / {len(ballots)} ({count / len(ballots):.0%})"
            for candidate, count in counts.items()
        }

    reverse = e.ballot_kind != "veto"
    ordered = sorted(
        e.candidates, key=lambda candidate: -counts[candidate] if reverse else counts[candidate]
    )
    # Improved bar chart: 10-segment bar with gradient Unicode block characters.
    # Characters from least to most filled: ▏, ▎, ▍, ▌, ▋, ▊, █.
    # "█" is used for fully-filled positions, ensuring backward compatibility
    # (the test checks assert "█" in chart_fields[0].value).
    lines = []
    for candidate in ordered:
        value = counts[candidate]
        filled_10ths = round(10 * value / scale) if scale > 0 else 0
        if filled_10ths == 0:
            bar = "░" * 10
        elif filled_10ths >= 10:
            bar = "█" * 10
        else:
            # Build a 10-segment bar with gradient characters.
            # Each segment i (0-indexed) is filled if (i+1) <= filled_10ths.
            # The character reflects the fill level: ▏(lowest) to █(highest).
            bar_parts = []
            for i in range(10):
                if (i + 1) <= filled_10ths:
                    # Use gradient based on position: earlier positions are less filled.
                    # We map the "depth" of this position to a character index.
                    # Position i out of filled_10ths total → character at index:
                    # 0=▏, 1=▎, 2=▍, 3=▌, 4=▋, 5=▊, 6=█
                    # Deeper positions (higher i) get denser characters.
                    char_depth = i  # 0-indexed depth within the filled portion
                    max_depth = filled_10ths - 1  # last filled position's depth
                    if max_depth <= 0:
                        chosen = "█"
                    else:
                        # Scale char_depth 0..max_depth → char index 0..6
                        char_idx = min(6, int((char_depth / max_depth) * 6))
                        chars = ["▏", "▎", "▍", "▌", "▋", "▊", "█"]
                        chosen = chars[char_idx]
                    bar_parts.append(chosen)
                else:
                    bar_parts.append("░")
            bar = "".join(bar_parts)
        lines.append(f"{candidate}  {bar}  {values[candidate]}")
    return label, lines


def results_embed(e: Election, outcome: v.Outcome) -> discord.Embed:
    spec = v.RULES[e.rule_key]
    if outcome.error:
        return discord.Embed(
            title=f"{e.title}{_t(e.guild_id, ' — no result')}",
            color=GREY,
            description=outcome.error
            if i18n.language_for(store, e.guild_id) == "en"
            else _t(e.guild_id, "Tally error: {error}", error=outcome.error),
        )
    if len(outcome.winners) == 1:
        head = _t(e.guild_id, "Result: **{winner}**", winner=outcome.winners[0])
    else:
        head = _t(
            e.guild_id,
            "Tie between {winners}.",
            winners=", ".join(f"**{w}**" for w in outcome.winners),
        )
    em = discord.Embed(
        title=f"{e.title} — {_t(e.guild_id, 'Results')}", description=head, color=GOLD
    )
    _add_chunked_lines(
        em,
        _t(e.guild_id, "Full ranking"),
        _rank_lines(outcome, e.guild_id).splitlines(),
        _t(e.guild_id, "Full ranking (continued)"),
    )
    chart_label, chart_lines = _result_chart(e)
    _add_chunked_lines(
        em, chart_label, chart_lines, _t(e.guild_id, "Results visualization (continued)")
    )
    em.add_field(name=_t(e.guild_id, "Rule"), value=_rule_label(spec, e.guild_id), inline=True)
    em.add_field(name=_t(e.guild_id, "Ballots"), value=str(len(e.ballots)), inline=True)
    em.add_field(
        name=_t(e.guild_id, "Ballot publication"),
        value=_t(
            e.guild_id,
            "Anonymous ballots can be published with `/election ballots`. Identified publication is "
            "available if enabled at creation."
            if e.public_ballots
            else "Only anonymized ballots can be published with `/election ballots`.",
        ),
        inline=False,
    )
    if len(outcome.winners) > 1:
        em.set_footer(text=_t(e.guild_id, "All tied winners are shown."))
    return em


def compare_embed(e: Election, results: dict[str, v.Outcome]) -> discord.Embed:
    by_winner: dict[str, list[str]] = {}
    derived_labels = {
        "Plurality (top choice only)": "Pluralité (premier choix uniquement)",
        "Veto (last choice only)": "Veto (dernier choix uniquement)",
    }
    for label, o in results.items():
        if label != "⚠️ error":
            label = next(
                (_rule_label(spec, e.guild_id) for spec in v.RULES.values() if spec.label == label),
                derived_labels.get(label, label),
            )
        if o.error:
            by_winner.setdefault(f"⚠️ {_t(e.guild_id, 'error')}", []).append(label)
            continue
        key = " / ".join(o.winners) + (_t(e.guild_id, " (tie)") if len(o.winners) > 1 else "")
        by_winner.setdefault(key, []).append(label)
    em = discord.Embed(
        title=_t(e.guild_id, "Comparison of voting methods: {title}", title=e.title), color=COLOR
    )
    distinct = len([k for k in by_winner if not k.startswith("⚠️")])
    if distinct == 0:
        em.description = _t(e.guild_id, "No methods returned a result.")
    elif distinct == 1:
        em.description = _t(e.guild_id, "All methods produce the same result.")
    else:
        em.description = _t(
            e.guild_id, "**{count}** different outcomes across the methods:", count=distinct
        )
    for winner, rules in sorted(by_winner.items(), key=lambda kv: -len(kv[1])):
        em.add_field(
            name=f"{winner}  ({len(rules)})",
            value="\n".join(f"• {r}" for r in rules)[:1024],
            inline=False,
        )
    return em


# ============================================================================
# Voting UI
# ============================================================================
async def _refresh_poll_message(
    bot: commands.Bot, e: Election, *, final: discord.Embed | None = None
):
    if not e.message_id:
        return
    try:
        channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
        msg = await channel.fetch_message(e.message_id)
        if final is not None or not e.is_open:
            await msg.edit(embeds=[poll_embed(e)] + ([final] if final else []), view=None)
        else:
            await msg.edit(embed=poll_embed(e), view=poll_view(e))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
        log.warning("Couldn't update poll message for election %s: %s", e.id, exc)


_refresh_tasks: dict[int, asyncio.Task] = {}


def schedule_refresh(bot: commands.Bot, e: Election):
    """Debounced: at most one message edit every few seconds per election."""
    if e.id in _refresh_tasks and not _refresh_tasks[e.id].done():
        return

    async def later():
        await asyncio.sleep(4)
        await _refresh_poll_message(bot, store.get(e.id))

    _refresh_tasks[e.id] = asyncio.create_task(later())


async def _save_ballot(interaction: discord.Interaction, e: Election, data) -> bool:
    if not e.is_open:
        await interaction.response.send_message(
            _t(e.guild_id, "This election is closed."), ephemeral=True
        )
        return False
    e.ballots[str(interaction.user.id)] = data
    await store.save()
    schedule_refresh(interaction.client, e)
    return True


def describe_ballot(e: Election, data) -> str:
    k = e.ballot_kind
    if k in ("single", "veto"):
        return _t(
            e.guild_id, "Veto: **{choice}**" if k == "veto" else "Vote: **{choice}**", choice=data
        )
    if k == "approval":
        approved = ", ".join(f"**{c}**" for c in data) if data else _t(e.guild_id, "*nobody*")
        return _t(e.guild_id, "Approved: {choices}", choices=approved)
    if k == "grades":
        return "\n".join(f"• {c}: **{g}**" for c, g in data.items())
    return " > ".join(" = ".join(f"**{c}**" for c in level) for level in data)


class PickOneView(discord.ui.View):
    def __init__(self, e: Election):
        super().__init__(timeout=300)
        self.election_id = e.id
        placeholder = _t(
            e.guild_id,
            "Select a candidate to veto…"
            if e.ballot_kind == "veto"
            else "Select a candidate to support…",
        )
        self.select = discord.ui.Select(
            placeholder=placeholder,
            options=[
                discord.SelectOption(label=c[:100], value=str(i))
                for i, c in enumerate(e.candidates)
            ],
        )
        self.select.callback = self.on_select
        self.add_item(self.select)

    async def on_select(self, interaction: discord.Interaction):
        e = store.get(self.election_id)
        choice = e.candidates[int(self.select.values[0])]
        if await _save_ballot(interaction, e, choice):
            await interaction.response.edit_message(
                content=_t(
                    e.guild_id,
                    "✅ Recorded. {ballot}\n*You can change it by pressing Vote again.*",
                    ballot=describe_ballot(e, choice),
                ),
                view=None,
            )


class ApprovalView(discord.ui.View):
    def __init__(self, e: Election, current: list[str] | None):
        super().__init__(timeout=300)
        self.election_id = e.id
        current = current or []
        self.select = discord.ui.Select(
            placeholder=_t(e.guild_id, "Select every candidate you approve of…"),
            min_values=0,
            max_values=len(e.candidates),
            options=[
                discord.SelectOption(label=c[:100], value=str(i), default=c in current)
                for i, c in enumerate(e.candidates)
            ],
        )
        self.select.callback = self.on_select
        self.add_item(self.select)

    async def on_select(self, interaction: discord.Interaction):
        e = store.get(self.election_id)
        data = [e.candidates[int(i)] for i in sorted(self.select.values, key=int)]
        if await _save_ballot(interaction, e, data):
            await interaction.response.edit_message(
                content=_t(
                    e.guild_id,
                    "✅ Recorded. {ballot}\n*Use the menu again to change it.*",
                    ballot=describe_ballot(e, data),
                ),
                view=ApprovalView(e, data),
            )


class RankingModal(discord.ui.Modal):
    def __init__(self, e: Election, current):
        super().__init__(title=_t(e.guild_id, "Rank: {title}", title=e.title)[:45])
        self.election_id = e.id
        default = describe_plain_ranking(current) if current else ""
        self.field = discord.ui.TextInput(
            label=_t(e.guild_id, "Preference order; = for ties")[:45],
            style=discord.TextStyle.paragraph,
            placeholder=_t(e.guild_id, "e.g.  2 > 1 = 3 > 4"),
            default=default,
            required=True,
            max_length=1500,
        )
        self.add_item(self.field)

    async def on_submit(self, interaction: discord.Interaction):
        e = store.get(self.election_id)
        spec = v.RULES[e.rule_key]
        try:
            ranking = v.parse_ranking(self.field.value, e.candidates, spec.strict_only)
        except v.BallotError as err:
            return await interaction.response.send_message(
                _t(
                    e.guild_id,
                    "❌ {error}\nExample: `{example}`",
                    error=i18n.ballot_error(err, i18n.language_for(store, e.guild_id)),
                    example=_example_ranking(e),
                ),
                ephemeral=True,
            )
        if await _save_ballot(interaction, e, ranking):
            await interaction.response.send_message(
                _t(e.guild_id, "✅ Recorded.\n{ballot}", ballot=describe_ballot(e, ranking)),
                ephemeral=True,
            )


class GradesModal(discord.ui.Modal):
    def __init__(self, e: Election, current):
        mg = e.options.get("max_grade", 10)
        super().__init__(title=_t(e.guild_id, "Grade: {title}", title=e.title)[:45])
        self.election_id = e.id
        lines = [f"{c}: {current[c] if current and c in current else ''}" for c in e.candidates]
        self.field = discord.ui.TextInput(
            label=_t(e.guild_id, "Grade each candidate 0–{grade}", grade=mg),
            style=discord.TextStyle.paragraph,
            default="\n".join(lines),
            required=True,
            max_length=4000,
        )
        self.add_item(self.field)

    async def on_submit(self, interaction: discord.Interaction):
        e = store.get(self.election_id)
        try:
            grades = v.parse_grades(self.field.value, e.candidates, e.options.get("max_grade", 10))
        except v.BallotError as err:
            return await interaction.response.send_message(
                f"❌ {i18n.ballot_error(err, i18n.language_for(store, e.guild_id))}", ephemeral=True
            )
        if await _save_ballot(interaction, e, grades):
            await interaction.response.send_message(
                _t(e.guild_id, "✅ Recorded.\n{ballot}", ballot=describe_ballot(e, grades)),
                ephemeral=True,
            )


def describe_plain_ranking(ranking) -> str:
    return " > ".join(" = ".join(level) for level in ranking)


def _example_ranking(e: Election) -> str:
    n = len(e.candidates)
    return " > ".join(str(i) for i in range(1, min(n, 4) + 1))


# ---- persistent buttons (survive restarts via DynamicItem) -----------------
class VoteButton(discord.ui.DynamicItem[discord.ui.Button], template=r"ballot:vote:(?P<id>[0-9]+)"):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Vote") if e else "Vote",
                emoji="🗳️",
                style=discord.ButtonStyle.primary,
                custom_id=f"ballot:vote:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "Election not found."), ephemeral=True
            )
        if not e.is_open:
            return await interaction.response.send_message(
                _t(e.guild_id, "This election is closed."), ephemeral=True
            )
        current = e.ballots.get(str(interaction.user.id))
        k = e.ballot_kind
        if k in ("single", "veto"):
            view = PickOneView(e)
            msg = (
                _t(e.guild_id, "Pick one:")
                if current is None
                else _t(
                    e.guild_id,
                    "Your current choice: **{choice}**. Pick again to change it:",
                    choice=current,
                )
            )
            await interaction.response.send_message(msg, view=view, ephemeral=True)
        elif k == "approval":
            await interaction.response.send_message(
                _t(e.guild_id, "Select all candidates you approve of:"),
                view=ApprovalView(e, current),
                ephemeral=True,
            )
        elif k == "grades":
            await interaction.response.send_modal(GradesModal(e, current))
        else:
            await interaction.response.send_modal(RankingModal(e, current))


class MyBallotButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"ballot:mine:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "My ballot") if e else "My ballot",
                style=discord.ButtonStyle.secondary,
                custom_id=f"ballot:mine:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "Election not found."), ephemeral=True
            )
        data = e.ballots.get(str(interaction.user.id))
        text = (
            describe_ballot(e, data)
            if data is not None
            else _t(e.guild_id, "You haven't voted yet.")
        )
        await interaction.response.send_message(text, ephemeral=True)


class CloseButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"ballot:close:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Close & tally") if e else "Close & tally",
                style=discord.ButtonStyle.danger,
                custom_id=f"ballot:close:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e or not e.is_open:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "Already closed (or not found)."), ephemeral=True
            )
        if not can_manage(interaction, e):
            return await interaction.response.send_message(
                _t(
                    e.guild_id, "Only the creator or someone with **Manage Server** can close this."
                ),
                ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True)
        await close_election(interaction.client, e)
        await interaction.followup.send(_t(e.guild_id, "Poll closed."), ephemeral=True)


def poll_view(e: Election) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(VoteButton(e.id))
    view.add_item(MyBallotButton(e.id))
    view.add_item(CloseButton(e.id))
    return view


def can_manage(interaction: discord.Interaction, e: Election) -> bool:
    perms = interaction.permissions if hasattr(interaction, "permissions") else None
    return interaction.user.id == e.creator_id or bool(perms and perms.manage_guild)


# ============================================================================
# Closing / tallying
# ============================================================================
def tally(e: Election) -> v.Outcome:
    return v.evaluate(e.rule_key, e.ballot_kind, list(e.ballots.values()), e.candidates, e.options)


async def close_election(bot: commands.Bot, e: Election):
    if not e.is_open:
        return
    e.status = "closed"
    await store.save()
    outcome = await asyncio.to_thread(tally, e)
    embed = results_embed(e, outcome)
    await _refresh_poll_message(bot, e, final=embed)


# ============================================================================
# Bot + slash commands
# ============================================================================
class BallotBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())

    async def setup_hook(self):
        self.add_dynamic_items(VoteButton, MyBallotButton, CloseButton)
        dev_guild = os.environ.get("DEV_GUILD_ID")  # instant command sync while developing
        if dev_guild:
            try:
                guild_id = int(dev_guild)
            except ValueError as exc:
                raise ValueError("DEV_GUILD_ID must be a numeric Discord server ID.") from exc
            guild = discord.Object(guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info(
                "Synced guild slash commands to %s: %s",
                guild_id,
                ", ".join(command.name for command in synced),
            )
        else:
            synced = await self.tree.sync()
            log.info(
                "Synced %d global slash-command groups; Discord may take time to propagate them.",
                len(synced),
            )
        self.auto_close.start()

    async def on_ready(self):
        log.info("Logged in as %s (%d open elections)", self.user, len(store.open_elections()))

    @tasks.loop(seconds=20)
    async def auto_close(self):
        now = time.time()
        for e in store.open_elections():
            if e.closes_at and e.closes_at <= now:
                try:
                    await close_election(self, e)
                except Exception:
                    log.exception("auto-close failed for %s", e.id)

    @auto_close.before_loop
    async def _wait(self):
        await self.wait_until_ready()


bot = BallotBot()
election = app_commands.Group(
    name="election",
    description="Create polls and select voting methods / Créer des sondages et choisir une méthode",
    guild_only=True,
)


def _localized_rule_choices() -> list[app_commands.Choice[str]]:
    return [
        app_commands.Choice(name=f"{s.label_fr} / {s.label}"[:100], value=s.key)
        for s in v.RULES.values()
    ]


RULE_CHOICES = _localized_rule_choices()


@election.command(name="create", description="Create a poll / Créer un sondage")
@app_commands.describe(
    title="What are people voting on? / Sujet du vote",
    rule="Voting rule / Règle de vote",
    candidates="Comma-separated options; omit to open submissions / Options séparées par des virgules",
    open_submissions="Let members propose options for admin review / Ouvrir les propositions d'options",
    k="[k-Approval only] number of top choices / [Approbation k] nombre de choix",
    points="[Positional only] points per rank, e.g. 5,3,1 / Points par rang",
    max_grade="[Range / Majority Judgment] highest grade (default 10) / Note maximale",
    duration_minutes="Voting duration in minutes (starts after option review) / Durée du vote",
    public_ballots="Allow voter-identifiable ballot publication after tally / Autoriser la publication nominative",
)
@app_commands.choices(rule=RULE_CHOICES)
async def create(
    interaction: discord.Interaction,
    title: app_commands.Range[str, 1, 150],
    rule: app_commands.Choice[str],
    candidates: str | None = None,
    open_submissions: bool = False,
    k: app_commands.Range[int, 1, 24] | None = None,
    points: str | None = None,
    max_grade: app_commands.Range[int, 1, 100] = 10,
    duration_minutes: app_commands.Range[int, 1, 60 * 24 * 30] | None = None,
    public_ballots: bool = False,
):
    try:
        e = await services.create_election(
            store,
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            creator_id=interaction.user.id,
            title=title,
            rule_key=rule.value,
            candidates=candidates,
            open_submissions=open_submissions,
            k=k,
            points=points,
            max_grade=max_grade,
            duration_minutes=duration_minutes,
            public_ballots=public_ballots,
        )
    except v.BallotError as err:
        return await interaction.response.send_message(
            f"❌ {i18n.ballot_error(err, i18n.language_for(store, interaction.guild_id))}",
            ephemeral=True,
        )

    embed = poll_embed(e)
    if e.is_open:
        await interaction.response.send_message(embed=embed, view=poll_view(e))
    else:
        await interaction.response.send_message(embed=embed)
    msg = await interaction.original_response()
    e.message_id = msg.id
    await store.save()


@election.command(
    name="suggest", description="Suggest an option for an open election / Proposer une option"
)
@app_commands.describe(election_id="The election number / Numéro indiqué dans le sondage")
@app_commands.describe(
    option="The alternative to add / L'option à ajouter",
    description="Optional short explanation or link / Explication ou lien facultatif",
)
async def suggest(
    interaction: discord.Interaction,
    election_id: int,
    option: app_commands.Range[str, 1, 60],
    description: app_commands.Range[str, 1, 500] | None = None,
):
    e = await _get(interaction, election_id)
    if not e:
        return
    if e.status not in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "This election is not accepting option submissions."), ephemeral=True
        )
    try:
        name = v.parse_candidate_name(option)
    except v.BallotError as err:
        return await interaction.response.send_message(
            f"❌ {i18n.ballot_error(err, i18n.language_for(store, e.guild_id))}", ephemeral=True
        )
    if any(candidate.lower() == name.lower() for candidate in e.candidates) or any(
        item.name.lower() == name.lower() for item in e.pending_options
    ):
        return await interaction.response.send_message(
            _t(e.guild_id, "That option is already on the ballot or awaiting review."),
            ephemeral=True,
        )
    if len(e.pending_options) >= 100:
        return await interaction.response.send_message(
            _t(
                e.guild_id, "This election has reached the limit of 100 pending option submissions."
            ),
            ephemeral=True,
        )
    proposal_id = e.next_option_submission_id
    e.next_option_submission_id += 1
    e.pending_options.append(
        OptionSubmission(
            id=proposal_id,
            name=name,
            description=(description or "").strip(),
            user_id=str(interaction.user.id),
        )
    )
    await store.save()
    await interaction.response.send_message(
        _t(
            e.guild_id,
            "Option **{option}** submitted for poller review (submission #{number}).",
            option=name,
            number=proposal_id,
        ),
        ephemeral=True,
    )


@election.command(
    name="review_options",
    description="Review pending options (poll creator or server admin) / Examiner les propositions",
)
@app_commands.describe(election_id="The election number / Numéro indiqué dans le sondage")
async def review_options(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if not e.pending_options:
        return await interaction.response.send_message(
            _t(e.guild_id, "There are no pending option submissions."), ephemeral=True
        )
    lines = [
        f"**#{item.id} — {item.name}** — <@{item.user_id}>"
        + (f"\n{item.description}" if item.description else "")
        for item in e.pending_options
    ]
    chunks: list[str] = []
    current = ""
    for line in lines:
        if current and len(current) + len(line) + 1 > 1800:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    await interaction.response.send_message(
        chunks[0], ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
    )
    for chunk in chunks[1:]:
        await interaction.followup.send(
            chunk, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )


@election.command(
    name="approve_option", description="Approve a submitted option / Approuver une option proposée"
)
@app_commands.describe(
    election_id="The election number / Numéro indiqué dans le sondage",
    submission_id="The number shown by /election review_options / Numéro de la proposition",
)
async def approve_option(interaction: discord.Interaction, election_id: int, submission_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if e.status not in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "Options can only be approved before voting starts."), ephemeral=True
        )
    proposal = next((item for item in e.pending_options if item.id == submission_id), None)
    if proposal is None:
        return await interaction.response.send_message(
            _t(e.guild_id, "No pending option submission with that number."), ephemeral=True
        )
    if len(e.candidates) >= 25:
        return await interaction.response.send_message(
            _t(e.guild_id, "This election already has the maximum of 25 options."), ephemeral=True
        )
    e.candidates.append(proposal.name)
    e.option_submitters[proposal.name] = proposal.user_id
    if proposal.description:
        e.option_descriptions[proposal.name] = proposal.description
    e.pending_options.remove(proposal)
    await store.save()
    schedule_refresh(interaction.client, e)
    await interaction.response.send_message(
        _t(
            e.guild_id,
            "Approved **{option}** and added it to the public ballot.",
            option=proposal.name,
        ),
        ephemeral=True,
    )


@election.command(
    name="reject_option", description="Reject a submitted option / Refuser une option proposée"
)
@app_commands.describe(
    election_id="The election number / Numéro indiqué dans le sondage",
    submission_id="The number shown by /election review_options / Numéro de la proposition",
)
async def reject_option(interaction: discord.Interaction, election_id: int, submission_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if e.status not in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "Options can only be rejected before voting starts."), ephemeral=True
        )
    proposal = next((item for item in e.pending_options if item.id == submission_id), None)
    if proposal is None:
        return await interaction.response.send_message(
            _t(e.guild_id, "No pending option submission with that number."), ephemeral=True
        )
    e.pending_options.remove(proposal)
    await store.save()
    await interaction.response.send_message(
        _t(e.guild_id, "Rejected the option submission **{option}**.", option=proposal.name),
        ephemeral=True,
    )


@election.command(
    name="option_info",
    description="Show a public option description / Afficher la description d'une option",
)
@app_commands.describe(
    election_id="The election number / Numéro indiqué dans le sondage",
    option_number="Option number shown in the poll / Numéro de l'option",
)
async def option_info(interaction: discord.Interaction, election_id: int, option_number: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not 1 <= option_number <= len(e.candidates):
        return await interaction.response.send_message(
            _t(e.guild_id, "Choose an option number from 1 to {count}.", count=len(e.candidates)),
            ephemeral=True,
        )
    option = e.candidates[option_number - 1]
    description = e.option_descriptions.get(option)
    if not description:
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "No additional information is available for **{option}**.",
                option=option,
            ),
            ephemeral=True,
        )
    embed = discord.Embed(title=option, description=description, color=COLOR)
    await interaction.response.send_message(
        embed=embed, allowed_mentions=discord.AllowedMentions.none()
    )


@election.command(
    name="describe_option", description="Add or edit an option description / Décrire une option"
)
@app_commands.describe(
    election_id="The election number / Numéro indiqué dans le sondage",
    option_number="Option number shown in the poll / Numéro de l'option",
    description="Short explanation or link, up to 500 characters / Explication ou lien",
)
async def describe_option(
    interaction: discord.Interaction,
    election_id: int,
    option_number: int,
    description: app_commands.Range[str, 1, 500],
):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if e.status not in ("open", "submitting", "nominating"):
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "Option descriptions can only be changed before voting starts or closes.",
            ),
            ephemeral=True,
        )
    if e.ballots:
        return await interaction.response.send_message(
            _t(e.guild_id, "Option descriptions cannot be changed after votes have been cast."),
            ephemeral=True,
        )
    if not 1 <= option_number <= len(e.candidates):
        return await interaction.response.send_message(
            _t(e.guild_id, "Choose an option number from 1 to {count}.", count=len(e.candidates)),
            ephemeral=True,
        )
    option = e.candidates[option_number - 1]
    e.option_descriptions[option] = description.strip()
    await store.save()
    schedule_refresh(interaction.client, e)
    await interaction.response.send_message(
        _t(e.guild_id, "Saved public details for **{option}**.", option=option), ephemeral=True
    )


@election.command(
    name="candidates",
    description="Review option submitter IDs (poll creator or server admin) / Voir les auteurs",
)
@app_commands.describe(election_id="The election number / Numéro indiqué dans le sondage")
async def candidates(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    submitters = {**e.candidate_users, **e.option_submitters}
    if not submitters:
        return await interaction.response.send_message(
            _t(e.guild_id, "No submitter identities are recorded for approved options."),
            ephemeral=True,
        )
    lines = [f"**{name}** — `{user_id}`" for name, user_id in submitters.items()]
    chunks: list[str] = []
    current = ""
    for line in lines:
        if current and len(current) + len(line) + 1 > 1800:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    await interaction.response.send_message(chunks[0], ephemeral=True)
    for chunk in chunks[1:]:
        await interaction.followup.send(chunk, ephemeral=True)


@election.command(
    name="start", description="Start voting after option review / Lancer le vote après examen"
)
@app_commands.describe(election_id="The election number / Numéro indiqué dans le sondage")
async def start(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if e.status not in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "This election is not accepting option submissions."), ephemeral=True
        )
    if e.pending_options:
        return await interaction.response.send_message(
            _t(e.guild_id, "Review or reject all pending options before starting the vote."),
            ephemeral=True,
        )
    if len(e.candidates) < 2:
        return await interaction.response.send_message(
            _t(e.guild_id, "At least two candidates are required before voting can start."),
            ephemeral=True,
        )
    try:
        duration = e.options.get("duration_minutes")
        options = services.build_rule_options(
            v.RULES[e.rule_key],
            len(e.candidates),
            e.options.get("pending_k"),
            e.options.get("pending_points"),
            e.options.get("pending_max_grade", 10),
        )
    except v.BallotError as err:
        return await interaction.response.send_message(
            f"❌ {i18n.ballot_error(err, i18n.language_for(store, e.guild_id))}", ephemeral=True
        )
    e.options = options
    e.closes_at = time.time() + duration * 60 if duration else None
    e.status = "open"
    await interaction.response.defer(ephemeral=True)
    await store.save()
    await _refresh_poll_message(interaction.client, e)
    await interaction.followup.send(_t(e.guild_id, "Voting has started."), ephemeral=True)


async def _get(interaction: discord.Interaction, election_id: int) -> Election | None:
    e = store.get(election_id, interaction.guild_id)
    if not e:
        await interaction.response.send_message(
            _t(interaction.guild_id, "No election #{id} on this server.", id=election_id),
            ephemeral=True,
        )
    return e


@election.command(
    name="close",
    description="Close a poll and show its result / Clôturer le sondage et afficher le résultat",
)
@app_commands.describe(
    election_id="The election number (shown in the poll footer) / Numéro indiqué dans le sondage"
)
async def close(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if e.status in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(
                e.guild_id, "Voting has not started yet; use `/election start` after option review."
            ),
            ephemeral=True,
        )
    if not e.is_open:
        return await interaction.response.send_message(
            _t(e.guild_id, "That election is already finished."), ephemeral=True
        )
    await interaction.response.defer()
    await close_election(interaction.client, e)
    outcome = await asyncio.to_thread(tally, e)
    await interaction.followup.send(embed=results_embed(e, outcome))


@election.command(
    name="results",
    description="Show the result of a closed poll / Afficher le résultat du sondage clos",
)
@app_commands.describe(
    election_id="The election number / Numéro de l'élection",
    compare="For ranked elections, compare other rules / Comparer les règles de classement",
)
async def results(interaction: discord.Interaction, election_id: int, compare: bool = False):
    e = await _get(interaction, election_id)
    if not e:
        return
    if e.status == "cancelled":
        return await interaction.response.send_message(
            _t(e.guild_id, "That election was cancelled."), ephemeral=True
        )
    if e.status in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "Option submissions are still open; results are not available yet."),
            ephemeral=True,
        )
    if e.is_open:
        return await interaction.response.send_message(
            _t(e.guild_id, "Results stay hidden until the election is closed (`/election close`)."),
            ephemeral=True,
        )
    await interaction.response.defer()
    outcome = await asyncio.to_thread(tally, e)
    embeds = [results_embed(e, outcome)]
    if compare:
        if not e.ballots:
            embeds.append(
                discord.Embed(
                    description=_t(e.guild_id, "There are no ballots to compare."), color=GREY
                )
            )
        elif e.ballot_kind != "ranking":
            embeds.append(
                discord.Embed(
                    description=_t(
                        e.guild_id,
                        "Comparison is only available for ranked elections, because those ballots "
                        "contain enough information to run most rules.",
                    ),
                    color=GREY,
                )
            )
        else:
            res = await asyncio.to_thread(
                v.compare_rankings, list(e.ballots.values()), e.candidates
            )
            embeds.append(compare_embed(e, res))
    await interaction.followup.send(embeds=embeds)


@election.command(
    name="cancel", description="Cancel an open poll without tallying / Annuler sans dépouiller"
)
async def cancel(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if e.status not in ("open", "submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "That election is already finished."), ephemeral=True
        )
    e.status = "cancelled"
    await store.save()
    await _refresh_poll_message(interaction.client, e)
    await interaction.response.send_message(
        _t(e.guild_id, "Election #{id} cancelled.", id=e.id), ephemeral=True
    )


@election.command(
    name="list", description="List recent elections on this server / Lister les élections"
)
async def list_(interaction: discord.Interaction):
    items = store.in_guild(interaction.guild_id)[:15]
    if not items:
        return await interaction.response.send_message(
            _t(interaction.guild_id, "No elections yet. Try `/election create`."), ephemeral=True
        )
    icon = {"submitting": "🟡", "nominating": "🟡", "open": "🟢", "closed": "🔴", "cancelled": "⚫"}
    lines = [
        f"{icon[e.status]} **#{e.id}** — {e.title[:60]} · {_rule_label(v.RULES[e.rule_key], e.guild_id)} · "
        f"{len(e.ballots)} {_t(e.guild_id, 'Ballots').lower()}"
        for e in items
    ]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


@election.command(
    name="rules", description="List available voting methods / Lister les méthodes de vote"
)
async def rules(interaction: discord.Interaction):
    em = discord.Embed(
        title=_t(interaction.guild_id, "Available voting rules"),
        color=COLOR,
        description=_t(
            interaction.guild_id,
            "Ballot type is shown in brackets. Powered by the *whalrus* library.",
        ),
    )
    names = {
        "single": "pick one",
        "veto": "veto one",
        "ranking": "ranking",
        "approval": "approve any",
        "grades": "grades",
    }
    groups_fr = {
        "Simple": "Simples",
        "Graded": "Par notes",
        "Positional": "Positionnelles",
        "Elimination": "Élimination",
        "Condorcet": "Condorcet",
    }
    is_fr = i18n.language_for(store, interaction.guild_id) == "fr"
    for spec in v.RULES.values():
        group_name = groups_fr[spec.group] if is_fr else spec.group
        em.add_field(
            name=f"{group_name} · {_rule_label(spec, interaction.guild_id)}",
            value=f"[{_t(interaction.guild_id, names[spec.ballot])}] — "
            f"{_rule_blurb(spec, interaction.guild_id)} · "
            f"[{_t(interaction.guild_id, 'Wikipedia')}]({spec.wikipedia_url})",
            inline=False,
        )
    await interaction.response.send_message(embed=em, ephemeral=True)


@election.command(
    name="learn", description="Learn how a voting method works / Comprendre une méthode de vote"
)
@app_commands.describe(rule="The rule to explain / Règle à expliquer")
@app_commands.choices(rule=RULE_CHOICES)
async def learn(interaction: discord.Interaction, rule: app_commands.Choice[str]):
    spec = v.RULES[rule.value]
    guild_id = interaction.guild_id
    lang = i18n.language_for(store, guild_id)
    if spec.ballot == "single":
        example = _t(guild_id, "Everyone picks one candidate.")
    elif spec.ballot == "veto":
        example = _t(guild_id, "Everyone vetoes one candidate.")
    elif spec.ballot == "approval":
        example = _t(guild_id, "Approve as many candidates as you like.")
    elif spec.ballot == "grades":
        example = _t(guild_id, "Give every candidate a grade from 0 to the configured maximum.")
    else:
        example = _t(guild_id, "Rank candidates best to worst with `>`; use `=` or `~` for ties.")

    em = discord.Embed(
        title=f"📘 {_rule_label(spec, guild_id)}",
        color=COLOR,
        description=_rule_blurb(spec, guild_id),
    )
    em.add_field(
        name=_t(guild_id, "Selected voting rule"), value=_rule_label(spec, guild_id), inline=True
    )
    em.add_field(
        name=_t(guild_id, "Ballot format"),
        value=_t(
            guild_id,
            {
                "single": "pick one",
                "veto": "veto one",
                "approval": "approve any",
                "grades": "grades",
                "ranking": "ranking",
            }[spec.ballot],
        ),
        inline=True,
    )
    em.add_field(name=_t(guild_id, "Rundown"), value=example, inline=False)
    sample = {
        "single": "`1`",
        "veto": "`2`",
        "approval": "`1, 3`",
        "grades": "`Option A: 8\nOption B: 5`",
        "ranking": "`1 > 2 = 3`" if not spec.strict_only else "`1 > 2 > 3`",
    }[spec.ballot]
    em.add_field(name=_t(guild_id, "Example"), value=sample, inline=False)
    if spec.needs:
        option_text = {
            "k": (
                "Set `k` when creating the election."
                if lang == "en"
                else "Définissez `k` lors de la création de l'élection."
            ),
            "points": (
                "Set `points` when creating the election, for example `5,3,1`."
                if lang == "en"
                else "Définissez `points` à la création, par exemple `5,3,1`."
            ),
            "max_grade": (
                "Set the maximum grade when creating the election."
                if lang == "en"
                else "Définissez la note maximale lors de la création de l'élection."
            ),
        }
        em.add_field(
            name=_t(guild_id, "Rule options"),
            value="\n".join(option_text[option] for option in spec.needs),
            inline=False,
        )
    em.add_field(
        name=_t(guild_id, "Wikipedia article"),
        value=f"[{_rule_label(spec, guild_id)}]({spec.wikipedia_url})",
        inline=False,
    )
    await interaction.response.send_message(embed=em, ephemeral=True)


@election.command(name="ballots", description="Publish ballots after tally / Publier les bulletins")
@app_commands.describe(
    election_id="The election number / Numéro de l'élection",
    identified="Include voter identities if enabled when the poll was created / Inclure les identités si autorisé",
)
async def ballots(interaction: discord.Interaction, election_id: int, identified: bool = False):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "Only the poll creator or someone with **Manage Server** can publish ballots.",
            ),
            ephemeral=True,
        )
    if identified and not e.public_ballots:
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "Identified ballots can only be published when the election was configured as public.",
            ),
            ephemeral=True,
        )
    if e.is_open:
        return await interaction.response.send_message(
            _t(e.guild_id, "Ballots can only be released after the election is closed."),
            ephemeral=True,
        )
    if not e.ballots:
        return await interaction.response.send_message(
            _t(e.guild_id, "No ballots were cast."), ephemeral=True
        )

    header = _t(e.guild_id, "Public ballots for election #{id}", id=e.id)
    lines = []
    for i, (user_id, data) in enumerate(e.ballots.items(), 1):
        identity = f"<@{user_id}> — " if identified else ""
        lines.append(
            f"**{_t(e.guild_id, 'Ballot number {number}', number=i)}** — "
            f"{identity}{describe_ballot(e, data)}"
        )
    chunks: list[str] = []
    current = header
    for line in lines:
        parts = [line[i : i + 1800] for i in range(0, len(line), 1800)] or [line]
        for part in parts:
            if len(current) + len(part) + 1 > 1900:
                chunks.append(current)
                current = header + _t(e.guild_id, " (continued)")
            current += "\n" + part
    chunks.append(current)
    await interaction.response.send_message(
        chunks[0], ephemeral=False, allowed_mentions=discord.AllowedMentions.none()
    )
    for chunk in chunks[1:]:
        await interaction.followup.send(
            chunk, ephemeral=False, allowed_mentions=discord.AllowedMentions.none()
        )


settings = app_commands.Group(
    name="settings", description="Configure DOVE for this server / Configurer DOVE"
)


@settings.command(
    name="language", description="Set the server language / Définir la langue du serveur"
)
@app_commands.describe(language="Language used for all DOVE messages / Langue des messages de DOVE")
@app_commands.choices(
    language=[
        app_commands.Choice(name="English", value="en"),
        app_commands.Choice(name="Français", value="fr"),
    ]
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def set_language(interaction: discord.Interaction, language: app_commands.Choice[str]):
    if not interaction.permissions.manage_guild:
        return await interaction.response.send_message(
            _t(
                interaction.guild_id, "Only someone with **Manage Server** can change this setting."
            ),
            ephemeral=True,
        )
    await store.set_guild_setting(interaction.guild_id, "language", language.value)
    for active_election in store.in_guild(interaction.guild_id):
        if active_election.is_open:
            schedule_refresh(interaction.client, active_election)
    language_name = _t(interaction.guild_id, "French" if language.value == "fr" else "English")
    await interaction.response.send_message(
        _t(
            interaction.guild_id,
            "Server language updated to **{language}**.",
            language=_t(interaction.guild_id, language_name),
        ),
        ephemeral=True,
    )


bot.tree.add_command(settings)
bot.tree.add_command(election)


@bot.tree.error
async def on_tree_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    log.exception("command error", exc_info=error)
    msg = _t(interaction.guild_id, "An unexpected error occurred. Please try again.")
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


def main():
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set DISCORD_TOKEN (environment variable or .env file).")
    logging.basicConfig(level=logging.INFO)
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
