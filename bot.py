"""
Discord voting bot. Every tally is computed by the `whalrus` library (voting.py wraps it).

Run:  python bot.py        (needs DISCORD_TOKEN in the environment or a .env file)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import json
import os
import secrets
import signal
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
_option_approval_locks: dict[int, asyncio.Lock] = {}
_close_locks: dict[int, asyncio.Lock] = {}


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
    if e.status == "scheduled":
        return _t(
            e.guild_id,
            "Voting is scheduled to start automatically at the displayed time. "
            "The creator or a server admin can also start it early with `/election start`.",
        )
    if e.status == "draft":
        return _t(
            e.guild_id,
            "Voting has not started. The creator or a server admin can start it with "
            "`/election start`.",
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
    color = (
        GOLD
        if e.status in ("submitting", "nominating", "scheduled", "draft")
        else COLOR
        if e.is_open
        else GREY
    )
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
    if e.status in ("open", "draft", "scheduled") and e.rule_key == "kapproval":
        rule_line += f" (k = {e.options['k']})"
    if e.status in ("open", "draft", "scheduled") and e.rule_key == "positional":
        rule_line += _t(
            e.guild_id, " (points: {points})", points=", ".join(map(str, e.options["points"]))
        )
    em.add_field(
        name=_t(e.guild_id, "Voting rule"),
        value=f"**{rule_line}**\n{_rule_blurb(spec, e.guild_id)}\n"
        f"[{_t(e.guild_id, 'Wikipedia')}]({spec.wikipedia_url})",
        inline=False,
    )
    footer = _t(
        e.guild_id, "Poll #{id} • Ballots: {count}", id=e.id, count=len(effective_ballots(e))
    )
    if e.closes_at and e.is_open:
        em.add_field(name=_t(e.guild_id, "Closes"), value=f"<t:{int(e.closes_at)}:R>", inline=True)
    if e.starts_at and e.status == "scheduled":
        em.add_field(
            name=_t(e.guild_id, "Starts"),
            value=f"<t:{int(e.starts_at)}:F> (<t:{int(e.starts_at)}:R>)",
            inline=True,
        )
    disclosure = _t(
        e.guild_id,
        " • Anonymous ballots may be released after tally; identified publication is also permitted."
        if e.public_ballots
        else " • Anonymous ballots may be released after tally; voter IDs are not included.",
    )
    tie_policy = _t(
        e.guild_id,
        " • Internal tie-breaks use ascending option-name order;"
        if e.status == "closed" and e.tie_break_seed is None
        else " • Internal tie-breaks use a random draw made when the poll closes;",
    ) + _t(
        e.guild_id,
        " a ballot tied at a counted first rank abstains from that count, and one tied for last "
        "splits its elimination vote.",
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


def _round_lines(round_result: v.RoundResult, guild_id: int | None) -> list[str]:
    lines, pos = [], 1
    for level in round_result.order:
        for candidate in level:
            lines.append(
                f"`{pos}.` **{candidate}** — "
                f"{round_result.scores[candidate]} {_t(guild_id, 'votes')}"
            )
            pos += 1
    return lines


def _add_chunked_lines(
    embed: discord.Embed, name: str, lines: list[str], continuation: str, *, inline: bool = False
):
    chunk: list[str] = []
    length = 0

    def add_chunk():
        nonlocal chunk, length
        if chunk:
            field_name = name if not any(f.name == name for f in embed.fields) else continuation
            embed.add_field(name=field_name, value="\n".join(chunk), inline=inline)
            chunk, length = [], 0

    for line in lines:
        while len(line) > 1024:
            split = line.rfind(", ", 0, 1023)
            if split >= 0:
                split += 2
            else:
                split = line.rfind(" ", 0, 1024)
                split = split + 1 if split > 0 else 1024
            add_chunk()
            chunk = [line[:split]]
            length = len(chunk[0])
            add_chunk()
            line = line[split:]
        if chunk and length + len(line) + 1 > 1024:
            add_chunk()
        chunk.append(line)
        length += len(line) + 1
    add_chunk()


def _result_chart(e: Election) -> tuple[str, list[str]]:
    ballots = _flatten_ballots(e)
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
    if outcome.tie_break_decided:
        head += "\n" + (
            _t(
                e.guild_id,
                "⚖️ A tie inside the method decided this result. It was settled by random draw "
                "(seed `{seed}`).",
                seed=e.tie_break_seed,
            )
            if e.tie_break_seed is not None
            else _t(
                e.guild_id,
                "⚖️ A tie inside the method decided this result. It was settled by alphabetical "
                "order.",
            )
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
    round_labels = {
        "first_round": "Round 1 — first-choice plurality",
        "runoff": "Round 2 — runoff between the top two",
    }
    for round_result in outcome.rounds:
        _add_chunked_lines(
            em,
            _t(e.guild_id, round_labels[round_result.stage]),
            _round_lines(round_result, e.guild_id),
            _t(e.guild_id, "Round results (continued)"),
        )
    chart_label, chart_lines = _result_chart(e)
    _add_chunked_lines(
        em, chart_label, chart_lines, _t(e.guild_id, "Results visualization (continued)")
    )
    em.add_field(name=_t(e.guild_id, "Rule"), value=_rule_label(spec, e.guild_id), inline=True)
    em.add_field(name=_t(e.guild_id, "Ballots"), value=str(len(effective_ballots(e))), inline=True)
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


def _result_pages(embed: discord.Embed, guild_id: int | None) -> list[discord.Embed]:
    if (
        len(embed) <= 6000
        and len(embed.fields) <= 25
        and len(embed.title or "") <= 256
        and len(embed.description or "") <= 4096
        and len(embed.footer.text or "") <= 2048
        and all(len(field.name) <= 256 and len(field.value) <= 1024 for field in embed.fields)
    ):
        return [embed]

    def page(continued: bool = False) -> discord.Embed:
        title = embed.title or ""
        if continued:
            title = f"{title[:230]}{_t(guild_id, ' (continued)')}"
        result = discord.Embed(
            title=title,
            description="" if continued else embed.description,
            color=embed.color,
        )
        if embed.footer.text:
            result.set_footer(text=embed.footer.text, icon_url=embed.footer.icon_url)
        return result

    fields: list[tuple[str, str, bool]] = []
    for field in embed.fields:
        name = field.name[:256]
        lines = field.value.splitlines() or [field.value]
        chunks: list[str] = []
        current = ""
        for line in lines:
            while len(line) > 1024:
                if current:
                    chunks.append(current)
                    current = ""
                chunks.append(line[:1024])
                line = line[1024:]
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) > 1024:
                chunks.append(current)
                current = line
            else:
                current = candidate
        if current:
            chunks.append(current)
        fields.extend(
            (
                name if index == 0 else f"{name[:240]}{_t(guild_id, ' (continued)')}",
                value,
                field.inline,
            )
            for index, value in enumerate(chunks)
        )

    pages: list[discord.Embed] = []
    current_page = page()
    for name, value, inline in fields:
        if len(current_page.fields) >= 25:
            pages.append(current_page)
            current_page = page(continued=True)
        current_page.add_field(name=name, value=value, inline=inline)
        if len(current_page) > 6000:
            current_page.remove_field(-1)
            pages.append(current_page)
            current_page = page(continued=True)
            current_page.add_field(name=name, value=value, inline=inline)
    if current_page.fields or not pages:
        pages.append(current_page)
    return pages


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
        by_winner.setdefault(key, []).append(label + (" ⚖️" if o.tie_break_decided else ""))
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
    if any(o.tie_break_decided for o in results.values()):
        em.description += "\n" + _t(
            e.guild_id, "⚖️ = a tie inside the method decided its result."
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
async def _refresh_poll_message(bot: commands.Bot, e: Election):
    if not e.message_id:
        return
    try:
        channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
        msg = await channel.fetch_message(e.message_id)
        await msg.edit(embed=poll_embed(e), view=poll_view(e))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
        log.warning("Couldn't update poll message for election %s: %s", e.id, exc)


async def _publish_results(bot: commands.Bot, e: Election, outcome: v.Outcome):
    try:
        channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
        for embed in _result_pages(results_embed(e, outcome), e.guild_id):
            await channel.send(embed=embed)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
        log.warning("Couldn't publish results for election %s: %s", e.id, exc)


_refresh_tasks: dict[int, asyncio.Task] = {}


def schedule_refresh(bot: commands.Bot, e: Election):
    """Debounced: at most one message edit every few seconds per election."""
    if not e.is_open:
        return
    if e.id in _refresh_tasks and not _refresh_tasks[e.id].done():
        return

    async def later():
        try:
            await asyncio.sleep(4)
            await _refresh_poll_message(bot, store.get(e.id))
        finally:
            if _refresh_tasks.get(e.id) is task:
                _refresh_tasks.pop(e.id, None)

    task = asyncio.create_task(later())
    _refresh_tasks[e.id] = task


def _not_open_text(e: Election) -> str:
    if services.is_not_started(e):
        return _t(e.guild_id, "Voting has not started yet.")
    if e.status == "cancelled":
        return _t(e.guild_id, "That election was cancelled.")
    return _t(e.guild_id, "This election is closed.")


async def _save_ballot(
    interaction: discord.Interaction,
    e: Election,
    data,
    ballot_owner: str | None = None,
) -> bool:
    if not e.is_open:
        await interaction.response.send_message(_not_open_text(e), ephemeral=True)
        return False
    user_id = str(interaction.user.id)
    if ballot_owner is not None:
        if e.procurations.get(ballot_owner) != user_id:
            await interaction.response.send_message(
                _t(e.guild_id, "That voter is no longer delegated to you."),
                ephemeral=True,
            )
            return False
        e.proxy_ballots.setdefault(user_id, {})[ballot_owner] = data
        await store.save()
        schedule_refresh(interaction.client, e)
        return True
    # The voter may have given their proxy after opening this menu.
    if user_id in e.procurations:
        await interaction.response.send_message(
            _t(e.guild_id, "Revoke your proxy before casting your own ballot."), ephemeral=True
        )
        return False
    # In dummy mode, accumulate multiple ballots per user; otherwise overwrite
    if e.dummy:
        e.ballots[user_id] = [*e.ballots.get(user_id, []), data]
    else:
        e.ballots[user_id] = data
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
    def __init__(self, e: Election, ballot_owner: str | None = None):
        super().__init__(timeout=300)
        self.election_id = e.id
        self.ballot_owner = ballot_owner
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
        if await _save_ballot(interaction, e, choice, self.ballot_owner):
            await interaction.response.edit_message(
                content=_t(
                    e.guild_id,
                    "✅ Recorded. {ballot}\n*You can change it by pressing Vote again.*",
                    ballot=describe_ballot(e, choice),
                ),
                view=None,
            )


class ApprovalView(discord.ui.View):
    def __init__(self, e: Election, current: list[str] | None, ballot_owner: str | None = None):
        super().__init__(timeout=300)
        self.election_id = e.id
        self.ballot_owner = ballot_owner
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
        if await _save_ballot(interaction, e, data, self.ballot_owner):
            await interaction.response.edit_message(
                content=_t(
                    e.guild_id,
                    "✅ Recorded. {ballot}\n*Use the menu again to change it.*",
                    ballot=describe_ballot(e, data),
                ),
                view=ApprovalView(e, data, self.ballot_owner),
            )


class RankingModal(discord.ui.Modal):
    def __init__(self, e: Election, current, ballot_owner: str | None = None):
        super().__init__(title=_t(e.guild_id, "Rank: {title}", title=e.title)[:45])
        self.election_id = e.id
        self.ballot_owner = ballot_owner
        default = describe_plain_ranking(current, e.candidates) if current else ""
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
        if await _save_ballot(interaction, e, ranking, self.ballot_owner):
            await interaction.response.send_message(
                _t(e.guild_id, "✅ Recorded.\n{ballot}", ballot=describe_ballot(e, ranking)),
                ephemeral=True,
            )


def _example_ranking(e: Election) -> str:
    return " > ".join(str(index) for index in range(1, len(e.candidates) + 1))


class GradesModal(discord.ui.Modal):
    def __init__(self, e: Election, current, ballot_owner: str | None = None):
        mg = e.options.get("max_grade", 10)
        super().__init__(title=_t(e.guild_id, "Grade: {title}", title=e.title)[:45])
        self.election_id = e.id
        self.ballot_owner = ballot_owner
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
        if await _save_ballot(interaction, e, grades, self.ballot_owner):
            await interaction.response.send_message(
                _t(e.guild_id, "✅ Recorded.\n{ballot}", ballot=describe_ballot(e, grades)),
                ephemeral=True,
            )


def describe_plain_ranking(ranking, candidates) -> str:
    numbers = {candidate: str(i + 1) for i, candidate in enumerate(candidates)}
    return " > ".join(" = ".join(numbers[candidate] for candidate in level) for level in ranking)


async def _display_name(guild: discord.Guild | None, user_id: str) -> str:
    """Return a member's name, or their ID if they can't be found (e.g. they left)."""
    if guild is None or not user_id.isdecimal():
        return user_id
    try:
        # Without the members intent, almost no member is cached.
        member = guild.get_member(int(user_id)) or await guild.fetch_member(int(user_id))
    except Exception as exc:  # including dropped connections, which aren't HTTPException
        log.warning("Couldn't look up a member's name: %s", type(exc).__name__)
        return user_id
    return member.display_name


# ---- proxies ----------------------------------------------------------------
def _poll_link(e: Election) -> str:
    link = f"https://discord.com/channels/{e.guild_id}/{e.channel_id}"
    return f"{link}/{e.message_id}" if e.message_id else link


async def _send_dm(client: discord.Client, e: Election, user_id: str, text: str) -> bool:
    """Send a direct message about a poll. Return whether it was delivered."""
    try:
        channel = await client.create_dm(discord.Object(int(user_id)))
        await channel.send(
            f"{text}\n{_poll_link(e)}", allowed_mentions=discord.AllowedMentions.none()
        )
    except Exception as exc:  # e.g. direct messages refused; the change itself is already saved
        log.warning("Couldn't send a proxy direct message for election %s: %s", e.id, exc)
        return False
    return True


async def _change_proxy(
    interaction: discord.Interaction,
    e: Election,
    holder: discord.User | discord.Member | None,
    *,
    edit: bool = False,
):
    """Give the user's proxy to `holder`, or revoke it if None, then tell the holders.

    With `edit`, the answer replaces the private message the user clicked on.
    """
    giver_id = str(interaction.user.id)
    limits = services.proxy_limits(store, e.guild_id)
    try:
        if holder is None:
            previous = services.revoke_proxy(e, giver_id)
        else:
            previous = services.give_proxy(
                e,
                giver_id,
                str(holder.id),
                is_member=isinstance(holder, discord.Member),
                is_bot=holder.bot,
                **limits,
            )
    except v.BallotError as err:
        return await interaction.response.send_message(
            i18n.ballot_error(err, i18n.language_for(store, e.guild_id)), ephemeral=True
        )
    await store.save()
    if edit:
        await interaction.response.defer()
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)

    names = {
        "giver": discord.utils.escape_markdown(interaction.user.display_name),
        "title": discord.utils.escape_markdown(e.title),
    }
    messages = {}
    if previous is not None:
        messages[previous] = _t(
            e.guild_id,
            "{giver} took back their proxy for the poll **{title}**. You no longer vote for them.",
            **names,
        )
    if holder is None:
        lines = [_t(e.guild_id, "Your proxy has been revoked. Your vote is now your own again.")]
        if not services.can_give_proxy(e, giver_id, limits["max_revocations"]):
            lines.append(_t(e.guild_id, "You can't give a proxy again in this poll."))
    else:
        messages[str(holder.id)] = _t(
            e.guild_id,
            "{giver} gave you their proxy for the poll **{title}**. "
            + (
                "Press **Vote** on the poll to cast their ballot."
                if e.is_open
                else "You will get a message when voting opens."
            ),
            **names,
        )
        lines = [
            _t(
                e.guild_id,
                "Your proxy has been given to user {target}.",
                target=f"<@{holder.id}>",
            )
        ]
    for user_id, text in messages.items():
        if not await _send_dm(interaction.client, e, user_id, text):
            lines.append(
                _t(
                    e.guild_id,
                    "{holder} could not be told by direct message. Please tell them yourself.",
                    holder=f"<@{user_id}>",
                )
            )
    content, no_ping = "\n".join(lines), discord.AllowedMentions.none()
    if edit:
        await interaction.edit_original_response(
            content=content, view=None, allowed_mentions=no_ping
        )
    else:
        await interaction.followup.send(content, ephemeral=True, allowed_mentions=no_ping)


_notice_tasks: set[asyncio.Task] = set()


def _schedule_proxy_notices(client: discord.Client, e: Election):
    """Tell proxy holders that voting is open, without delaying other polls."""
    if e.procurations:
        task = asyncio.create_task(_notify_proxy_holders(client, e))
        _notice_tasks.add(task)
        task.add_done_callback(_notice_tasks.discard)


async def _notify_proxy_holders(client: discord.Client, e: Election):
    max_names = 20  # keeps the message under Discord's 2000-character limit
    guild = client.get_guild(e.guild_id)
    title = discord.utils.escape_markdown(e.title)
    by_holder: dict[str, list[str]] = {}
    for giver, holder in e.procurations.items():
        by_holder.setdefault(holder, []).append(giver)
    for holder, givers in by_holder.items():
        names = await asyncio.gather(
            *(_display_name(guild, giver) for giver in givers[:max_names])
        )
        listed = ", ".join(discord.utils.escape_markdown(name) for name in names)
        if len(givers) > max_names:
            listed += f" (+{len(givers) - max_names})"
        text = _t(
            e.guild_id,
            "Voting is open in the poll **{title}**. "
            "Press **Vote** on the poll to cast a ballot for: {names}.",
            title=title,
            names=listed,
        )
        if await _send_dm(client, e, holder, text):
            continue
        warning = _t(
            e.guild_id,
            "Voting is open in the poll **{title}**, but {holder} could not be told by direct "
            "message. Please tell them yourself.",
            title=title,
            holder=discord.utils.escape_markdown(await _display_name(guild, holder)),
        )
        for giver in givers:
            await _send_dm(client, e, giver, warning)


class ProxyView(discord.ui.View):
    """Private menu to give a proxy, or to change or revoke the current one."""

    def __init__(self, e: Election, holder_id: str | None, can_give: bool = True):
        super().__init__(timeout=300)
        self.election_id = e.id
        if can_give:
            self.select = discord.ui.UserSelect(placeholder=_t(e.guild_id, "Choose a member"))
            self.select.callback = self.on_select
            self.add_item(self.select)
        if holder_id is not None:
            revoke = discord.ui.Button(
                label=_t(e.guild_id, "Revoke my proxy"), style=discord.ButtonStyle.danger
            )
            revoke.callback = self.on_revoke
            self.add_item(revoke)

    async def on_select(self, interaction: discord.Interaction):
        await _change_proxy(
            interaction, store.get(self.election_id), self.select.values[0], edit=True
        )

    async def on_revoke(self, interaction: discord.Interaction):
        await _change_proxy(interaction, store.get(self.election_id), None, edit=True)


# ---- persistent buttons (survive restarts via DynamicItem) -----------------
class ProxyBallotView(discord.ui.View):
    PAGE_SIZE = 24

    def __init__(
        self,
        e: Election,
        givers: list[str],
        include_own: bool = True,
    ):
        super().__init__(timeout=300)
        self.election_id = e.id
        self.guild_id = e.guild_id
        self.givers = givers
        self.include_own = include_own
        self.giver_labels: dict[str, str] = {}
        self.page = 0
        self.select = discord.ui.Select(placeholder=_t(e.guild_id, "Choose which ballot to cast"))
        self.select.callback = self.on_select
        self.add_item(self.select)
        self.previous_button = discord.ui.Button(
            label=_t(e.guild_id, "Previous"),
            style=discord.ButtonStyle.secondary,
            row=1,
            disabled=True,
        )
        self.previous_button.callback = self.previous_page
        self.add_item(self.previous_button)
        self.next_button = discord.ui.Button(
            label=_t(e.guild_id, "Next"),
            style=discord.ButtonStyle.secondary,
            row=1,
            disabled=len(givers) <= self.PAGE_SIZE,
        )
        self.next_button.callback = self.next_page
        self.add_item(self.next_button)
        self._set_page_options()

    @property
    def _last_page(self) -> int:
        return max(0, len(self.givers) - 1) // self.PAGE_SIZE

    def _page_givers(self) -> list[str]:
        start = self.page * self.PAGE_SIZE
        return self.givers[start : start + self.PAGE_SIZE]

    async def load_names(self, guild: discord.Guild | None):
        """Look up the names shown on the current page."""
        missing = [giver for giver in self._page_givers() if giver not in self.giver_labels]
        names = await asyncio.gather(*(_display_name(guild, giver) for giver in missing))
        self.giver_labels.update(zip(missing, names))
        self._set_page_options()

    def _set_page_options(self):
        e = store.get(self.election_id)
        options = (
            [discord.SelectOption(label=_t(self.guild_id, "My own ballot"), value="self")]
            if self.page == 0 and self.include_own
            else []
        )
        options.extend(
            discord.SelectOption(
                label=_t(
                    self.guild_id, "Ballot for {name}", name=self.giver_labels.get(giver, giver)
                )[:100],
                value=giver,
                description=_t(
                    self.guild_id,
                    "Already cast" if services.proxy_ballot_is_cast(e, giver) else "Not cast yet",
                ),
            )
            for giver in self._page_givers()
        )
        self.select.options = options
        self.previous_button.disabled = self.page == 0
        self.next_button.disabled = self.page >= self._last_page

    async def on_select(self, interaction: discord.Interaction):
        e = store.get(self.election_id)
        choice = self.select.values[0]
        ballot_owner = None if choice == "self" else choice
        current = (
            e.ballots.get(str(interaction.user.id))
            if ballot_owner is None
            else e.proxy_ballots.get(str(interaction.user.id), {}).get(ballot_owner)
        )
        if e.dummy and isinstance(current, list):
            current = current[-1] if current else None

        k = e.ballot_kind
        if k in ("single", "veto"):
            await interaction.response.send_message(
                _t(e.guild_id, "Pick one:"),
                view=PickOneView(e, ballot_owner),
                ephemeral=True,
            )
        elif k == "approval":
            await interaction.response.send_message(
                _t(e.guild_id, "Select all candidates you approve of:"),
                view=ApprovalView(e, current, ballot_owner),
                ephemeral=True,
            )
        elif k == "grades":
            await interaction.response.send_modal(GradesModal(e, current, ballot_owner))
        else:
            await interaction.response.send_modal(RankingModal(e, current, ballot_owner))

    async def previous_page(self, interaction: discord.Interaction):
        await self._show_page(interaction, self.page - 1)

    async def next_page(self, interaction: discord.Interaction):
        await self._show_page(interaction, self.page + 1)

    async def _show_page(self, interaction: discord.Interaction, page: int):
        self.page = min(max(page, 0), self._last_page)
        await interaction.response.defer()
        await self.load_names(interaction.guild)
        await interaction.edit_original_response(view=self)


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
            return await interaction.response.send_message(_not_open_text(e), ephemeral=True)
        user_id = str(interaction.user.id)
        givers = [giver for giver, holder in e.procurations.items() if holder == user_id]
        if user_id in e.procurations and not givers:
            return await interaction.response.send_message(
                _t(
                    e.guild_id,
                    "Revoke your proxy before casting your own ballot.",
                ),
                ephemeral=True,
            )
        if givers:
            await interaction.response.defer(ephemeral=True, thinking=True)
            view = ProxyBallotView(e, givers, include_own=user_id not in e.procurations)
            await view.load_names(interaction.guild)
            await interaction.followup.send(
                _t(e.guild_id, "Choose a ballot to cast")
                + "\n"
                + _t(
                    e.guild_id,
                    "Proxy ballots you have not cast yet: {count}",
                    count=sum(not services.proxy_ballot_is_cast(e, giver) for giver in givers),
                ),
                view=view,
                ephemeral=True,
            )
            return
        current = e.ballots.get(user_id)
        # In dummy mode, current may be a list of ballots; use the last one for display
        if e.dummy and isinstance(current, list):
            current = current[-1] if current else None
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
        user_id = str(interaction.user.id)
        data = effective_ballot_for(e, user_id)
        # In dummy mode, data may be a list of ballots; show the last one
        if e.dummy and isinstance(data, list):
            data = data[-1] if data else None
        text = (
            (
                _t(e.guild_id, "Your proxy's ballot: {ballot}", ballot=describe_ballot(e, data))
                if user_id in e.procurations
                else describe_ballot(e, data)
            )
            if data is not None
            else _t(e.guild_id, "You haven't voted yet.")
        )
        await interaction.response.send_message(text, ephemeral=True)


class ProxyButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"ballot:proxy:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Give my proxy") if e else "Give my proxy",
                style=discord.ButtonStyle.secondary,
                custom_id=f"ballot:proxy:{election_id}",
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
        user_id = str(interaction.user.id)
        holder_id = e.procurations.get(user_id)
        max_revocations = services.proxy_limits(store, e.guild_id)["max_revocations"]
        can_give = services.can_give_proxy(e, user_id, max_revocations)
        try:
            services.check_proxies_can_change(e)
            if holder_id is None:
                services.check_can_give_proxy(e, user_id, max_revocations)
        except v.BallotError as err:
            return await interaction.response.send_message(
                i18n.ballot_error(err, i18n.language_for(store, e.guild_id)), ephemeral=True
            )
        await interaction.response.send_message(
            _t(e.guild_id, "Choose who votes for you in this poll.")
            if holder_id is None
            else _t(
                e.guild_id,
                "{holder} has your proxy. Choose someone else or revoke it."
                if can_give
                else "{holder} has your proxy. If you revoke it, you can't give a proxy again in "
                "this poll.",
                holder=f"<@{holder_id}>",
            ),
            view=ProxyView(e, holder_id, can_give),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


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


class AcceptOptionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"^option:accept:(?P<election_id>[0-9]+):(?P<submission_id>[0-9]+)$",
):
    def __init__(self, election_id: int, submission_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Accept") if e else "Accept",
                style=discord.ButtonStyle.success,
                emoji="✅",
                custom_id=f"option:accept:{election_id}:{submission_id}",
            )
        )
        self.election_id = election_id
        self.submission_id = submission_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["election_id"]), int(match["submission_id"]))

    async def callback(self, interaction: discord.Interaction):
        await _review_option(interaction, self.election_id, self.submission_id, accept=True)


class RejectOptionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"^option:reject:(?P<election_id>[0-9]+):(?P<submission_id>[0-9]+)$",
):
    def __init__(self, election_id: int, submission_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Reject") if e else "Reject",
                style=discord.ButtonStyle.danger,
                emoji="❌",
                custom_id=f"option:reject:{election_id}:{submission_id}",
            )
        )
        self.election_id = election_id
        self.submission_id = submission_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["election_id"]), int(match["submission_id"]))

    async def callback(self, interaction: discord.Interaction):
        await _review_option(interaction, self.election_id, self.submission_id, accept=False)


def poll_view(e: Election) -> discord.ui.View | None:
    if not e.is_open and not services.is_not_started(e):
        return None
    view = discord.ui.View(timeout=None)
    if e.is_open:
        view.add_item(VoteButton(e.id))
        view.add_item(MyBallotButton(e.id))
    view.add_item(ProxyButton(e.id))
    if e.is_open:
        view.add_item(CloseButton(e.id))
    return view


def can_manage(interaction: discord.Interaction, e: Election) -> bool:
    perms = interaction.permissions if hasattr(interaction, "permissions") else None
    return interaction.user.id == e.creator_id or bool(perms and perms.manage_guild)


async def _apply_option_review(
    interaction: discord.Interaction,
    e: Election,
    submission_id: int,
    *,
    accept: bool,
) -> tuple[OptionSubmission | None, str | None]:
    lock = _option_approval_locks.setdefault(e.id, asyncio.Lock())
    async with lock:
        if not can_manage(interaction, e):
            return None, _t(
                e.guild_id, "Only the creator or someone with **Manage Server** can do that."
            )
        if e.status not in ("submitting", "nominating"):
            return None, _t(e.guild_id, "Options can only be reviewed before voting starts.")
        proposal = next((item for item in e.pending_options if item.id == submission_id), None)
        if proposal is None:
            return None, _t(e.guild_id, "No pending option submission with that number.")
        if accept and len(e.candidates) >= 25:
            return None, _t(e.guild_id, "This election already has the maximum of 25 options.")

        if accept:
            e.candidates.append(proposal.name)
            e.option_submitters[proposal.name] = proposal.user_id
            if proposal.description:
                e.option_descriptions[proposal.name] = proposal.description
        e.pending_options.remove(proposal)
        proposal.review_status = "approved" if accept else "rejected"
        proposal.reviewed_by = str(interaction.user.id)
        await store.save()
    return proposal, None


async def _review_option(
    interaction: discord.Interaction, election_id: int, submission_id: int, *, accept: bool
):
    e = store.get(election_id, interaction.guild_id)
    if not e:
        return await interaction.response.send_message(
            _t(interaction.guild_id, "Election not found."), ephemeral=True
        )
    proposal, error = await _apply_option_review(interaction, e, submission_id, accept=accept)
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await _update_submission_message(interaction.client, e, proposal)
    if accept:
        await _refresh_poll_message(interaction.client, e)
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "Option **{option}** approved and added to the ballot.",
                option=proposal.name,
            ),
            ephemeral=True,
        )
    await interaction.response.send_message(
        _t(e.guild_id, "Rejected the option submission **{option}**.", option=proposal.name),
        ephemeral=True,
    )


# ============================================================================
# Closing / tallying
# ============================================================================
def _effective_ballot_order_keys(ballots: list[tuple[str, object]]) -> list[str]:
    counts: dict[str, int] = {}
    for voter, _ in ballots:
        counts[voter] = counts.get(voter, 0) + 1
    occurrences: dict[str, int] = {}
    keys = []
    for voter, _ in ballots:
        occurrence = occurrences.get(voter, 0)
        occurrences[voter] = occurrence + 1
        if counts[voter] == 1:
            keys.append(voter)
        else:
            keys.append(json.dumps(["effective-ballot", voter, occurrence]))
    return keys


def _ensure_ballot_order(e: Election) -> list[str]:
    keys = _effective_ballot_order_keys(effective_ballots(e))
    if e.ballot_order is None:
        secrets.SystemRandom().shuffle(keys)
        e.ballot_order = keys
        return keys

    order = [key for key in e.ballot_order if key in keys]
    included = set(order)
    missing = [key for key in keys if key not in included]
    if missing:
        secrets.SystemRandom().shuffle(missing)
        order.extend(missing)
    if order != e.ballot_order:
        e.ballot_order = order
    return order


def _flatten_ballots(e: Election) -> list:
    """Flatten effective ballots, including votes cast through proxies."""
    return _get_proxy_effective_ballots(e)


def effective_ballots(e: Election) -> list[tuple[str, object]]:
    """Return each counted ballot with the voter identity it belongs to."""
    result: list[tuple[str, object]] = []
    delegated = set(e.procurations)

    for voter, data in e.ballots.items():
        if voter in delegated:
            continue
        result.extend((voter, ballot) for ballot in _expand_dummy_ballots(e, data))

    for holder, delegated_ballots in getattr(e, "proxy_ballots", {}).items():
        for giver, data in delegated_ballots.items():
            if e.procurations.get(giver) != holder:
                continue
            if e.dummy and isinstance(data, list) and not data:
                continue
            # Proxy payloads are already one delegated ballot. A ranked ballot
            # is list-shaped, so do not split its tiers into separate ballots.
            result.append((giver, data))

    # Legacy assignments and ballots cast before proxy_ballots existed keep
    # the giver's own ballot as its delegated ballot.
    for giver, holder in e.procurations.items():
        if giver in getattr(e, "proxy_ballots", {}).get(holder, {}):
            continue
        data = e.ballots.get(giver)
        if data is None:
            continue
        result.extend((giver, ballot) for ballot in _expand_dummy_ballots(e, data))
    return result


def effective_ballot_for(e: Election, voter_id: str) -> object | None:
    """Return the most recent ballot attributed to a voter in the effective ballot set."""
    return next(
        (ballot for voter, ballot in reversed(effective_ballots(e)) if voter == voter_id),
        None,
    )


def _expand_dummy_ballots(e: Election, data: object) -> list:
    if not e.dummy or not isinstance(data, list):
        return [data]
    if (
        e.ballot_kind == "ranking"
        and data
        and all(
            isinstance(tier, list) and all(isinstance(candidate, str) for candidate in tier)
            for tier in data
        )
    ):
        return [data]
    return data


def _get_proxy_effective_ballots(e: Election) -> list:
    """Return ballot data for each voter represented in the effective ballot set."""
    return [data for _, data in effective_ballots(e)]


def tally(e: Election) -> v.Outcome:
    return v.evaluate(
        e.rule_key,
        e.ballot_kind,
        [data for _, data in effective_ballots(e)],
        e.candidates,
        e.options,
        seed=e.tie_break_seed,
    )


async def close_election(bot: commands.Bot, e: Election):
    lock = _close_locks.setdefault(e.id, asyncio.Lock())
    async with lock:
        if not e.is_open:
            return
        services.close_election(e)
        refresh_task = _refresh_tasks.pop(e.id, None)
        if refresh_task is not None and refresh_task is not asyncio.current_task():
            refresh_task.cancel()
            await asyncio.gather(refresh_task, return_exceptions=True)
        _ensure_ballot_order(e)
        await store.save()
        outcome = await asyncio.to_thread(tally, e)
        await _refresh_poll_message(bot, e)
        await _publish_results(bot, e, outcome)


# ============================================================================
# Bot + slash commands
# ============================================================================
class BallotBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())
        self._shutdown_task: asyncio.Task | None = None

    def _on_sigterm(self):
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._shutdown())

    async def _shutdown(self):
        log.info("SIGTERM received, shutting down")
        # Let polls being started or closed finish updating Discord and telling proxy holders.
        # Stay under Docker's 10 s stop timeout.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 8
        while (
            _notice_tasks or any(lock.locked() for lock in _close_locks.values())
        ) and loop.time() < deadline:
            await asyncio.sleep(0.1)
        # No await since the check above: auto_close can't start or close a poll we'd then cut off.
        self.auto_close.cancel()
        await self.close()

    async def setup_hook(self):
        # Without a handler, the kernel ignores SIGTERM for PID 1 (the container's command).
        with contextlib.suppress(NotImplementedError):  # not supported on Windows
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self._on_sigterm)
        self.add_dynamic_items(
            VoteButton,
            MyBallotButton,
            ProxyButton,
            CloseButton,
            AcceptOptionButton,
            RejectOptionButton,
        )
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
        log.info("Logged in as %s (%d active elections)", self.user, len(store.open_elections()))

    @tasks.loop(seconds=20)
    async def auto_close(self):
        now = time.time()
        for e in store.open_elections():
            if e.status == "scheduled" and e.starts_at and e.starts_at <= now:
                try:
                    # Locked so that shutdown waits for it, like a closure.
                    async with _close_locks.setdefault(e.id, asyncio.Lock()):
                        services.start_election(e, now=now)
                        await store.save()
                        _schedule_proxy_notices(self, e)
                        await _refresh_poll_message(self, e)
                except Exception:
                    log.exception("scheduled start failed for %s", e.id)
            elif e.closes_at and e.closes_at <= now:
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
    dummy="Allow multiple votes from the same user for testing / Autoriser plusieurs votes du même utilisateur pour les tests",
    start_at="ISO 8601 date-time with timezone, e.g. 2026-12-25T18:00+00:00 / Date et heure ISO 8601 avec fuseau",
    manual_start="Create now, start later with /election start / Créer sans lancer ; démarrer avec /election start",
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
    dummy: bool = False,
    start_at: app_commands.Range[str, 1, 50] | None = None,
    manual_start: bool = False,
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
            dummy=dummy,
            start_at=start_at,
            manual_start=manual_start,
        )
    except v.BallotError as err:
        return await interaction.response.send_message(
            f"❌ {i18n.ballot_error(err, i18n.language_for(store, interaction.guild_id))}",
            ephemeral=True,
        )

    await interaction.response.send_message(embed=poll_embed(e), view=poll_view(e))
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
    proposal = OptionSubmission(
        id=proposal_id,
        name=name,
        description=(description or "").strip(),
        user_id=str(interaction.user.id),
    )
    e.pending_options.append(proposal)
    e.option_submissions.append(proposal)
    await store.save()
    # Post anonymized submission embed to the channel
    # Build the embed with anonymized submitter
    em = discord.Embed(
        title=_t(e.guild_id, "Option Submission #{id}", id=proposal.id),
        description=f"**{proposal.name}**\n"
        f"{_t(e.guild_id, 'Description:')} "
        f"{proposal.description or _t(e.guild_id, '*no description*')}",
        color=0x23395B,
    )
    em.add_field(
        name=_t(e.guild_id, "Submitter"),
        value=_t(e.guild_id, "Submitted by a member"),
        inline=True,
    )
    em.set_footer(text=_t(e.guild_id, "Election #{id}", id=e.id))

    # Create persistent Accept/Reject buttons - only actionable by poller/admin
    view = discord.ui.View(timeout=None)
    view.add_item(AcceptOptionButton(e.id, proposal.id))
    view.add_item(RejectOptionButton(e.id, proposal.id))

    # Post to the channel
    channel = interaction.client.get_channel(
        e.channel_id
    ) or await interaction.client.fetch_channel(e.channel_id)
    message = await channel.send(embed=em, view=view)
    proposal.message_id = message.id
    # Track this message ID so we can wipe it on start
    e.proposal_message_ids.append(message.id)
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


async def _update_submission_message(bot: commands.Bot, e: Election, proposal: OptionSubmission):
    if not proposal.message_id:
        return
    try:
        channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
        message = await channel.fetch_message(proposal.message_id)
        embed = message.embeds[0].copy()
        status = (
            _t(e.guild_id, "Approved")
            if proposal.review_status == "approved"
            else _t(e.guild_id, "Rejected")
        )
        embed.add_field(
            name=_t(e.guild_id, "Review status"),
            value=_t(
                e.guild_id,
                "{status} by <@{reviewer}>",
                status=status,
                reviewer=proposal.reviewed_by,
            ),
            inline=True,
        )
        await message.edit(embed=embed, view=None)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
        log.warning("Couldn't update option submission %s: %s", proposal.id, exc)


@election.command(
    name="review_options",
    description="Review pending options (poll creator or server admin) / Examiner les propositions",
)
@app_commands.describe(election_id="The election number / Numéro indiqué dans le sondage")
async def review_options(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    is_poller = interaction.user.id == e.creator_id or (
        hasattr(interaction, "permissions") and interaction.permissions.manage_guild
    )
    if not e.pending_options:
        return await interaction.response.send_message(
            _t(e.guild_id, "There are no pending option submissions."), ephemeral=True
        )
    lines = []
    for item in e.pending_options:
        submitter = f"<@{item.user_id}>" if is_poller else _t(e.guild_id, "A member")
        status = item.review_status or "pending"
        status_text = {
            "approved": _t(e.guild_id, "Approved"),
            "rejected": _t(e.guild_id, "Rejected"),
            "pending": _t(e.guild_id, "Pending"),
        }.get(status, status)
        desc = item.description or ""
        lines.append(
            f"**#{item.id}** — {item.name} — {submitter}\n"
            f"{_t(e.guild_id, 'Status:')} {status_text}" + (f"\n{item.description}" if desc else "")
        )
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
    proposal, error = await _apply_option_review(interaction, e, submission_id, accept=True)
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await _update_submission_message(interaction.client, e, proposal)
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
    proposal, error = await _apply_option_review(interaction, e, submission_id, accept=False)
    if error:
        return await interaction.response.send_message(error, ephemeral=True)
    await _update_submission_message(interaction.client, e, proposal)
    await interaction.response.send_message(
        _t(e.guild_id, "Rejected the option submission **{option}**.", option=proposal.name),
        ephemeral=True,
    )


@election.command(
    name="option_recap",
    description="Show a recap of option submissions / Récapitulatif des propositions",
)
@app_commands.describe(election_id="The election number / Numéro indiqué dans le sondage")
async def option_recap(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not e.option_submissions:
        return await interaction.response.send_message(
            _t(e.guild_id, "No option submissions have been made yet."), ephemeral=True
        )
    # Check if user can see submitter info
    is_poller = interaction.user.id == e.creator_id or (
        hasattr(interaction, "permissions") and interaction.permissions.manage_guild
    )
    lines = []
    for submission in e.option_submissions:
        submitter = f"<@{submission.user_id}>" if is_poller else _t(e.guild_id, "A member")
        status = submission.review_status or "pending"
        status_text = {
            "approved": _t(e.guild_id, "Approved"),
            "rejected": _t(e.guild_id, "Rejected"),
            "pending": _t(e.guild_id, "Pending"),
        }.get(status, status)
        desc = submission.description or _t(e.guild_id, "*no description*")
        lines.append(
            f"**#{submission.id}** — {submitter}: {submission.name}\n"
            f"{_t(e.guild_id, 'Description:')} {desc}\n"
            f"{_t(e.guild_id, 'Status:')} {status_text}"
            + (
                f"\n{_t(e.guild_id, 'Reviewed by:')} <@{submission.reviewed_by}>"
                if submission.reviewed_by
                else ""
            )
        )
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
    if e.status not in ("open", "submitting", "nominating", "draft", "scheduled"):
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "Option descriptions can only be changed before voting starts or closes.",
            ),
            ephemeral=True,
        )
    if effective_ballots(e):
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


@election.command(name="start", description="Start an election / Lancer une élection")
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
    if e.status in ("draft", "scheduled"):
        try:
            services.start_election(e)
        except v.BallotError as err:
            return await interaction.response.send_message(
                f"❌ {i18n.ballot_error(err, i18n.language_for(store, e.guild_id))}",
                ephemeral=True,
            )
        async with _close_locks.setdefault(e.id, asyncio.Lock()):  # shutdown waits for it
            await interaction.response.defer(ephemeral=True)
            await store.save()
            _schedule_proxy_notices(interaction.client, e)
            await _refresh_poll_message(interaction.client, e)
        return await interaction.followup.send(
            _t(e.guild_id, "Voting has started."), ephemeral=True
        )
    if e.status not in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "This election is not waiting to start."), ephemeral=True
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
        services.start_election(e)
    except v.BallotError as err:
        return await interaction.response.send_message(
            f"❌ {i18n.ballot_error(err, i18n.language_for(store, e.guild_id))}", ephemeral=True
        )
    async with _close_locks.setdefault(e.id, asyncio.Lock()):  # shutdown waits for it
        await interaction.response.defer(ephemeral=True)
        # Wipe proposition messages from the chat, but keep data in memory
        for msg_id in e.proposal_message_ids:
            try:
                channel = interaction.client.get_channel(
                    e.channel_id
                ) or await interaction.client.fetch_channel(e.channel_id)
                msg = await channel.fetch_message(msg_id)
                await msg.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass  # Message already deleted or inaccessible
        e.proposal_message_ids = []
        await store.save()
        _schedule_proxy_notices(interaction.client, e)
        await _refresh_poll_message(interaction.client, e)
    await interaction.followup.send(_t(e.guild_id, "Voting has started."), ephemeral=True)


async def _get(interaction: discord.Interaction, election_id: int | None = None) -> Election | None:
    if election_id is None:
        # Return the most recent election on this guild, or None
        guild_elections = store.in_guild(interaction.guild_id)
        if not guild_elections:
            await interaction.response.send_message(
                _t(interaction.guild_id, "No election found on this server."), ephemeral=True
            )
            return None
        return guild_elections[0]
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
    if e.status in ("submitting", "nominating", "draft", "scheduled"):
        return await interaction.response.send_message(
            _t(e.guild_id, "Voting has not started yet; use `/election start` when ready."),
            ephemeral=True,
        )
    if not e.is_open:
        return await interaction.response.send_message(
            _t(e.guild_id, "That election is already finished."), ephemeral=True
        )
    await interaction.response.defer()
    await close_election(interaction.client, e)
    await interaction.followup.send(_t(e.guild_id, "Poll closed."), ephemeral=True)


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
    if e.status in ("draft", "scheduled"):
        return await interaction.response.send_message(
            _t(e.guild_id, "Voting has not started yet; results are not available."),
            ephemeral=True,
        )
    if e.is_open:
        return await interaction.response.send_message(
            _t(e.guild_id, "Results stay hidden until the election is closed (`/election close`)."),
            ephemeral=True,
        )
    await interaction.response.defer()
    outcome = await asyncio.to_thread(tally, e)
    for result_page in _result_pages(results_embed(e, outcome), e.guild_id):
        await interaction.followup.send(embed=result_page)
    if compare:
        ballots = effective_ballots(e)
        if not ballots:
            comparison = discord.Embed(
                description=_t(e.guild_id, "There are no ballots to compare."), color=GREY
            )
        elif e.ballot_kind != "ranking":
            comparison = discord.Embed(
                description=_t(
                    e.guild_id,
                    "Comparison is only available for ranked elections, because those ballots "
                    "contain enough information to run most rules.",
                ),
                color=GREY,
            )
        else:
            res = await asyncio.to_thread(
                v.compare_rankings,
                [data for _, data in ballots],
                e.candidates,
                seed=e.tie_break_seed,
            )
            comparison = compare_embed(e, res)
        await interaction.followup.send(embed=comparison)


@election.command(
    name="proxy",
    description="Let someone else vote for you / Donner procuration à quelqu'un",
)
@app_commands.describe(
    election_id="The election number / Numéro indiqué dans le sondage",
    target="Who votes for you / La personne qui votera à votre place",
)
async def proxy(
    interaction: discord.Interaction,
    election_id: int,
    # Discord sends a User for someone outside the server; with Member alone, discord.py would
    # fail before we can explain why.
    target: discord.User | discord.Member,
):
    e = await _get(interaction, election_id)
    if not e:
        return
    await _change_proxy(interaction, e, target)


@election.command(
    name="revoke_proxy",
    description="Take back your proxy / Reprendre votre procuration",
)
@app_commands.describe(election_id="The election number / Numéro indiqué dans le sondage")
async def revoke_proxy(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    await _change_proxy(interaction, e, None)


@election.command(
    name="proxies",
    description="List this election's proxy assignments / Lister les procurations de cette élection",
)
async def proxies(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "Only the creator or someone with **Manage Server** can see proxy assignments.",
            ),
            ephemeral=True,
        )
    if not e.procurations:
        await interaction.response.send_message(
            _t(e.guild_id, "No proxy assignments for this election."), ephemeral=True
        )
        return
    lines = []
    for giver_id, target_id in e.procurations.items():
        giver_label = f"<@{giver_id}>"
        target_label = f"<@{target_id}>"
        lines.append(f"{giver_label} → {target_label}")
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
        _t(e.guild_id, "Proxy assignments for election #{id}:", id=e.id) + "\n" + chunks[0],
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )
    for chunk in chunks[1:]:
        await interaction.followup.send(
            chunk, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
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
    icon = {
        "submitting": "🟡",
        "nominating": "🟡",
        "draft": "⚪",
        "scheduled": "🟡",
        "open": "🟢",
        "closed": "🔴",
        "cancelled": "⚫",
    }
    lines = [
        f"{icon[e.status]} **#{e.id}** — {e.title[:60]} · {_rule_label(v.RULES[e.rule_key], e.guild_id)} · "
        f"{len(effective_ballots(e))} {_t(e.guild_id, 'Ballots').lower()}"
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
    ballots = effective_ballots(e)
    if not ballots:
        return await interaction.response.send_message(
            _t(e.guild_id, "No ballots were cast."), ephemeral=True
        )

    header = _t(e.guild_id, "Public ballots for election #{id}", id=e.id)
    order = _ensure_ballot_order(e)
    await store.save()
    lines = []
    by_key = dict(zip(_effective_ballot_order_keys(ballots), ballots))
    for i, key in enumerate(order, 1):
        user_id, data = by_key[key]
        identity = f"<@{user_id}> — " if identified else ""
        lines.append(
            f"**{_t(e.guild_id, 'Ballot number {number}', number=i)}** — "
            f"{identity}{describe_ballot(e, data)}"
        )
    chunks: list[str] = []
    current = header
    if e.tie_break_seed is not None:
        current += "\n" + _t(e.guild_id, "Tie-break seed: `{seed}`", seed=e.tie_break_seed)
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


@settings.command(
    name="proxies", description="Show or change the proxy limits / Voir ou régler les procurations"
)
@app_commands.describe(
    max_received="Proxies one person can hold in a poll / Procurations par personne et par sondage",
    max_revocations="Revocations before a voter can't give a proxy again / Révocations autorisées",
)
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def set_proxies(
    interaction: discord.Interaction,
    max_received: app_commands.Range[int, 1, 1000] | None = None,
    max_revocations: app_commands.Range[int, 1, 1000] | None = None,
):
    guild_id = interaction.guild_id
    if not interaction.permissions.manage_guild:
        return await interaction.response.send_message(
            _t(guild_id, "Only someone with **Manage Server** can change this setting."),
            ephemeral=True,
        )
    if max_received is not None:
        await store.set_guild_setting(guild_id, "max_proxies_received", max_received)
    if max_revocations is not None:
        await store.set_guild_setting(guild_id, "max_proxy_revocations", max_revocations)
    limits = services.proxy_limits(store, guild_id)
    await interaction.response.send_message(
        _t(
            guild_id,
            "Proxies one person can hold in a poll: {received}",
            received=limits["max_received"],
        )
        + "\n"
        + _t(
            guild_id,
            "Times a voter can revoke in a poll before they can't give a proxy again: "
            "{revocations}",
            revocations=limits["max_revocations"],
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
