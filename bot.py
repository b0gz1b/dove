"""
Discord voting bot. Every tally is computed by the `whalrus` library (voting.py wraps it).

Run:  python bot.py        (needs DISCORD_TOKEN in the environment or a .env file)
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import functools
import inspect
import io
import logging
import json
import os
import re
import secrets
import signal
import sqlite3
import sys
import time
import traceback
import weakref
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

import dates
import i18n
import services
import voting as v
import web
from store import Election, OptionSubmission, Store

log = logging.getLogger("ballotbot")

COLOR = 0x23395B
GOLD = 0xB08D57
GREY = 0x697586

# Written once the bot is ready, for the container's health check.
READY_FILE = os.environ.get("BALLOTBOT_READY_FILE")

if __name__ == "__main__":  # before the settings below are read; tests must not load it
    with contextlib.suppress(ImportError):
        from dotenv import load_dotenv

        load_dotenv()
    if READY_FILE:  # a restarted container keeps the file of its previous run
        Path(READY_FILE).unlink(missing_ok=True)
    logging.basicConfig(level=logging.INFO)  # now, to show the warnings of the store below

store = Store(os.environ.get("BALLOTBOT_DB", "elections.json"))
_option_approval_locks: dict[int, asyncio.Lock] = {}
_close_locks: dict[int, asyncio.Lock] = {}
# Counting can take seconds. Each server gets one thread at most, so it can't hold up the others.
_count_threads = ThreadPoolExecutor(max_workers=2, thread_name_prefix="count")
_count_locks: dict[int, asyncio.Lock] = {}
# Python threads take turns. With the default of 5 ms per turn, saving a few votes during two slow
# counts takes longer than the 3 s Discord allows. On Linux, these turns make two counts at once
# 5 to 15% slower; one count alone is not slowed.
sys.setswitchinterval(0.0002)
# When to try posting a closed poll's results again. Lost on restart: retried at once.
_publish_retry_at: dict[int, float] = {}
PUBLISH_RETRY_PERIOD = 24 * 3600
# Seconds to wait for the number of members with a role before posting the results without it.
ROLE_COUNT_TIMEOUT = 3

# What a Discord request can raise, including when the network is down.
DISCORD_ERRORS = (discord.DiscordException, aiohttp.ClientError, OSError, TimeoutError)


# The language of the member being answered, or None for the server's. Each click, form or command
# runs in its own task, which has its own value. Tasks started there copy it, so everything that
# others will read must be written under `_server_language`.
_reader: contextvars.ContextVar[str | None] = contextvars.ContextVar("reader", default=None)


def _answer_in_language_of(interaction: discord.Interaction):
    """Answer a member in their Discord language if DOVE speaks it. It isn't stored."""
    _reader.set(i18n.supported(getattr(interaction, "locale", None)))


@contextlib.contextmanager
def _in_language(language: str | None):
    token = _reader.set(language)
    try:
        yield
    finally:
        _reader.reset(token)


def _server_language(when: bool = True):
    """Write in the server's language, as in everything posted in a channel or a direct message."""
    return _in_language(None) if when else contextlib.nullcontext()


def _for_everyone(function):
    """Make a function, or a coroutine, write in the server's language."""

    @functools.wraps(function)
    def write(*args, **kwargs):
        with _server_language():
            return function(*args, **kwargs)

    @functools.wraps(function)
    async def write_later(*args, **kwargs):
        with _server_language():
            return await function(*args, **kwargs)

    return write_later if inspect.iscoroutinefunction(function) else write


def _language(guild_id: int | None) -> str:
    return _reader.get() or i18n.language_for(store, guild_id)


def _t(guild_id: int | None, text: str, **values) -> str:
    """Translate a text for the member being answered, or else for the server."""
    return i18n.translate(_language(guild_id), text, **values)


def _tn(guild_id: int | None, number: int, one: str, many: str, **values) -> str:
    """Translate the singular or the plural text, depending on `number`."""
    singular = v.is_singular(number, _language(guild_id))
    return _t(guild_id, one if singular else many, **values)


def _num(guild_id: int | None, text: str) -> str:
    """Write a number or a percentage in the server's language."""
    return i18n.local_number(text, _language(guild_id))


def _md(text: str) -> str:
    """Show text as typed, without letting it format the message around it."""
    return discord.utils.escape_markdown(text)


def _mention(e: Election, user_id: str) -> str:
    """Mention someone, unless they erased their data and are only known by an alias."""
    erased = user_id.startswith(services.ERASED_PREFIX)
    return _t(e.guild_id, "*erased*") if erased else f"<@{user_id}>"


def _rule_label(spec: v.RuleSpec, guild_id: int | None) -> str:
    return spec.label_fr if _language(guild_id) == "fr" else spec.label


def _rule_blurb(spec: v.RuleSpec, guild_id: int | None,
                rules_version: int = v.CURRENT_RULES) -> str:
    french = _language(guild_id) == "fr"
    blurb = spec.blurb_fr if french else spec.blurb
    # Before version 1, options left out were simply tied for last.
    return blurb if rules_version >= 1 else blurb.removesuffix(v.NO_SUPPORT_NOTES[french])


def _grade_word(e: Election, grade: int) -> str:
    return v.GRADE_WORDS[_language(e.guild_id)][grade]


def _state_label(e: Election) -> str:
    """Name a poll's state in words, in the server's language."""
    collecting = _t(e.guild_id, "collecting options")
    return {
        "submitting": collecting,
        "nominating": collecting,
        "draft": _t(e.guild_id, "draft"),
        "scheduled": _t(e.guild_id, "scheduled"),
        "open": _t(e.guild_id, "open"),
        "closed": _t(e.guild_id, "closed"),
        "cancelled": _t(e.guild_id, "cancelled"),
    }[e.status]


# ============================================================================
# Embeds
# ============================================================================
def _rule_line(e: Election) -> str:
    """Name the poll's method, with the settings needed to check its count."""
    line = _rule_label(v.RULES[e.rule_key], e.guild_id)
    # A poll that collects options keeps the settings as typed until voting opens.
    if e.rule_key == "kapproval":
        k = e.options.get("k") or e.options.get("pending_k")
        if k:
            line += f" (k = {k})"
    if e.rule_key == "phragmen":
        k = e.options.get("k") or e.options["pending_k"]
        line = _tn(e.guild_id, k, "Phragmén ({count} winner)", "Phragmén ({count} winners)",
                   count=k)
    if e.rule_key == "positional":
        points = e.options.get("points") or re.findall(r"\d+", e.options["pending_points"])
        line += _t(
            e.guild_id, " (points: {points})", points=", ".join(map(str, points))
        )
    return line


def _instructions(e: Election) -> str:
    if e.status == "closed":
        return _t(e.guild_id, "This poll is closed.")
    if e.status in ("submitting", "nominating"):
        return _t(
            e.guild_id,
            "Suggest options with the button below. The poll creator or an admin approves them.",
        )
    if e.status == "scheduled":
        return _t(
            e.guild_id,
            "Voting opens at the time shown below.",
        )
    if e.status == "draft":
        return _t(
            e.guild_id,
            "Voting isn't open yet. The poll creator or an admin opens it with `/election "
            "start`.",
        )
    spec = v.RULES[e.rule_key]
    k = e.ballot_kind
    if k == "single":
        return _t(e.guild_id, "Vote for one option.")
    if k == "veto":
        return _t(e.guild_id, "Vote against one option.")
    if k == "approval":
        if e.date_options:
            return _t(e.guild_id, "Pick every date that suits you.")
        return _t(e.guild_id, "Pick every option you approve of.")
    if e.options.get("grade_words"):
        return _t(
            e.guild_id,
            "Grade each option with a word, from **{worst}** to **{best}**.",
            worst=_grade_word(e, 0), best=_grade_word(e, v.BEST_WORD),
        )
    if k == "grades":
        return _t(
            e.guild_id,
            "Grade each option from **0** (worst) to **{max_grade}** (best).",
            max_grade=e.options.get("max_grade", 10),
        )
    # ranking
    extra = ""
    if spec.strict_only:
        extra = _t(
            e.guild_id, " Rank every option, without ties."
        )
    elif e.rule_key == "bucklin_rounds" and e.rules_version >= 1:
        extra = _t(e.guild_id, " Use `=` for ties. Options you leave out get no support from you.")
    else:
        extra = _t(e.guild_id, " Use `=` for ties. Options you leave out come last.")
    return (
        _t(
            e.guild_id,
            "Rank the options from best to worst, by number or name.",
        )
        + extra
    )


def _test_poll_notice(e: Election) -> str:
    if not e.dummy:
        return ""
    return _t(e.guild_id, "**Test poll:** one person can vote several times.") + "\n\n"


def _option_text(e: Election, name: str) -> str:
    """Show an option. A date is also shown in each reader's own time."""
    timestamp = dates.time_of(e.date_options, name)
    return _md(name) if timestamp is None else f"{_md(name)} · <t:{timestamp}:F>"


@_for_everyone
def poll_embed(e: Election) -> discord.Embed:
    spec = v.RULES[e.rule_key]
    color = (
        GOLD
        if e.status in ("submitting", "nominating", "scheduled", "draft")
        else COLOR
        if e.is_open
        else GREY
    )
    em = discord.Embed(
        title=_fit_title(e.title), color=color, description=_test_poll_notice(e) + _instructions(e)
    )
    if e.blank_ballots and e.is_open:
        em.description += "\n" + _t(
            e.guild_id,
            "You can also cast a blank ballot: it shows that you took part, without counting for "
            "or against any option.",
        )
    candidate_fields: list[list[str]] = []
    current_field: list[str] = []
    for i, candidate in enumerate(e.candidates, 1):
        line = f"`{i}.` {_option_text(e, candidate)}"
        if current_field and sum(map(len, current_field)) + len(current_field) + len(line) > 1024:
            candidate_fields.append(current_field)
            current_field = []
        current_field.append(line)
    if current_field:
        candidate_fields.append(current_field)
    if not candidate_fields:
        candidate_fields.append([_t(e.guild_id, "No options yet.")])
    for i, lines in enumerate(candidate_fields):
        name = "Options" if i == 0 else "Options (continued)"
        em.add_field(name=_t(e.guild_id, name), value="\n".join(lines), inline=False)
    if e.option_descriptions:
        em.description += "\n\n" + _t(
            e.guild_id, "Some options have a description: `/election option_info`."
        )
    em.add_field(
        name=_t(e.guild_id, "Voting method"),
        value=f"**{_rule_line(e)}**\n{_rule_blurb(spec, e.guild_id, e.rules_version)}\n"
        f"[{_t(e.guild_id, 'Wikipedia')}]({spec.wikipedia_url})",
        inline=False,
    )
    if v.rules_changed_since(e.rule_key, e.rules_version):
        em.add_field(
            name=_t(e.guild_id, "Earlier rules"),
            value=_t(
                e.guild_id,
                "This method has changed since the poll was created. The poll keeps its original "
                "rules.",
            ),
            inline=False,
        )
    if e.eligible_role_id is not None:
        em.add_field(
            name=_t(e.guild_id, "Who can vote"), value=f"<@&{e.eligible_role_id}>", inline=True
        )
    if e.quorum:
        em.add_field(
            name=_t(e.guild_id, "Quorum"),
            value=_tn(
                e.guild_id, e.quorum, "Needs {count} ballot to be valid",
                "Needs {count} ballots to be valid", count=e.quorum,
            ),
            inline=True,
        )
    footer = _t(
        e.guild_id, "Poll #{id} • Ballots: {count}", id=e.id, count=count_effective_ballots(e)
    )
    if e.closes_at and e.is_open:
        em.add_field(name=_t(e.guild_id, "Closes"), value=f"<t:{int(e.closes_at)}:R>", inline=True)
    if e.starts_at and e.status == "scheduled":
        em.add_field(
            name=_t(e.guild_id, "Starts"),
            value=f"<t:{int(e.starts_at)}:F> (<t:{int(e.starts_at)}:R>)",
            inline=True,
        )
    footer += _t(
        e.guild_id,
        " • Can be published with names"
        if e.public_ballots
        else " • Can be published without names",
    )
    seats = e.rule_key == "phragmen"
    if seats:
        footer += _t(e.guild_id, " • Ties for a seat are announced")
    elif v.breaks_ties_while_counting(e.rule_key):
        footer += _t(
            e.guild_id,
            " • Ties during the count: alphabetical order"
            if e.status == "closed" and e.tie_break_seed is None
            else " • Ties during the count: random draw when voting opens"
            if services.is_not_started(e) or services.seed_fingerprint(e)
            else " • Ties during the count: random draw at closing",
        )
    if seats or v.breaks_ties_while_counting(e.rule_key):
        fingerprint = services.seed_fingerprint(e)
        if fingerprint and e.status != "cancelled":  # never shown then
            value = _t(
                e.guild_id,
                "If a tie changes who is elected, the results say so, with what a random seed "
                "would give. It was drawn when voting opened, and is shown when the poll closes. "
                "Its SHA-256: `{fingerprint}`"
                if seats else
                "A random seed settles them. It was drawn when voting opened, and is shown when "
                "the poll closes. Its SHA-256: `{fingerprint}`",
                fingerprint=fingerprint,
            )
            if e.status == "closed":
                value += "\n" + _t(e.guild_id, "Tie-break seed: `{seed}`", seed=e.tie_break_seed)
            em.add_field(name=_t(e.guild_id, "Ties during the count"), value=value, inline=False)
    em.set_footer(text=footer)
    if e.status == "cancelled":
        em.description = (
            "~~" + em.description + "~~\n**" + _t(e.guild_id, "This poll was cancelled.") + "**"
        )
    return em


def _score_text(unit: str, score: str, guild_id: int | None, decimals: int) -> str:
    language = _language(guild_id)
    template, values = v.score_message(unit, score, language, decimals=decimals)
    return _t(guild_id, template, **{key: _num(guild_id, x) for key, x in values.items()})


def _rank_lines(outcome: v.Outcome, guild_id: int | None, shown=_md, grade_word=None) -> str:
    """Write the ranking. `grade_word` names a grade, if the poll uses words."""
    lines, pos = [], 1
    decimals = v.score_decimals((outcome.scores or {}).values())
    for level in outcome.order:
        names = ", ".join(f"**{shown(c)}**" for c in level)
        score = ""
        if outcome.scores:
            vals = {outcome.scores.get(c) for c in level}
            if len(vals) == 1 and None not in vals:
                score = vals.pop()
                text = (
                    _t(guild_id, "median grade: {grade}", grade=grade_word(int(score)))
                    if grade_word
                    else _score_text(outcome.score_unit, score, guild_id, decimals)
                )
                score = f" — {text}"
        tie = _t(guild_id, " *(tied)*") if len(level) > 1 else ""
        lines.append(f"`{pos}.` {names}{tie}{score}")
        pos += len(level)
    return "\n".join(lines)


def _round_lines(round_result: v.RoundResult, guild_id: int | None) -> list[str]:
    lines, pos = [], 1
    decimals = v.score_decimals(round_result.scores.values())
    for level in round_result.order:
        tie = _t(guild_id, " *(tied)*") if len(level) > 1 else ""
        for candidate in level:
            score = _score_text("votes", round_result.scores[candidate], guild_id, decimals)
            lines.append(f"`{pos}.` **{_md(candidate)}**{tie} — {score}")
        pos += len(level)
    return lines


def _join_chunks(parts: list[str], limit: int, separator: str = "\n") -> list[str]:
    """Join parts into as few strings as possible of at most `limit` characters each."""
    chunks: list[str] = []
    for part in parts:
        if chunks and len(chunks[-1]) + len(separator) + len(part) <= limit:
            chunks[-1] += separator + part
        else:
            chunks.append(part)
    return chunks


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


def _bar(share: float) -> str:
    """Draw a share from 0 to 1 as 10 blocks, exact to an eighth of a block."""
    eighths = round(80 * share)
    if share > 0:
        eighths = max(1, eighths)
    full, rest = divmod(eighths, 8)
    return ("█" * full + " ▏▎▍▌▋▊▉"[rest].strip()).ljust(10, "░")


def _result_chart(
    e: Election, outcome: v.Outcome, *, recompute: bool = False
) -> tuple[str, list[str]]:
    ballots = _flatten_ballots(e)

    def number(value, **how) -> str:
        return _num(e.guild_id, v.format_number(value, **how))

    def of_ballots(count, **how) -> str:
        share = _num(e.guild_id, f"{float(count / len(ballots)):.0%}")
        return f"{number(count, **how)} / {len(ballots)} ({share})"

    counts = dict.fromkeys(e.candidates, 0.0)
    if e.ballot_kind == "single":
        for choice in ballots:
            counts[choice] += 1
        label = _tn(
            e.guild_id, len(ballots), "Votes ({count} ballot)", "Votes ({count} ballots)",
            count=len(ballots),
        )
        scale = max(counts.values(), default=0)
        values = {
            candidate: of_ballots(count)
            for candidate, count in counts.items()
        }
    elif e.ballot_kind == "approval":
        for choices in ballots:
            for choice in choices:
                counts[choice] += 1
        label = _tn(
            e.guild_id, len(ballots), "Approvals ({count} ballot)", "Approvals ({count} ballots)",
            count=len(ballots),
        )
        scale = max(counts.values(), default=0)
        values = {
            candidate: of_ballots(count)
            for candidate, count in counts.items()
        }
    elif e.ballot_kind == "veto":
        for choice in ballots:
            counts[choice] += 1
        label = _tn(
            e.guild_id, len(ballots), "Votes against ({count} ballot, fewer is better)",
            "Votes against ({count} ballots, fewer is better)", count=len(ballots),
        )
        scale = max(counts.values(), default=0)
        values = {
            candidate: of_ballots(count)
            for candidate, count in counts.items()
        }
    elif e.rule_key == "majority_judgment":  # the medians that the count used
        maximum = e.options.get("max_grade", 10)
        counts = {c: Fraction(outcome.scores[c]) for c in e.candidates}
        label = _t(e.guild_id, "Median grade (out of {max_grade})", max_grade=maximum)
        if e.options.get("grade_words"):
            label = _t(e.guild_id, "Median grade")
        scale = maximum
        values = {
            candidate: _grade_word(e, int(median))
            if e.options.get("grade_words")
            else f"{number(median)} / {maximum}"
            for candidate, median in counts.items()
        }
    elif e.ballot_kind == "grades":
        for ballot in ballots:
            for candidate, grade in ballot.items():
                counts[candidate] += grade
        counts = {
            candidate: Fraction(int(total), len(ballots)) for candidate, total in counts.items()
        }
        maximum = e.options.get("max_grade", 10)
        label = _t(
            e.guild_id, "Average grade (out of {max_grade})", max_grade=maximum
        )
        scale = maximum
        decimals = v.decimals_needed(counts.values())
        values = {
            candidate: f"{number(grade, decimals=decimals, trim=False)} / {maximum}"
            for candidate, grade in counts.items()
        }
    else:
        if e.rule_key in ("irv", "two_round"):  # the chart must agree with round 1
            counted, rules_version = _ballots_to_count(e, recompute)
            counts = v.first_choices(counted, e.candidates, rules_version)
        else:
            counts = dict.fromkeys(e.candidates, Fraction())
            for ballot in ballots:
                if ballot:
                    first_choices = ballot[0]
                    for candidate in first_choices:
                        counts[candidate] += Fraction(1, len(first_choices))
        label = _tn(
            e.guild_id, len(ballots), "First choices ({count} ballot)",
            "First choices ({count} ballots)", count=len(ballots),
        )
        scale = max(counts.values(), default=0)
        decimals = v.decimals_needed(counts.values())
        values = {
            candidate: of_ballots(count, decimals=decimals)
            for candidate, count in counts.items()
        }

    reverse = e.ballot_kind != "veto"
    ordered = sorted(
        e.candidates, key=lambda candidate: -counts[candidate] if reverse else counts[candidate]
    )
    if e.rule_key == "majority_judgment":  # equal medians: the winner of the two goes first
        place = {c: i for i, level in enumerate(outcome.order) for c in level}
        ordered = sorted(e.candidates, key=place.__getitem__)
    lines = []
    for candidate in ordered:
        bar = _bar(counts[candidate] / scale if scale > 0 else 0)
        lines.append(f"{_md(candidate)}  {bar}  {values[candidate]}")
    return label, lines


def _fit_title(title: str, frame=lambda shown: shown, suffix: str = "") -> str:
    """Put a poll title in an embed title, shortening it first so that the words around it
    stay within Discord's limit, and leave room for a suffix that some pages add."""
    limit = 256 - len(suffix)
    whole = frame(_md(title))
    if len(whole) <= limit:
        return whole
    length = min(len(title), limit)
    while length and len(frame(_md(title[:length]) + "…")) > limit:
        length -= 1  # the title is cut as typed, so that no escape is cut in half
    return frame(_md(title[:length]) + "…")


# Said with the notes about a recount by the current rules
_LEFT_OUT_NOTE = ("Older ballots don't show which options were left out, so several options "
                  "tied for last are treated as left out.")


def _rules_note(e: Election, recompute: bool) -> str:
    """Say which rules counted a poll, if the method has changed since the poll was created."""
    if not v.rules_changed_since(e.rule_key, e.rules_version):
        if not recompute:
            return ""
        return _t(e.guild_id, "This method hasn't changed since the poll was created.") + "\n\n"
    if not recompute:
        return _t(
            e.guild_id,
            "This method has changed since the poll was created. This is the result with the "
            "original rules. To count again with the current ones, use `/election results` with "
            "`recompute`.",
        ) + "\n\n"
    note = _t(
        e.guild_id,
        "**Counted again with the current rules.** The poll's official result hasn't changed.",
    )
    if e.rule_key == "bucklin_rounds":
        note += " " + _t(e.guild_id, _LEFT_OUT_NOTE)
    return note + "\n\n"


def _lower_places_notice(e: Election, outcome: v.Outcome) -> list[str]:
    # Without a seed, ties were settled by alphabetical order: nothing was drawn.
    if not outcome.lower_places_drawn or e.tie_break_seed is None:
        return []
    return [_t(e.guild_id, "Some places below the winner were settled by random draw.")]


def _grade_counts(e: Election, outcome: v.Outcome) -> list[str]:
    """Say how many people gave each word to each option, best option and best word first."""
    ballots, lines = _flatten_ballots(e), []
    for name in (name for level in outcome.order for name in level):
        given = [ballot[name] for ballot in ballots]
        counts = ", ".join(
            f"{_grade_word(e, grade)} ({given.count(grade)})" for grade in sorted(set(given))[::-1]
        )
        lines.append(f"**{_md(name)}**{_t(e.guild_id, ': ')}{counts}")
    return lines


def _missed_quorum(e: Election, *, result: bool = True) -> str:
    """Return the lines that open the results if too few people voted, or an empty text."""
    cast = count_effective_ballots(e)
    if not e.quorum or cast >= e.quorum:
        return ""
    return _t(
        e.guild_id,
        "**Quorum not reached: {count} of {quorum}.** This result is only indicative."
        if result
        else "**Quorum not reached: {count} of {quorum}.**",
        count=cast, quorum=e.quorum,
    ) + "\n"


def _turnout(e: Election) -> str | None:
    """Compare the ballots with the members who had the poll's role when it closed."""
    if not e.role_members or e.dummy or e.eligible_role_id is None:
        return None
    cast = count_effective_ballots(e)
    share = cast / e.role_members
    text = _tn(
        e.guild_id, cast, "{count} ballot for {members} members with <@&{role}>",
        "{count} ballots for {members} members with <@&{role}>",
        count=cast, members=e.role_members, role=e.eligible_role_id,
    )
    if share <= 1:  # some may have lost the role after voting
        text += f" ({_num(e.guild_id, f'{share:.0%}')})"
    return text


def _ballot_total(e: Election) -> str:
    ballots = effective_ballots(e)
    blank = sum(v.is_blank(ballot) for _, ballot in ballots)
    total = str(len(ballots))
    if blank:
        total = _tn(e.guild_id, blank, "{count}, including {blank} blank",
                    "{count}, including {blank} blank ones", count=len(ballots), blank=blank)
    if e.quorum:
        total += "\n" + _t(e.guild_id, "Quorum: {quorum}", quorum=e.quorum)
    return total


def _seats_lines(e: Election, outcome: v.Outcome, shown=None) -> list[str]:
    """Say who is elected, for a method with several winners."""
    seats, shown = outcome.seats, shown or _md
    if seats.empty == seats.count:
        return [_t(e.guild_id, "Nobody is elected: no option was approved.")]

    def names(options: list[str]) -> str:
        return ", ".join(f"**{shown(option)}**" for option in options)

    lines = []
    if seats.elected:
        lines.append(_tn(e.guild_id, len(seats.elected), "Elected: {options}.",
                         "Elected ({count}): {options}.", count=len(seats.elected),
                         options=names(seats.elected)))
    for tie in seats.ties:
        text = _tn(e.guild_id, tie.seats, "Tied for {count} seat: {options}.",
                   "Tied for {count} seats: {options}.", count=tie.seats,
                   options=names(tie.options))
        if not tie.any_of_them:
            text += " " + _t(e.guild_id, "Not every combination of them is possible.")
        lines.append(text)
    if seats.tied and sum(map(len, lines)) + len(names(seats.drawn)) > 3000:
        # Naming options twice could pass Discord's limit of 4096 characters.
        lines.append(_t(e.guild_id, "If you need to decide now, **Show the count** under the "
                                    "results tells what the draw gives."))
    elif seats.tied:
        lines.append(_draw_text(
            e, "If you need to decide now, the random draw gives {options} (seed `{seed}`).",
            "If you need to decide now, the alphabetical order gives {options}.",
            options=names(seats.drawn),
        ))
    if seats.unchecked:
        lines.append(_draw_text(
            e, "There were too many ties to check whether they change who is elected. They were "
               "settled by random draw (seed `{seed}`).",
            "There were too many ties to check whether they change who is elected. They were "
            "settled by alphabetical order.",
        ))
    if seats.empty:
        lines.append(_tn(
            e.guild_id, seats.empty, "{count} seat stays empty, as no other option was approved.",
            "{count} seats stay empty, as no other option was approved.", count=seats.empty,
        ))
    return lines


def _seats_note(e: Election, outcome: v.Outcome) -> list[str]:
    """Explain why an option can be elected with fewer approvals than another that isn't."""
    seats, approvals = outcome.seats, {c: int(n) for c, n in outcome.scores.items()}
    others = [approvals[c] for c in e.candidates
              if c in approvals and c not in seats.elected and c not in seats.tied]
    chosen = [approvals[c] for c in (*seats.elected, *seats.tied)]
    if not others or not chosen or min(chosen) >= max(others):
        return []
    return [_t(e.guild_id, "An option can be elected with fewer approvals than another: each seat "
                           "goes to the option whose supporters have had the least so far.")]


def results_embed(e: Election, outcome: v.Outcome, *, recompute: bool = False) -> discord.Embed:
    if outcome.error:
        voted = count_effective_ballots(e)
        return discord.Embed(
            title=_fit_title(e.title, lambda title: title + _t(e.guild_id, ": no result")),
            color=GREY,
            description=_missed_quorum(e, result=False) + (
                _t(e.guild_id, "Every ballot is blank. Ballots: {count}.", count=voted)
                if outcome.error == v.NO_BALLOTS and voted
                else _t(e.guild_id, "Nobody voted.")
                if outcome.error == v.NO_BALLOTS
                else _t(e.guild_id, "The count failed: {error}", error=outcome.error)
            ),
        )
    quorum = _missed_quorum(e)
    if outcome.seats:
        head = "\n".join(_seats_lines(e, outcome, functools.partial(_option_text, e))
                         + _seats_note(e, outcome))
    elif len(outcome.winners) == 1:
        head = _t(
            e.guild_id, "Result: **{winner}**", winner=_option_text(e, outcome.winners[0])
        )
    else:
        head = _t(
            e.guild_id,
            "Tie between {winners}.",
            winners=", ".join(f"**{_option_text(e, w)}**" for w in outcome.winners),
        )
    if outcome.tie_break_decided:
        head += "\n" + (
            _t(
                e.guild_id,
                "A tie during the count decided this result. It was settled by random draw "
                "(seed `{seed}`).",
                seed=e.tie_break_seed,
            )
            if e.tie_break_seed is not None
            else _t(
                e.guild_id,
                "A tie during the count decided this result. It was settled by alphabetical "
                "order.",
            )
        )
    em = discord.Embed(
        title=_fit_title(
            e.title,
            lambda title: f"{title}{_t(e.guild_id, ': ')}{_t(e.guild_id, 'Results')}",
            _t(e.guild_id, " (continued)"),
        ),
        description=_test_poll_notice(e) + _rules_note(e, recompute) + quorum + head,
        color=GOLD,
    )
    ranking_label = "Full ranking (indicative)" if quorum else "Full ranking"
    shown = functools.partial(_option_text, e)
    words = e.options.get("grade_words")
    grade_word = functools.partial(_grade_word, e) if words else None
    if not outcome.seats:  # nothing ranks the options that aren't elected
        ranking = _rank_lines(outcome, e.guild_id, shown, grade_word).splitlines()
        if outcome.ranking_note:
            ranking.append(_t(e.guild_id, outcome.ranking_note))
        _add_chunked_lines(
            em,
            _t(e.guild_id, ranking_label),
            ranking + _lower_places_notice(e, outcome),
            _t(e.guild_id, "Full ranking (continued)"),
        )
    round_labels = {
        "first_round": "Round 1: first choices",
        "runoff": "Round 2: runoff between the top two",
    }
    for round_result in outcome.rounds:
        _add_chunked_lines(
            em,
            _t(e.guild_id, round_labels[round_result.stage]),
            _round_lines(round_result, e.guild_id),
            _t(e.guild_id, "Round results (continued)"),
        )
    chart_label, chart_lines = _result_chart(e, outcome, recompute=recompute)
    _add_chunked_lines(
        em, chart_label, chart_lines, _t(e.guild_id, "Chart (continued)")
    )
    if words:
        _add_chunked_lines(
            em, _t(e.guild_id, "Grades given"), _grade_counts(e, outcome),
            _t(e.guild_id, "Grades given (continued)"),
        )
    em.add_field(name=_t(e.guild_id, "Voting method"), value=_rule_line(e), inline=True)
    em.add_field(name=_t(e.guild_id, "Ballots"), value=_ballot_total(e), inline=True)
    turnout = _turnout(e)
    if turnout:
        em.add_field(name=_t(e.guild_id, "Turnout"), value=turnout, inline=True)
    em.add_field(
        name=_t(e.guild_id, "Publishing ballots"),
        value=_t(
            e.guild_id,
            "`/election ballots` publishes them, with or without names."
            if e.public_ballots
            else "`/election ballots` publishes them without names.",
        ),
        inline=False,
    )
    if len(outcome.winners) > 1 and not outcome.seats:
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
        title = (embed.title or "")[:256]
        if continued:
            suffix = _t(guild_id, " (continued)")
            if len(title) + len(suffix) > 256:
                title = title[:255 - len(suffix)].rstrip("\\…") + "…"
            title += suffix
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


def _comparison_rules_note(e: Election, recompute: bool) -> str:
    """Say which rules a comparison uses, if the poll was created under other ones."""
    if e.rules_version == v.CURRENT_RULES:
        return ""
    if not recompute:
        return _t(
            e.guild_id,
            "This comparison uses the earlier rules, from when the poll was created. To compare "
            "with the current ones, use `/election results` with `compare` and `recompute`.",
        ) + "\n\n"
    note = _t(
        e.guild_id,
        "This comparison uses the current rules, not those from when the poll was created.",
    )
    return note + " " + _t(e.guild_id, _LEFT_OUT_NOTE) + "\n\n"


def compare_embed(
    e: Election, results: dict[str, v.Outcome], *, recompute: bool = False
) -> discord.Embed:
    by_winner: dict[str, list[str]] = {}
    winners_of: dict[str, list[str]] = {}
    errors: list[str] = []  # apart from by_winner, as an option can be named like any heading
    for label, o in results.items():
        spec = next((spec for spec in v.RULES.values() if spec.label == label), None)
        if spec is None:
            label = _t(e.guild_id, label)
        elif spec.key == e.rule_key and spec.needs:
            label = _rule_line(e)  # with its settings
        else:
            label = _rule_label(spec, e.guild_id)
        if o.error:
            errors.append(label)
            continue
        winners = [_md(winner) for winner in o.winners]
        key = " / ".join(winners) + (_t(e.guild_id, " (tie)") if len(o.winners) > 1 else "")
        winners_of[key] = winners
        by_winner.setdefault(key, []).append(label + (" ⚖️" if o.tie_break_decided else ""))
    em = discord.Embed(
        title=_fit_title(
            e.title,
            lambda title: _t(e.guild_id, "Comparison of voting methods: {title}", title=title),
            _t(e.guild_id, " (continued)"),
        ),
        color=COLOR,
    )
    distinct = len(by_winner)
    if distinct == 0:
        em.description = _t(e.guild_id, "None of the methods gave a result.")
    elif distinct == 1:
        em.description = _t(e.guild_id, "Every method gives the same result.")
    else:
        em.description = _t(
            e.guild_id, "The methods give **{count}** different results:", count=distinct
        )
    em.description = _comparison_rules_note(e, recompute) + em.description
    if any(o.tie_break_decided for o in results.values()):
        em.description += "\n" + _t(
            e.guild_id, "⚖️ = decided by a tie-break during the count."
        )
    for winner, rules in sorted(by_winner.items(), key=lambda kv: -len(kv[1])):
        name = f"{winner}  ({len(rules)})"
        lines = [f"• {r}" for r in rules]
        if len(name) > 256:  # Discord's limit: list the tied options in the value instead
            winners = winners_of[winner]
            name = f"{_t(e.guild_id, '{count}-way tie', count=len(winners))}  ({len(rules)})"
            lines = _join_chunks(winners, 1024, " / ") + lines
        em.add_field(name=name, value="\n".join(lines), inline=False)
    if errors:
        em.add_field(
            name=f"⚠️ {_t(e.guild_id, 'error')}  ({len(errors)})",
            value="\n".join(f"• {r}" for r in errors),
            inline=False,
        )
    return em


# ============================================================================
# Voting UI
# ============================================================================
async def _cancel_refresh(e: Election):
    """Stop a scheduled refresh, whose outdated edit could land after a newer one."""
    task = _refresh_tasks.get(e.id)
    if task is not None and task is not asyncio.current_task():
        _refresh_tasks.pop(e.id)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# Polls whose message is out of date: how many updates failed, and when to try again.
_outdated_messages: dict[int, tuple[int, float]] = {}
# One update at a time for each poll, so that an older one can't land last.
_message_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


async def _refresh_poll_message(bot: commands.Bot, e: Election):
    """Update a poll's message. If this fails, `auto_close` tries again."""
    if not e.message_id:
        return
    await _cancel_refresh(e)
    lock = _message_locks.setdefault(e.id, asyncio.Lock())
    async with lock:
        await _update_poll_message(bot, e)


async def _update_poll_message(bot: commands.Bot, e: Election):
    try:
        channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
        # Not fetched first: that would be a second request for each update.
        message = channel.get_partial_message(e.message_id)
        await message.edit(embed=poll_embed(e), view=poll_view(e))
    except discord.NotFound as exc:
        _outdated_messages.pop(e.id, None)
        log.warning("The poll message of election %s no longer exists: %s", e.id, exc)
    except DISCORD_ERRORS as exc:
        failures, retry_at = _outdated_messages.get(e.id, (0, 0))
        now = time.time()
        if now >= retry_at:  # votes also update the message: they must not lengthen the wait
            delay = min(3600, 20 * 2 ** min(failures, 10))
            _outdated_messages[e.id] = (failures + 1, now + delay)
        log.warning("Couldn't update poll message for election %s: %s", e.id, exc)
    else:
        _outdated_messages.pop(e.id, None)


def _mark_messages_outdated():
    """Update polls once at startup: the bot may have stopped between a change and its message."""
    yesterday = time.time() - 86400
    for e in store.elections.values():
        active = e.is_open or services.is_not_started(e)
        if e.message_id and (active or (e.closed_at or 0) > yesterday):
            _outdated_messages[e.id] = (0, 0)


def _refresh_outdated_messages(bot: commands.Bot, limit: int = 20):
    now = time.time()
    due = [number for number, (_, retry_at) in _outdated_messages.items() if retry_at <= now]
    for election_id in due[:limit]:
        e = store.get(election_id)
        if e is None:
            _outdated_messages.pop(election_id)
        elif not _is_refreshing(e):
            _start_refresh(bot, e)


# Held while a poll's results are posted: deleting the poll waits for it.
_publish_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


async def _publish_results(bot: commands.Bot, e: Election, outcome: v.Outcome):
    """Post the results, from the first page not posted yet.

    If this fails, `pending_results_page` stays set and `auto_close` tries again.
    """
    lock = _publish_locks.setdefault(e.id, asyncio.Lock())
    async with lock:
        await _post_results(bot, e, outcome)


@_for_everyone
async def _post_results(bot: commands.Bot, e: Election, outcome: v.Outcome):
    try:
        pages = _result_pages(results_embed(e, outcome), e.guild_id)
        channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
        first = e.pending_results_page or 0
        for number, embed in enumerate(pages[first:], first + 1):
            if store.get(e.id) is None:  # deleted during the count
                return
            # With the same nonce, Discord ignores a page sent again after a lost answer. Discord
            # compares it in all channels, and a restored database can give a number again.
            buttons = _results_view(e, outcome) if number == len(pages) else {}
            await channel.send(embed=embed, nonce=f"r{e.message_id or e.id}-{number}", **buttons)
            e.pending_results_page = number if number < len(pages) else None
            await _save_published(e)  # a page must not be posted again after a restart
        e.pending_results_page = None
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't publish results for election %s: %s", e.id, exc)
    await _save_published(e)


async def _save_published(e: Election):
    try:
        await store.save(e)
    except Exception:
        # The next successful save records it.
        log.exception("Couldn't save that results were published for election %s", e.id)


_refresh_tasks: dict[int, asyncio.Task] = {}
# Polls that changed while their refresh was already running.
_refresh_again: set[int] = set()


def _is_refreshing(e: Election) -> bool:
    return e.id in _refresh_tasks and not _refresh_tasks[e.id].done()


def schedule_refresh(bot: commands.Bot, e: Election):
    """Debounced: at most one message edit every few seconds per election."""
    if not e.is_open and not services.is_not_started(e):
        return
    if _is_refreshing(e):
        _refresh_again.add(e.id)
        return
    _start_refresh(bot, e)


def _start_refresh(bot: commands.Bot, e: Election):
    async def later():
        try:
            again = True
            while again:
                await asyncio.sleep(4)
                _refresh_again.discard(e.id)
                if store.get(e.id) is None:
                    return
                await _refresh_poll_message(bot, e)
                again = e.id in _refresh_again
        finally:
            if _refresh_tasks.get(e.id) is task:
                _refresh_tasks.pop(e.id, None)

    task = asyncio.create_task(later())
    _refresh_tasks[e.id] = task


def _not_open_text(e: Election) -> str:
    if services.is_not_started(e):
        return _t(e.guild_id, "Voting isn't open yet.")
    if e.status == "cancelled":
        return _t(e.guild_id, "This poll was cancelled.")
    return _t(e.guild_id, "This poll is closed.")


async def _poll_or_reply(interaction: discord.Interaction, election_id: int) -> Election | None:
    """Return the poll of an open menu, or say that it was deleted in the meantime."""
    e = store.get(election_id)
    if e is None:
        await interaction.response.send_message(
            _t(interaction.guild_id, "Poll not found."), ephemeral=True
        )
    return e


async def _refuse_over_limit(
    interaction: discord.Interaction, e: Election, ballot_owner: str | None = None
) -> bool:
    if not services.ballot_limit_reached(e, str(interaction.user.id), ballot_owner):
        return False
    await interaction.response.send_message(
        _t(
            e.guild_id,
            "You can cast at most {limit} ballots in a test poll, proxies included.",
            limit=services.MAX_TEST_BALLOTS,
        ),
        ephemeral=True,
    )
    return True


# One ballot at a time for each voter, so that undoing one can't undo another.
_ballot_locks: weakref.WeakValueDictionary[tuple[int, int], asyncio.Lock] = (
    weakref.WeakValueDictionary()
)


async def _save_ballot(
    interaction: discord.Interaction,
    e: Election,
    data,
    ballot_owner: str | None = None,
) -> bool:
    """Check and save a ballot. If this returns False, the voter has been told why."""
    lock = _ballot_locks.setdefault((e.id, interaction.user.id), asyncio.Lock())
    async with lock:
        return await _check_and_save_ballot(interaction, e, data, ballot_owner)


async def _check_and_save_ballot(
    interaction: discord.Interaction, e: Election, data, ballot_owner: str | None
) -> bool:
    if not services.accepts_votes(e):
        await interaction.response.send_message(_not_open_text(e), ephemeral=True)
        return False
    user_id = str(interaction.user.id)
    if ballot_owner is not None:
        refusal = await _proxy_giver_refusal(interaction, e, ballot_owner)
        # Asking Discord takes time: the poll may have closed since.
        if not services.accepts_votes(e):
            await interaction.response.send_message(_not_open_text(e), ephemeral=True)
            return False
        if e.procurations.get(ballot_owner) != user_id:
            await interaction.response.send_message(
                _t(e.guild_id, "You no longer have this person's proxy."),
                ephemeral=True,
            )
            return False
        if refusal:
            await interaction.response.send_message(
                refusal, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
            return False
        if await _refuse_over_limit(interaction, e, ballot_owner):
            return False
        return await _store_ballot(interaction, e, data, ballot_owner)
    # The voter may have given their proxy after opening this menu.
    if user_id in e.procurations:
        await interaction.response.send_message(
            _t(e.guild_id, "Take back your proxy before voting yourself."), ephemeral=True
        )
        return False
    if not _is_eligible(interaction, e):
        await interaction.response.send_message(
            _not_eligible_text(e), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )
        return False
    if await _refuse_over_limit(interaction, e):
        return False
    return await _store_ballot(interaction, e, data)


_undoable_saves = 0


@contextlib.contextmanager
def _undoable_save():
    """Mark a save whose change is undone if it fails, for `_saves_settled`."""
    global _undoable_saves
    _undoable_saves += 1
    try:
        yield
    finally:
        _undoable_saves -= 1


async def _saves_settled():
    """Wait until no change can be undone.

    Erasing someone from a poll that then reopens would let them vote twice.
    """
    while _undoable_saves:
        await asyncio.sleep(0.05)


async def _store_ballot(
    interaction: discord.Interaction, e: Election, data, ballot_owner: str | None = None
) -> bool:
    try:
        with _undoable_save():
            undo = services.put_ballot(e, str(interaction.user.id), data, ballot_owner)
            try:
                await store.save(e)
            except Exception:
                undo()
                raise
    except Exception:
        log.exception("Couldn't save a ballot of election %s", e.id)
        schedule_refresh(interaction.client, e)  # the poll may show this ballot in its count
        await interaction.response.send_message(
            _t(e.guild_id, "The ballot couldn't be saved, so nothing changed. Please try again."),
            ephemeral=True,
        )
        return False
    schedule_refresh(interaction.client, e)
    return True


def describe_ballot(e: Election, data, name=_md) -> str:
    if v.is_blank(data):
        return _t(e.guild_id, "**Blank ballot**")
    k = e.ballot_kind
    data = v.in_poll_order(k, data, e.candidates)  # older ballots kept the order as typed
    if k in ("single", "veto"):
        return _t(
            e.guild_id, "Vote against: **{choice}**" if k == "veto" else "Vote: **{choice}**", choice=name(data)
        )
    if k == "approval":
        approved = ", ".join(f"**{name(c)}**" for c in data) if data else _t(e.guild_id, "*none*")
        return _t(e.guild_id, "Approved: {choices}", choices=approved)
    if k == "grades":
        colon = _t(e.guild_id, ": ")
        if e.options.get("grade_words"):
            data = {c: _grade_word(e, grade) for c, grade in data.items()}
        return "\n".join(f"• {name(c)}{colon}**{g}**" for c, g in data.items())
    ranking = " > ".join(" = ".join(f"**{name(c)}**" for c in level) for level in data)
    missing = v.left_out(data, e.candidates)
    if missing:
        ranking += _t(
            e.guild_id,
            " (left out: {options})",
            options=", ".join(f"**{name(c)}**" for c in missing),
        )
    return ranking


def _own_ballot(e: Election, data) -> str:
    """Describe a ballot in a private message, by option numbers if the names don't fit."""
    text = describe_ballot(e, data)
    if len(text) <= 1500:  # the messages around it stay below 2,000
        return text
    numbers = {c: str(i) for i, c in enumerate(e.candidates, 1)}
    by_number = describe_ballot(e, data, name=lambda c: numbers.get(c, "?"))
    return _t(e.guild_id, "By option number: {ballot}", ballot="\n" + by_number)


async def _report_failure(interaction: discord.Interaction, error: Exception, where: str):
    """Tell someone that their command, click or form failed.

    What they typed can be a ballot, and error messages can repeat it: log neither.
    """
    # These say what Discord, the database or the disk refused, not what was typed.
    safe = (discord.HTTPException, sqlite3.Error, OSError)
    detail = f" {error}" if isinstance(error, safe) else ""
    log.error(
        "%s failed: %s%s\n%s",
        where,
        type(error).__name__,
        detail,
        "".join(traceback.format_tb(error.__traceback__)),
    )
    text = _t(interaction.guild_id, "Something went wrong. Please try again.")
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't tell someone about a failure: %s", exc)


def _explain_failures(callback):
    """For the callbacks of persistent buttons: discord.py only logs their errors.

    Also answers in the member's language, as `_Menu`, `_Form` and `_CommandTree` do.
    """

    @functools.wraps(callback)
    async def wrapper(self, interaction: discord.Interaction):
        _answer_in_language_of(interaction)
        try:
            await callback(self, interaction)
        except Exception as error:
            await _report_failure(interaction, error, type(self).__name__)

    return wrapper


class _Menu(discord.ui.View):
    """A private menu. It explains its failures, and is disabled once it expires.

    Call `stop` when the menu is replaced or removed, or it would come back when it expires.
    """

    def __init__(self, guild_id: int | None):
        super().__init__(timeout=300)
        self.guild_id = guild_id
        self.language = _reader.get()
        self.edit_message = None

    def sent_by(self, interaction: discord.Interaction):
        """Remember how to edit the message that carries this menu."""
        self.edit_message = interaction.edit_original_response
        return self

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        _answer_in_language_of(interaction)
        if interaction.message is not None:
            # Discord accepts edits for 15 minutes after a click: use the latest one.
            self.edit_message = functools.partial(
                interaction.followup.edit_message, interaction.message.id
            )
        return True

    async def on_error(self, interaction: discord.Interaction, error: Exception, item):
        await _report_failure(interaction, error, type(self).__name__)

    def expire(self) -> dict:
        """Disable the menu. Return what to change in its message."""
        expired = _t(self.guild_id, "This menu has expired. Open it again.")
        explained = False
        for item in self.children:
            item.disabled = True
            if hasattr(item, "placeholder"):
                item.placeholder = expired
                explained = True
            for option in getattr(item, "options", []):
                option.default = False  # Discord hides the placeholder behind a choice
        return {"view": self} if explained else {"content": expired, "view": None}

    async def on_timeout(self):
        if self.edit_message is None:
            return
        try:
            with _in_language(self.language):
                changes = self.expire()
            await self.edit_message(**changes)
        except DISCORD_ERRORS as exc:
            log.info("Couldn't disable an expired menu: %s", exc)


class _Form(discord.ui.Modal):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        _answer_in_language_of(interaction)
        return True

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await _report_failure(interaction, error, type(self).__name__)


def _represented(ballot_owner: str | None, menu: "ProxyBallotView | None") -> str | None:
    """Return the name of the voter a proxy ballot is for, or None for one's own ballot."""
    if ballot_owner is None:
        return None
    return menu.giver_labels.get(ballot_owner, ballot_owner) if menu else ballot_owner


def _form_title(e: Election, own_title: str, name: str | None) -> str:
    """Name a ballot form in 45 characters, cutting the poll's title before the voter's name."""
    if name is None:
        return own_title[:45]
    title = _t(e.guild_id, "For {name}: {title}", name=name, title=e.title)
    return title if len(title) <= 45 else title[:44] + "…"


def _abstain_button(e: Election, callback, row: int | None = None) -> discord.ui.Button:
    button = discord.ui.Button(
        label=_t(e.guild_id, "Cast a blank ballot"), style=discord.ButtonStyle.secondary, row=row
    )
    button.callback = callback
    return button


class _ChoiceMenu(_Menu):
    """A menu that saves a ballot as soon as options are picked."""

    abstaining = False  # a double click must not cast two ballots in a test poll

    async def on_abstain(self, interaction: discord.Interaction):
        if self.abstaining:
            return await interaction.response.defer()
        self.abstaining = True
        try:
            await self._abstain(interaction)
        finally:
            self.abstaining = self.is_finished()  # it stops once the ballot is saved

    async def _abstain(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        ballot = v.blank_ballot()
        if await _save_ballot(interaction, e, ballot, self.ballot_owner):
            name = _represented(self.ballot_owner, self.menu)
            await interaction.response.edit_message(
                content=_menu_saved_text(e, ballot, name), view=None
            )
            self.stop()
            await _update_proxy_menu(self.ballot_owner, self.menu)


class PickOneView(_ChoiceMenu):
    def __init__(self, e: Election, ballot_owner: str | None = None, menu=None):
        super().__init__(e.guild_id)
        self.election_id = e.id
        self.ballot_owner = ballot_owner
        self.menu = menu
        placeholder = _t(
            e.guild_id,
            "Vote against an option…"
            if e.ballot_kind == "veto"
            else "Vote for an option…",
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
        if e.blank_ballots:
            self.add_item(_abstain_button(e, self.on_abstain))

    async def on_select(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        choice = e.candidates[int(self.select.values[0])]
        if await _save_ballot(interaction, e, choice, self.ballot_owner):
            name = _represented(self.ballot_owner, self.menu)
            ballot = _own_ballot(e, choice)
            await interaction.response.edit_message(
                content=_t(
                    e.guild_id,
                    "Ballot saved. {ballot}\nVote again to add another ballot."
                    if e.dummy
                    else "Ballot saved. {ballot}\nPress **Vote** again to change it.",
                    ballot=ballot,
                )
                if name is None
                else _t(
                    e.guild_id,
                    "Ballot for {name} saved. {ballot}\nPress **Vote** again to change it.",
                    name=_md(name),
                    ballot=ballot,
                ),
                view=None,
            )
            self.stop()
            await _update_proxy_menu(self.ballot_owner, self.menu)


class ApprovalView(_ChoiceMenu):
    def __init__(
        self,
        e: Election,
        current: list[str] | None,
        ballot_owner: str | None = None,
        menu=None,
    ):
        super().__init__(e.guild_id)
        self.election_id = e.id
        self.ballot_owner = ballot_owner
        self.menu = menu
        current = [] if v.is_blank(current) else current or []
        self.select = discord.ui.Select(
            placeholder=_t(e.guild_id, "Pick every option you approve of…"),
            min_values=0,
            max_values=len(e.candidates),
            options=[
                discord.SelectOption(label=c[:100], value=str(i), default=c in current)
                for i, c in enumerate(e.candidates)
            ],
        )
        self.select.callback = self.on_select
        self.add_item(self.select)
        if e.blank_ballots:
            self.add_item(_abstain_button(e, self.on_abstain))

    async def on_select(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        data = [e.candidates[int(i)] for i in sorted(self.select.values, key=int)]
        if await _save_ballot(interaction, e, data, self.ballot_owner):
            name = _represented(self.ballot_owner, self.menu)
            ballot = _own_ballot(e, data)
            await interaction.response.edit_message(
                content=_t(
                    e.guild_id,
                    "Ballot saved. {ballot}\nVote again to add another ballot."
                    if e.dummy
                    else "Ballot saved. {ballot}\nUse the menu again to change it.",
                    ballot=ballot,
                )
                if name is None
                else _t(
                    e.guild_id,
                    "Ballot for {name} saved. {ballot}\nUse the menu again to change it.",
                    name=_md(name),
                    ballot=ballot,
                ),
                view=ApprovalView(e, data, self.ballot_owner, self.menu).sent_by(interaction),
            )
            self.stop()
            await _update_proxy_menu(self.ballot_owner, self.menu)


async def _update_proxy_menu(ballot_owner: str | None, menu: "ProxyBallotView | None"):
    """After a proxy ballot is saved, update the menu it was chosen from."""
    if ballot_owner is not None and menu is not None:
        await menu.update()


def _form_saved_text(e: Election, ballot, name: str | None) -> str:
    """Confirm a ballot typed in a form, naming the voter if it was cast by proxy."""
    ballot = _own_ballot(e, ballot)
    if name is None:
        return _t(e.guild_id, "Ballot saved.\n{ballot}", ballot=ballot)
    return _t(e.guild_id, "Ballot for {name} saved.\n{ballot}", name=_md(name), ballot=ballot)


def _numbered_options(e: Election) -> discord.ui.TextDisplay:
    """List the options in a form, which can cover the poll on a phone."""
    lines = (f"`{i}.` {_md(c)}" for i, c in enumerate(e.candidates, 1))
    return discord.ui.TextDisplay("\n".join(lines)[:4000])  # Discord's limit


class CorrectView(_Menu):
    """Under a refused ballot, a button to correct the typed text instead of starting over.

    That text is a ballot: it is forgotten as soon as this menu is done.
    """

    def __init__(
        self,
        e: Election,
        form: type,
        text: str,
        ballot_owner: str | None = None,
        menu=None,
        opener: "RankingView | None" = None,
    ):
        super().__init__(e.guild_id)
        self.opener = opener  # the clicking menu that the form was opened from
        self.election_id = e.id
        self.form = form
        self.text = text
        self.abstain = False  # whether a blank ballot sent from here couldn't be saved
        self.ballot_owner = ballot_owner
        self.menu = menu
        self.opened = []  # forms showing the text
        button = discord.ui.Button(
            label=_t(e.guild_id, "Correct my ballot"), style=discord.ButtonStyle.primary
        )
        button.callback = self.on_correct
        self.add_item(button)

    async def on_correct(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        user_id = str(interaction.user.id)
        refusal = None
        if not services.accepts_votes(e):
            refusal = _not_open_text(e)
        elif self.ballot_owner is None:
            if user_id in e.procurations:
                refusal = _t(e.guild_id, "Take back your proxy before voting yourself.")
        elif e.procurations.get(self.ballot_owner) != user_id:
            refusal = _t(e.guild_id, "You no longer have this person's proxy.")
        if refusal:
            return await interaction.response.send_message(refusal, ephemeral=True)
        opener = {} if self.opener is None else {"opener": self.opener}
        form = self.form(
            e, None, self.ballot_owner, self.menu, text=self.text, correcting=self, **opener
        )
        self.opened.append(form)
        await interaction.response.send_modal(form)

    def forget(self):
        self.text, self.abstain = None, False
        for form in self.opened:
            form.field.default = None
            form.field._value = None  # discord.py keeps a second copy
        self.opened.clear()

    def stop(self):
        self.forget()
        super().stop()

    async def on_timeout(self):
        self.forget()
        await super().on_timeout()


async def _answer_form(
    interaction: discord.Interaction,
    correcting: CorrectView | None,
    content: str,
    view: CorrectView | None = None,
):
    """Answer a ballot form. After a correction, replace the earlier error and its button."""
    if view is not None:
        view.sent_by(interaction)
    if correcting is not None:
        await interaction.response.edit_message(content=content, view=view)
        correcting.stop()  # last: if the answer fails, the button still has the text
    elif view is not None:
        await interaction.response.send_message(content, view=view, ephemeral=True)
    else:
        await interaction.response.send_message(content, ephemeral=True)


class RankingModal(_Form):
    def __init__(
        self,
        e: Election,
        current,
        ballot_owner: str | None = None,
        menu=None,
        *,
        text: str | None = None,
        correcting: CorrectView | None = None,
        opener: "RankingView | None" = None,
    ):
        name = _represented(ballot_owner, menu)
        super().__init__(
            title=_form_title(e, _t(e.guild_id, "Rank: {title}", title=e.title), name)
        )
        self.opener = opener
        self.election_id = e.id
        self.ballot_owner = ballot_owner
        self.menu = menu
        self.correcting = correcting
        self.add_item(_numbered_options(e))
        default = describe_plain_ranking(current, e.candidates) if current else ""
        if text is not None:
            default = text
        self.field = discord.ui.TextInput(
            label=_t(e.guild_id, "Best to worst, = for ties")[:45],
            style=discord.TextStyle.paragraph,
            # No example with numbers if DOVE would refuse some of them.
            placeholder=None if v.has_unclear_numbers(e.candidates)
            else _t(e.guild_id, "e.g.  2 > 1 = 3 > 4"),
            default=default,
            required=True,
            max_length=4000,  # for full names; Discord may count UTF-16 units
        )
        self.add_item(self.field)

    async def on_submit(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        spec = v.RULES[e.rule_key]
        typed = self.field.value
        if self.correcting is not None:
            self.correcting.text = typed  # keep the latest text, in case the save fails
        try:
            ranking = v.parse_ranking(
                typed, e.candidates, spec.strict_only, listed_only=e.rules_version >= 1
            )
        except v.BallotError as err:
            error = i18n.ballot_error(err, _language(e.guild_id))
            text = _t(
                e.guild_id,
                "{error}\nExample: `{example}`",
                error=error,
                example=_example_ranking(e),
            )
            view = CorrectView(e, type(self), typed, self.ballot_owner, self.menu, self.opener)
            # With full names, the example may not fit in a message.
            return await _answer_form(
                interaction, self.correcting, text if len(text) <= 2000 else error[:2000], view
            )
        if await _save_ballot(interaction, e, ranking, self.ballot_owner):
            name = _represented(self.ballot_owner, self.menu)
            if self.opener is None:
                await _answer_form(
                    interaction, self.correcting, _form_saved_text(e, ranking, name)
                )
            else:
                # The clicking menu holds an older draft: the confirmation takes its place.
                self.opener.close()
                saved = _menu_saved_text(e, ranking, name)
                if self.correcting is None:
                    await interaction.response.edit_message(content=saved, view=None)
                else:
                    await _answer_form(
                        interaction, self.correcting, _form_saved_text(e, ranking, name)
                    )
                    await self.opener.replace(saved)
            await _update_proxy_menu(self.ballot_owner, self.menu)


def _example_ranking(e: Election) -> str:
    return describe_plain_ranking([[c] for c in e.candidates], e.candidates)


def _menu_saved_text(e: Election, ballot, name: str | None) -> str:
    """Confirm a ballot in the place of the menu that it was ranked in."""
    ballot = _own_ballot(e, ballot)
    if name is not None:
        return _t(
            e.guild_id,
            "Ballot for {name} saved. {ballot}\nPress **Vote** again to change it.",
            name=_md(name),
            ballot=ballot,
        )
    return _t(
        e.guild_id,
        "Ballot saved. {ballot}\nVote again to add another ballot."
        if e.dummy
        else "Ballot saved. {ballot}\nPress **Vote** again to change it.",
        ballot=ballot,
    )


def _unsaved_note(e: Election, *, own: bool, had_ballot: bool) -> str:
    """Say under a draft that it isn't saved yet, and what saves it."""
    adds = e.dummy and own
    if e.blank_ballots:
        return _t(
            e.guild_id,
            "Nothing is saved until you press **Save** or **Cast a blank ballot**, which add "
            "another ballot."
            if adds
            else "The saved ballot doesn't change until you press **Save** or **Cast a blank "
            "ballot**."
            if had_ballot
            else "Nothing is saved until you press **Save** or **Cast a blank ballot**.",
        )
    return _t(
        e.guild_id,
        "Nothing is saved until you press **Save**, which adds another ballot."
        if adds
        else "The saved ballot doesn't change until you press **Save**."
        if had_ballot
        else "Nothing is saved until you press **Save**.",
    )


class _DraftMenu(_Menu):
    """A ballot prepared in a menu. Nothing is saved before **Save**."""

    def __init__(self, e: Election, current, ballot_owner: str | None, menu):
        super().__init__(e.guild_id)
        self.election_id = e.id
        self.ballot_owner = ballot_owner
        self.menu = menu
        self.had_ballot = bool(current)
        self.busy = False  # saving, or saved: the draft must not change or be saved twice

    def _button(self, label, callback, row, style=discord.ButtonStyle.secondary):
        item = discord.ui.Button(label=label, style=style, row=row)
        item.callback = callback
        self.add_item(item)
        return item

    async def _change(self, interaction: discord.Interaction, change=lambda: None):
        if self.busy:
            return await interaction.response.defer()
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        change()
        self._refresh(e)
        await interaction.response.edit_message(content=self.content(e), view=self)

    async def on_abstain(self, interaction: discord.Interaction):
        if self.busy:
            return await self._change(interaction)
        await self._save(interaction, v.blank_ballot)

    async def _save(self, interaction: discord.Interaction, read_ballot):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        ballot = read_ballot()
        self.busy = True
        saved = False
        try:
            saved = await _save_ballot(interaction, e, ballot, self.ballot_owner)
        finally:
            self.busy = saved
        if saved:
            self.stop()
            name = _represented(self.ballot_owner, self.menu)
            await interaction.response.edit_message(
                content=_menu_saved_text(e, ballot, name), view=None
            )
            await _update_proxy_menu(self.ballot_owner, self.menu)


class WordGradesView(_DraftMenu):
    """Grade the options one at a time, by clicking a word."""

    def __init__(self, e: Election, current, ballot_owner: str | None = None, menu=None):
        super().__init__(e, current, ballot_owner, menu)
        self.candidates = list(e.candidates)
        current = {} if v.is_blank(current) else current or {}
        self.grades = {c: current[c] for c in self.candidates if c in current}
        self.option = next(iter(self._left()), self.candidates[0])  # the one being graded
        self.select = discord.ui.Select(row=0)
        self.select.callback = self.on_select
        self.add_item(self.select)
        self.word_buttons = {
            grade: self._button(
                _grade_word(e, grade), functools.partial(self.on_grade, grade=grade),
                1 if v.BEST_WORD - grade < 3 else 2,
            )
            for grade in range(v.BEST_WORD, -1, -1)
        }
        self.save_button = self._button(
            _t(e.guild_id, "Save"), self.on_save, 3, discord.ButtonStyle.success
        )
        if e.blank_ballots:
            self.add_item(_abstain_button(e, self.on_abstain, 3))
        self._refresh(e)

    def _left(self) -> list[str]:
        return [c for c in self.candidates if c not in self.grades]

    def _refresh(self, e: Election):
        self.select.options = [
            discord.SelectOption(
                label=f"{i + 1}. {c}"[:100], value=str(i), default=c == self.option,
                description=_grade_word(e, self.grades[c]) if c in self.grades else None,
            )
            for i, c in enumerate(self.candidates)
        ]
        for grade, button in self.word_buttons.items():
            chosen = self.grades.get(self.option) == grade
            button.style = discord.ButtonStyle.primary if chosen else discord.ButtonStyle.secondary
            # Says which option the button was about when it was pressed
            button.custom_id = f"{self.id}:{self.candidates.index(self.option)}:{grade}"
        self.save_button.disabled = bool(self._left())

    def content(self, e: Election) -> str:
        text = self._content(e, lambda c: f" {_md(c)}")
        return text if len(text) <= 1900 else self._content(e, lambda c: "")

    def _content(self, e: Election, shown) -> str:
        """Write the draft. `shown` writes an option after its number, which the menu also has."""
        lines = []
        name = _represented(self.ballot_owner, self.menu)
        if name is not None:
            lines.append(_t(e.guild_id, "Ballot for {name}", name=_md(name)))
        for i, c in enumerate(self.candidates, 1):
            grade = f"**{_grade_word(e, self.grades[c])}**" if c in self.grades else "…"
            lines.append(f"`{i}.`{shown(c)}{_t(e.guild_id, ': ')}{grade}")
        lines.append(
            _t(e.guild_id, "Choose a grade for **{option}**:", option=_md(self.option))
            if self._left()
            else _t(e.guild_id, "Every option has a grade. To change one, choose it in the menu.")
        )
        lines.append(
            _unsaved_note(e, own=self.ballot_owner is None, had_ballot=self.had_ballot)
        )
        return "\n".join(lines)

    async def on_select(self, interaction: discord.Interaction):
        option = self.candidates[int(self.select.values[0])]
        await self._change(interaction, lambda: setattr(self, "option", option))

    async def on_grade(self, interaction: discord.Interaction, *, grade: int):
        pressed = (getattr(interaction, "data", None) or {}).get("custom_id")
        if isinstance(pressed, str) and pressed != self.word_buttons[grade].custom_id:
            # The second press of a double click: it must not grade the next option. Show the menu
            # again, as its last update may have failed.
            return await self._change(interaction)

        def change():
            self.grades[self.option] = grade
            left = self._left()
            place = self.candidates.index(self.option)
            after = [c for c in left if self.candidates.index(c) > place]
            self.option = next(iter(after or left), self.option)

        await self._change(interaction, change)

    async def on_save(self, interaction: discord.Interaction):
        if self.busy or self._left():
            return await self._change(interaction)
        await self._save(interaction, lambda: {c: self.grades[c] for c in self.candidates})

    def expire(self) -> dict:
        return {
            "content": _t(
                self.guild_id,
                "This menu has expired: the grades on it weren't saved. Open it again to vote.",
            ),
            "view": None,
        }


class RankingView(_DraftMenu):
    """A ranking built by picking the options one at a time."""

    def __init__(self, e: Election, current, ballot_owner: str | None = None, menu=None):
        super().__init__(e, current, ballot_owner, menu)
        spec = v.RULES[e.rule_key]
        self.draft = v.RankingDraft(
            e.candidates,
            None if v.is_blank(current) else current,
            strict_only=spec.strict_only,
            listed_only=e.rules_version >= 1,
        )
        self.select = discord.ui.Select(placeholder=_t(e.guild_id, "Your next choice"), row=0)
        self.select.callback = self.on_select

        button = self._button
        self.tie_button = None
        if not spec.strict_only:
            self.tie_button = button(
                _t(e.guild_id, "Tie with the previous one"), self.on_tie, 1
            )
        self.undo_button = button(_t(e.guild_id, "Undo"), self.on_undo, 1)
        self.start_over_button = button(_t(e.guild_id, "Start over"), self.on_start_over, 1)
        self.save_button = button(
            _t(e.guild_id, "Save"), self.on_save, 2, discord.ButtonStyle.success
        )
        self.type_button = button(_t(e.guild_id, "Type it instead"), self.on_type, 2)
        if e.blank_ballots:
            self.add_item(_abstain_button(e, self.on_abstain, 2))
        self._refresh(e)

    def content(self, e: Election) -> str:
        text = self._content(e, _md)
        if len(text) <= 1900:
            return text
        numbers = {c: str(i) for i, c in enumerate(e.candidates, 1)}
        return self._content(e, numbers.__getitem__, by_number=True)

    def _content(self, e: Election, shown, *, by_number: bool = False) -> str:
        lines = []
        name = _represented(self.ballot_owner, self.menu)
        if name is not None:
            lines.append(_t(e.guild_id, "Ballot for {name}", name=_md(name)))
        lines.append(
            _t(e.guild_id, "Rank the options from best to worst: pick them one at a time.")
        )
        ranked, place = [], 1
        for level in self.draft.ranking:
            # The backslash keeps Discord from renumbering the places after a tie.
            ranked.append(f"{place}\\. " + " = ".join(f"**{shown(c)}**" for c in level))
            place += len(level)
        if not ranked:
            lines.append(_t(e.guild_id, "*Nothing ranked yet.*"))
        elif by_number:
            lines.append(
                _t(e.guild_id, "By option number: {ballot}", ballot="\n" + "\n".join(ranked))
            )
        else:
            lines += ranked
        if self.draft.added_for_voter is not None:
            lines.append(
                _t(
                    e.guild_id,
                    "**{option}** was added last, as the only option left.",
                    option=shown(self.draft.added_for_voter),
                )
            )
        missing = self.draft.missing
        if missing and self.draft.strict_only:
            lines.append(
                _t(
                    e.guild_id,
                    "Still to rank: {count}. This method needs every option, without ties.",
                    count=len(missing),
                )
            )
        elif missing:
            lines.append(
                _t(
                    e.guild_id,
                    "Options you don't rank get no support from you."
                    if e.rule_key == "bucklin_rounds" and e.rules_version >= 1
                    else "Options you don't rank come last.",
                )
            )
        lines.append(
            _unsaved_note(e, own=self.ballot_owner is None, had_ballot=self.had_ballot)
        )
        return "\n".join(lines)

    def _refresh(self, e: Election):
        """Show the draft in the menu and the buttons."""
        missing = self.draft.missing
        if not missing:  # Discord refuses a menu without options
            self.remove_item(self.select)
        else:
            # Say which number is which when the text can only use numbers.
            numbered = len(self._content(e, _md)) > 1900
            self.select.options = [
                discord.SelectOption(
                    label=(f"{i + 1}. {c}" if numbered else c)[:100], value=str(i)
                )
                for i, c in enumerate(e.candidates)
                if c in missing
            ]
            if self.select not in self.children:
                self.add_item(self.select)
        if self.tie_button is not None:
            self.tie_button.disabled = not self.draft.can_tie
        self.undo_button.disabled = not self.draft.can_undo
        self.start_over_button.disabled = not self.draft.ranking
        self.save_button.disabled = not self.draft.can_save

    async def on_select(self, interaction: discord.Interaction):
        option = self.draft.candidates[int(self.select.values[0])]
        await self._change(interaction, lambda: self.draft.add(option))

    async def on_tie(self, interaction: discord.Interaction):
        await self._change(interaction, self.draft.tie)

    async def on_undo(self, interaction: discord.Interaction):
        await self._change(interaction, self.draft.undo)

    async def on_start_over(self, interaction: discord.Interaction):
        await self._change(interaction, self.draft.start_over)

    async def on_save(self, interaction: discord.Interaction):
        if self.busy or not self.draft.can_save:
            return await self._change(interaction)
        await self._save(interaction, self.draft.ballot)

    async def on_type(self, interaction: discord.Interaction):
        if self.busy:
            return await interaction.response.defer()
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        await interaction.response.send_modal(
            RankingModal(
                e, self.draft.ranking or None, self.ballot_owner, self.menu, opener=self
            )
        )

    def close(self):
        """Stop using the draft: a ballot was saved from the form."""
        self.busy = True
        self.stop()

    async def replace(self, content: str):
        if self.edit_message is None:
            return
        try:
            await self.edit_message(content=content, view=None)
        except DISCORD_ERRORS as exc:
            log.info("Couldn't replace a ranking menu: %s", exc)

    def expire(self) -> dict:
        return {
            "content": _t(
                self.guild_id,
                "This menu has expired: the ranking on it wasn't saved. Open it again to vote.",
            ),
            "view": None,
        }


class GradesModal(_Form):
    def __init__(
        self,
        e: Election,
        current,
        ballot_owner: str | None = None,
        menu=None,
        *,
        text: str | None = None,
        correcting: CorrectView | None = None,
    ):
        mg = e.options.get("max_grade", 10)
        name = _represented(ballot_owner, menu)
        super().__init__(
            title=_form_title(e, _t(e.guild_id, "Grade: {title}", title=e.title), name)
        )
        self.election_id = e.id
        self.ballot_owner = ballot_owner
        self.menu = menu
        self.correcting = correcting
        self.add_item(_numbered_options(e))
        colon = _t(e.guild_id, ": ")
        if v.is_blank(current):
            current = None
        lines = [f"{c}{colon}{current[c] if current and c in current else ''}" for c in e.candidates]
        self.field = discord.ui.TextInput(
            label=_t(
                e.guild_id,
                "One per line, grades 0 to {grade}"
                if v.has_list_separator(e.candidates)
                else "Grade each option from 0 to {grade}",
                grade=mg,
            ),
            style=discord.TextStyle.paragraph,
            default="\n".join(lines) if text is None else text,
            required=not e.blank_ballots,
            max_length=4000,
        )
        self.add_item(self.field)
        self.abstain = None
        if e.blank_ballots:
            # Not ticked after a blank ballot: the grades typed over it would be ignored. Only
            # ticked if this form was just sent that way, and the ballot couldn't be saved.
            self.abstain = discord.ui.Checkbox(default=correcting is not None and correcting.abstain)
            self.add_item(discord.ui.Label(
                text=_t(e.guild_id, "Cast a blank ballot"),
                description=_t(e.guild_id, "If you tick this, your grades aren't used."),
                component=self.abstain,
            ))

    async def on_submit(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        typed = self.field.value
        if self.correcting is not None:
            self.correcting.text = typed  # keep the latest text, in case the save fails
            self.correcting.abstain = self.abstain is not None and self.abstain.value
        try:
            if self.abstain is not None and self.abstain.value:
                grades = v.blank_ballot()
            else:
                grades = v.parse_grades(typed, e.candidates, e.options.get("max_grade", 10))
        except v.BallotError as err:
            error = i18n.ballot_error(err, _language(e.guild_id))
            view = CorrectView(e, type(self), typed, self.ballot_owner, self.menu)
            # The error can quote a whole line, longer than a message allows.
            return await _answer_form(interaction, self.correcting, error[:2000], view)
        if await _save_ballot(interaction, e, grades, self.ballot_owner):
            name = _represented(self.ballot_owner, self.menu)
            await _answer_form(interaction, self.correcting, _form_saved_text(e, grades, name))
            await _update_proxy_menu(self.ballot_owner, self.menu)


def describe_plain_ranking(ranking, candidates) -> str:
    return " > ".join(
        " = ".join(v.ballot_reference(candidate, candidates) for candidate in level)
        for level in ranking
    )


async def _display_name(
    guild: discord.Guild | None, user_id: str, *, timeout: float | None = None
) -> str:
    """Return a member's name, or their ID if they can't be found (e.g. they left)."""
    if guild is None or not user_id.isdecimal():
        return user_id
    try:
        async with asyncio.timeout(timeout):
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


async def _send_dm(
    client: discord.Client, e: Election, user_id: str, text: str, **kwargs
) -> bool:
    """Send a direct message about a poll. Return whether it was delivered."""
    try:
        channel = await client.create_dm(discord.Object(int(user_id)))
        await channel.send(
            f"{text}\n{_poll_link(e)}", allowed_mentions=discord.AllowedMentions.none(), **kwargs
        )
    except Exception as exc:  # e.g. direct messages refused; the change itself is already saved
        log.warning("Couldn't send a proxy direct message for election %s: %s", e.id, exc)
        return False
    return True


def _is_eligible(interaction: discord.Interaction, e: Election) -> bool:
    return e.eligible_role_id is None or any(
        role.id == e.eligible_role_id for role in interaction.user.roles
    )


def _not_eligible_text(e: Election) -> str:
    return _t(
        e.guild_id, "Only members with the role {role} can vote in this poll.",
        role=f"<@&{e.eligible_role_id}>",
    )


async def _proxy_giver_refusal(
    interaction: discord.Interaction, e: Election, giver_id: str
) -> str | None:
    """Explain why a ballot can't be cast for someone, if they don't have the required role."""
    if e.eligible_role_id is None:
        return None
    try:
        # Not the cache: without the members intent, its roles can be out of date.
        async with asyncio.timeout(2):  # Discord wants an answer within 3 seconds
            giver = await interaction.guild.fetch_member(int(giver_id))
    except discord.NotFound:  # they left the server
        roles = []
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't check a member's roles: %s", type(exc).__name__)
        return _t(e.guild_id, "This person's roles couldn't be checked. Please try again.")
    else:
        roles = giver.roles
    if any(role.id == e.eligible_role_id for role in roles):
        return None
    return _t(
        e.guild_id,
        "This person no longer has the role {role}, so you can't vote for them.",
        role=f"<@&{e.eligible_role_id}>",
    )


MEMBER_TIMEOUT = 5  # seconds to wait for Discord, so that one person doesn't hold up the others


async def _member_can_see(
    guild: discord.Guild | None,
    e: Election,
    member: discord.Member | str,
    *,
    timeout: float | None = None,
) -> bool:
    """Tell whether someone, given as a member or an ID, can see a poll.

    False if that can't be checked, whatever the reason.
    """
    if guild is None:
        return False
    try:
        async with asyncio.timeout(timeout or MEMBER_TIMEOUT):
            if isinstance(member, str):
                # Not the cache: without the members intent, its roles can be out of date.
                member = await guild.fetch_member(int(member))  # NotFound if they left
            channel = guild.get_channel_or_thread(e.channel_id) or await guild.fetch_channel(
                e.channel_id
            )
            permissions = channel.permissions_for(member)
            if not permissions.view_channel:
                return False
            # Reading the chat of a voice channel also takes the right to join it.
            if isinstance(channel, discord.VoiceChannel | discord.StageChannel):
                return permissions.connect
            if isinstance(channel, discord.Thread) and channel.is_private():
                if not permissions.manage_threads:
                    await channel.fetch_member(member.id)  # NotFound if not in the thread
            return True
    except Exception as exc:  # one failed check must not stop the other messages
        log.info("Couldn't confirm that a member sees election %s: %r", e.id, exc)
        return False


async def _decline_proxy(interaction: discord.Interaction, e: Election, giver_id: str) -> str:
    """Decline a proxy and tell the voter who gave it. Return the answer to show."""
    services.decline_proxy(e, str(interaction.user.id), giver_id)
    await store.save(e)
    schedule_refresh(interaction.client, e)  # a ballot already cast by proxy no longer counts
    # In direct messages, the interaction has no server.
    guild = interaction.client.get_guild(e.guild_id)
    with _server_language():
        message = _t(
            e.guild_id,
            "{holder} declined your proxy for the poll **{title}**. Vote yourself, or give your "
            "proxy to someone else.",
            holder=_md(interaction.user.display_name),
            title=_md(e.title),
        )
    told = await _member_can_see(guild, e, giver_id) and await _send_dm(
        interaction.client, e, giver_id, message
    )
    text = _t(e.guild_id, "You declined this proxy. You no longer vote for this person.")
    if not told:
        text += "\n" + _t(
            e.guild_id,
            "{holder} could not be told by direct message. Please tell them yourself.",
            holder=f"<@{giver_id}>",
        )
    return text


async def _change_proxy(
    interaction: discord.Interaction,
    e: Election,
    holder: discord.User | discord.Member | None,
    *,
    menu: _Menu | None = None,
):
    """Give the user's proxy to `holder`, or revoke it if None, then tell the holders.

    With `menu`, the answer replaces the private menu the user clicked on.
    """
    giver_id = str(interaction.user.id)
    if holder is not None and not _is_eligible(interaction, e):
        return await interaction.response.send_message(
            _not_eligible_text(e), ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )
    # The holder is told the title of the poll. give_proxy refuses bots and people who left.
    if (
        isinstance(holder, discord.Member)
        and not holder.bot
        # Discord wants an answer within 3 seconds.
        and not await _member_can_see(interaction.guild, e, holder, timeout=2)
    ):
        return await interaction.response.send_message(
            _t(e.guild_id, "This person can't see this poll."), ephemeral=True
        )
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
            i18n.ballot_error(err, _language(e.guild_id)), ephemeral=True
        )
    await store.save(e)
    schedule_refresh(interaction.client, e)  # a ballot already cast by proxy no longer counts
    if menu is not None:
        menu.stop()
        await interaction.response.defer()
    else:
        await interaction.response.defer(ephemeral=True, thinking=True)

    names = {
        "giver": _md(interaction.user.display_name),
        "title": _md(e.title),
    }
    messages = {}
    if previous is not None:
        with _server_language():
            messages[previous] = _t(
                e.guild_id,
                "{giver} took back their proxy for the poll **{title}**. You no longer vote for "
                "them.",
                **names,
            )
    if holder is None:
        lines = [_t(e.guild_id, "You took back your proxy. You can vote yourself again.")]
        if not services.can_give_proxy(e, giver_id, limits["max_revocations"]):
            lines.append(_t(e.guild_id, "You can't give a proxy again in this poll."))
    else:
        with _server_language():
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
                "{target} now has your proxy.",
                target=f"<@{holder.id}>",
            )
        ]
        if giver_id in e.ballots:
            lines.append(
                _t(e.guild_id, "Your own ballot. It counts until your proxy votes for you.")
            )
    for user_id, text in messages.items():
        extra = {}
        if holder is not None and user_id == str(holder.id):
            can_see = True  # checked above
            extra["view"] = discord.ui.View(timeout=None)
            with _server_language():
                extra["view"].add_item(DeclineProxyButton(e.id, giver_id))
        else:
            can_see = await _member_can_see(interaction.guild, e, user_id)
        if not can_see or not await _send_dm(interaction.client, e, user_id, text, **extra):
            lines.append(
                _t(
                    e.guild_id,
                    "{holder} could not be told by direct message. Please tell them yourself.",
                    holder=f"<@{user_id}>",
                )
            )
    content, no_ping = "\n".join(lines), discord.AllowedMentions.none()
    if menu is not None:
        await interaction.edit_original_response(
            content=content, view=None, allowed_mentions=no_ping
        )
    else:
        await interaction.followup.send(content, ephemeral=True, allowed_mentions=no_ping)


_notice_tasks: set[asyncio.Task] = set()
# Closures and new attempts to post results, started by auto_close.
_closing_tasks: set[asyncio.Task] = set()


def _close_in_background(coroutine, failure: str, election_id: int):
    """Close a poll or post its results without making other polls wait for the count."""

    async def run():
        try:
            await coroutine
        except Exception:
            log.exception(failure, election_id)

    task = asyncio.create_task(run())
    _closing_tasks.add(task)
    task.add_done_callback(_closing_tasks.discard)


def _schedule_proxy_notices(client: discord.Client, e: Election):
    """Tell proxy holders that voting is open, without delaying other polls."""
    if e.procurations:
        task = asyncio.create_task(_notify_proxy_holders(client, e))
        _notice_tasks.add(task)
        task.add_done_callback(_notice_tasks.discard)


@_for_everyone
async def _notify_proxy_holders(client: discord.Client, e: Election):
    """Tell proxy holders that voting is open, or their givers if a holder can't be told.

    Someone who can't see the poll gets no message: its title may have changed since they could.
    """
    max_names = 20  # keeps the message under Discord's 2000-character limit
    guild = client.get_guild(e.guild_id)
    title = _md(e.title)
    by_holder: dict[str, list[str]] = {}
    for giver, holder in e.procurations.items():
        by_holder.setdefault(holder, []).append(giver)
    for holder, givers in by_holder.items():
        can_see = await _member_can_see(guild, e, holder)
        if can_see:
            names = await asyncio.gather(
                *(_display_name(guild, giver) for giver in givers[:max_names])
            )
            listed = ", ".join(_md(name) for name in names)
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
            "message. Please tell them yourself."
            if can_see
            else "Voting is open in the poll **{title}**, but {holder} was not told: they can't "
            "see the poll, or this could not be checked. Make sure they can see it, or take back "
            "your proxy to vote yourself.",
            title=title,
            holder=_md(await _display_name(guild, holder, timeout=MEMBER_TIMEOUT)),
        )
        for giver in givers:
            if await _member_can_see(guild, e, giver):
                await _send_dm(client, e, giver, warning)


class ProxyView(_Menu):
    """Private menu to give a proxy, or to change or revoke the current one."""

    def __init__(self, e: Election, holder_id: str | None, can_give: bool = True):
        super().__init__(e.guild_id)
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
        e = await _poll_or_reply(interaction, self.election_id)
        if e is not None:
            await _change_proxy(interaction, e, self.select.values[0], menu=self)

    async def on_revoke(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is not None:
            await _change_proxy(interaction, e, None, menu=self)


# ---- under posted results --------------------------------------------------
def _round_header(e: Election, count: v.CountRound, number) -> str:
    """Say what a round counted."""
    if e.rule_key == "phragmen":
        return _t(e.guild_id, "Each seat costs 1, shared by everyone who approved the option. "
                              "What each of them would have paid in all if the option got this "
                              "seat (the lowest gets it):")
    if count.majority or e.rule_key == "irv":
        return _t(e.guild_id, "First choices:")
    if e.rule_key == "coombs":
        return _t(e.guild_id, "Ballots that rank each option last:")
    if e.rule_key == "baldwin":
        return _t(e.guild_id, "Borda points:")
    if e.rule_key == "nanson":
        return _t(e.guild_id, "Borda points (average: {average}):", average=number(count.average))
    return _t(e.guild_id, "Ballots that rank each option last (average: {average}):",
              average=number(count.average))


def _draw_text(e: Election, random: str, alphabetical: str, **values) -> str:
    """Say how a tie during the count was settled."""
    if e.tie_break_seed is None:
        return _t(e.guild_id, alphabetical, **values)
    return _t(e.guild_id, random, seed=e.tie_break_seed, **values)


def _round_outcome(e: Election, count: v.CountRound) -> list[str]:
    """Say what a round decided, naming at most two options to stay within Discord's limits."""
    lines = []
    if e.rule_key == "phragmen":
        if count.drawn:
            lines.append(_draw_text(
                e, "Tie for this seat. The random draw (seed `{seed}`) is followed here.",
                "Tie for this seat. The alphabetical order is followed here."))
        lines.append(_t(e.guild_id, "{option} gets the seat.",
                        option=f"**{_md(count.winners[0])}**"))
        return lines
    if count.drawn:
        lines.append(_draw_text(
            e, "Tie for last place, settled by random draw (seed `{seed}`).",
            "Tie for last place, settled by alphabetical order."))
    eliminated = [c for level in count.eliminated for c in level]
    if len(eliminated) == 1:
        lines.append(_t(e.guild_id, "{option} is eliminated.", option=f"**{_md(eliminated[0])}**"))
    elif eliminated:
        lines.append(_t(e.guild_id, "{count} options are eliminated, marked ✖.",
                        count=len(eliminated)))
    if count.majority:
        lines.append(_t(e.guild_id, "{option} has more than half of the first choices and wins.",
                        option=f"**{_md(count.winners[0])}**"))
        if sum(map(len, count.then)) > 1:
            lines.append(_t(e.guild_id, "The other options are ranked in the order Coombs would "
                                        "have eliminated them."))
            if count.then_drawn:
                lines.append(_draw_text(
                    e, "A tie in that order was settled by random draw (seed `{seed}`).",
                    "A tie in that order was settled by alphabetical order."))
    elif len(count.winners) == 1:
        lines.append(_t(e.guild_id, "{option} wins.", option=f"**{_md(count.winners[0])}**"))
    elif count.winners:
        lines.append(_t(e.guild_id, "The {count} options left are tied.",
                        count=len(count.winners)))
    return lines


def round_embed(e: Election, rounds: list[v.CountRound], page: int) -> discord.Embed:
    """Show one round of a count."""
    count = rounds[page]
    values = [*count.scores.values(), *([] if count.average is None else [count.average])]
    decimals = v.decimals_needed(values)

    def number(value) -> str:
        return _num(e.guild_id, v.format_number(value, decimals=decimals))

    seats = e.rule_key == "phragmen"
    worst_is_high = seats or e.rule_key in v.LAST_PLACE_RULES and not count.majority
    eliminated = {c for level in count.eliminated for c in level}
    ranked = sorted((c for c in e.candidates if c in count.scores),
                    key=lambda c: count.scores[c], reverse=not worst_is_high)
    colon = _t(e.guild_id, ": ")
    lines = [_round_header(e, count, number)]
    lines += [f"{'✖ ' if c in eliminated else ''}**{_md(c)}**{colon}{number(count.scores[c])}"
              for c in ranked]
    lines += _round_outcome(e, count)
    embed = discord.Embed(
        title=_fit_title(e.title, lambda title: _t(e.guild_id, "{title}: the count", title=title)),
        color=COLOR,
    )
    name = _t(e.guild_id, "Seat {round} of {count}" if seats else "Round {round} of {count}",
              round=page + 1, count=len(rounds))
    _add_chunked_lines(embed, name, lines, name + _t(e.guild_id, " (continued)"))
    return embed


async def _shown_poll(interaction: discord.Interaction, election_id: int) -> Election | None:
    """Return the poll behind a deferred click, if it still exists and the caller can see it."""
    e = store.get(election_id, interaction.guild_id)
    if e is None:
        text = _t(interaction.guild_id, "Poll not found.")
    elif not await _can_see(interaction, e):
        text = _t(interaction.guild_id, "There is no poll #{id} on this server.", id=election_id)
    elif e.status != "closed":
        text = _t(e.guild_id, "Results appear when the poll closes.")
    else:
        return e
    await interaction.followup.send(text, ephemeral=True)
    return None


class CountView(_Menu):
    """The rounds of a count, one per page."""

    def __init__(self, e: Election, rounds: list[v.CountRound]):
        super().__init__(e.guild_id)
        self.election_id = e.id
        self.rounds = rounds
        self.page = 0
        self.previous_button = discord.ui.Button(label=_t(e.guild_id, "Previous"), disabled=True)
        self.previous_button.callback = functools.partial(self._turn, step=-1)
        self.add_item(self.previous_button)
        self.next_button = discord.ui.Button(label=_t(e.guild_id, "Next"))
        self.next_button.callback = functools.partial(self._turn, step=1)
        self.add_item(self.next_button)

    async def _turn(self, interaction: discord.Interaction, *, step: int):
        await interaction.response.defer()
        e = await _shown_poll(interaction, self.election_id)
        if e is None:
            return
        self.page = max(0, min(len(self.rounds) - 1, self.page + step))
        self.previous_button.disabled = self.page == 0
        self.next_button.disabled = self.page == len(self.rounds) - 1
        await interaction.edit_original_response(
            embed=round_embed(e, self.rounds, self.page), view=self
        )


class CountButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"results:count:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Show the count") if e else "Show the count",
                style=discord.ButtonStyle.secondary,
                custom_id=f"results:count:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        e = await _shown_poll(interaction, self.election_id)
        if e is None:
            return
        rounds = await _count_once(e, "rounds", lambda: functools.partial(
            v.count_rounds,
            e.rule_key,
            _ballots_to_count(e, False)[0],
            e.candidates,
            e.options,
            seed=e.tie_break_seed,
            rules_version=e.rules_version,
        ))
        if not rounds:
            return await interaction.followup.send(
                _t(e.guild_id, "Nobody voted."), ephemeral=True
            )
        extra = {}
        if len(rounds) > 1:
            extra["view"] = CountView(e, rounds).sent_by(interaction)
        await interaction.followup.send(
            embed=round_embed(e, rounds, 0), ephemeral=True, **extra
        )


async def _withdrawal_poll(
    interaction: discord.Interaction, election_id: int
) -> Election | None:
    """Like `_shown_poll`, for someone who can publish the poll's ballots. Counting without
    some options, again and again, reveals about as much as the ballots."""
    e = await _shown_poll(interaction, election_id)
    if e is None or not _publication_refusal(interaction, e, False):
        return e
    await interaction.followup.send(_not_manager_text(e), ephemeral=True)
    return None


async def _count_without(
    e: Election, removed: list[str], still_wanted=lambda: True
) -> v.Outcome | None:
    """Count a closed poll again without some options. None: fewer than two would be left."""
    remaining = [c for c in e.candidates if c not in removed]
    if len(remaining) < 2:
        return None

    def prepare():
        ballots, rules_version = _ballots_to_count(e, False)
        return functools.partial(
            v.evaluate,
            e.rule_key,
            e.ballot_kind,
            [v.without_options(e.ballot_kind, ballot, set(removed)) for ballot in ballots],
            remaining,
            dict(e.options),
            seed=e.tie_break_seed,
            rules_version=rules_version,
        )

    return await _count_once(e, f"without:{json.dumps(sorted(removed))}", prepare, still_wanted)


def _bold_names(names: list[str]) -> str:
    return ", ".join(f"**{_md(name)}**" for name in names)


def _recount_tie_note(e: Election, outcome: v.Outcome) -> list[str]:
    if not outcome.tie_break_decided:
        return []
    return [_draw_text(
        e,
        "A tie during the count decided this result. It was settled by random draw "
        "(seed `{seed}`).",
        "A tie during the count decided this result. It was settled by alphabetical order.",
    )]


def withdrawal_preview(e: Election, removed: list[str], outcome: v.Outcome | None) -> discord.Embed:
    if outcome is None:
        left = next(c for c in e.candidates if c not in removed)
        lines = [_t(e.guild_id, "Only {option} would be left, so there is nothing to count "
                                "again.", option=f"**{_md(left)}**")]
    elif outcome.error:
        lines = [_t(e.guild_id, "The count failed: {error}", error=outcome.error)]
    elif outcome.seats:
        lines = [_t(e.guild_id, "Without {options}:", options=_bold_names(removed)),
                 *_seats_lines(e, outcome)]
    elif len(outcome.winners) == 1:
        lines = [_t(e.guild_id, "Without {options}, the winner is {winner}.",
                    options=_bold_names(removed), winner=_bold_names(outcome.winners))]
    else:
        lines = [_t(e.guild_id, "Without {options}, {winners} are tied.",
                    options=_bold_names(removed), winners=_bold_names(outcome.winners))]
    if outcome:
        lines += _recount_tie_note(e, outcome)
    return discord.Embed(description="\n".join(lines), color=COLOR)


@_for_everyone
def withdrawal_embed(e: Election, removed: list[str], outcome: v.Outcome) -> discord.Embed:
    """The public message about a new count."""
    text = (
        _t(e.guild_id, "{option} was withdrawn after the vote. Counted again without it, with "
                       "the same ballots and the same method.", option=_bold_names(removed))
        if len(removed) == 1
        else _t(e.guild_id, "{options} were withdrawn after the vote. Counted again without "
                            "them, with the same ballots and the same method.",
                options=_bold_names(removed))
    )
    result = (
        "\n".join(_seats_lines(e, outcome))
        if outcome.seats
        else _t(e.guild_id, "Result: **{winner}**", winner=_md(outcome.winners[0]))
        if len(outcome.winners) == 1
        else _t(e.guild_id, "Tie between {winners}.", winners=_bold_names(outcome.winners))
    )
    lines = [text, result, *_recount_tie_note(e, outcome),
             _t(e.guild_id, "This is a new count, not a new vote. The official result hasn't "
                            "changed.")]
    return discord.Embed(
        title=_fit_title(
            e.title, lambda title: _t(e.guild_id, "{title}: counted again", title=title)
        ),
        description=_test_poll_notice(e) + _missed_quorum(e) + "\n".join(lines),
        color=COLOR,
    )


class WithdrawView(_Menu):
    """Choose options that are no longer possible, preview the new count and publish it."""

    def __init__(self, e: Election):
        super().__init__(e.guild_id)
        self.election_id = e.id
        self.selected: list[str] = []
        self.previewed: list[str] = []  # what the message shows, and Publish posts
        self.publishing = False
        self.nonce = None
        self.select = discord.ui.Select(
            placeholder=_t(e.guild_id, "Choose one or more options"),
            max_values=len(e.candidates) - 1,
            options=[
                discord.SelectOption(label=name[:100], value=str(number))
                for number, name in enumerate(e.candidates)
            ],
        )
        self.select.callback = self.on_select
        self.add_item(self.select)
        self.publish_button = discord.ui.Button(
            label=_t(e.guild_id, "Publish"), style=discord.ButtonStyle.primary, disabled=True
        )
        self.publish_button.callback = self.on_publish
        self.add_item(self.publish_button)

    async def on_select(self, interaction: discord.Interaction):
        values = list(self.select.values)
        await interaction.response.defer()
        e = await _withdrawal_poll(interaction, self.election_id)
        if e is None:
            return
        removed = self.selected = [e.candidates[int(value)] for value in values]

        def still_wanted() -> bool:  # not after a newer choice, or once published
            return removed is self.selected and not self.is_finished()

        outcome = await _count_without(e, removed, still_wanted)
        if not still_wanted():
            return
        self.previewed = removed
        self.nonce = secrets.token_hex(8)
        for option in self.select.options:
            option.default = option.value in values
        self.publish_button.disabled = outcome is None or bool(outcome.error)
        await interaction.edit_original_response(
            content=None, embed=withdrawal_preview(e, removed, outcome), view=self
        )

    async def on_publish(self, interaction: discord.Interaction):
        await interaction.response.defer()
        e = await _withdrawal_poll(interaction, self.election_id)
        if e is None or self.publishing or self.is_finished() or not self.previewed:
            return
        self.publishing = True
        try:
            removed = self.previewed
            outcome = await _count_without(e, removed)
            if outcome is None or outcome.error:
                return
            channel = interaction.client.get_channel(
                e.channel_id
            ) or await interaction.client.fetch_channel(e.channel_id)
            if store.get(e.id) is None:  # deleted in the meantime
                return await interaction.followup.send(
                    _t(e.guild_id, "Poll not found."), ephemeral=True
                )
            await channel.send(
                embed=withdrawal_embed(e, removed, outcome),
                nonce=self.nonce,  # Discord ignores it if a first try arrived after all
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except DISCORD_ERRORS as exc:
            log.warning("Couldn't publish a new count of election %s: %s", e.id, exc)
            return await interaction.followup.send(
                _t(e.guild_id, "The new count couldn't be posted in the poll's channel. Check "
                               "that DOVE can send messages and embeds there."),
                ephemeral=True,
            )
        finally:
            self.publishing = False
        self.stop()
        await interaction.edit_original_response(
            content=_t(e.guild_id, "Posted in {channel}.", channel=f"<#{e.channel_id}>"),
            embed=None,
            view=None,
        )


class WithdrawButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"results:without:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        text = "An option is no longer possible"
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "An option is no longer possible") if e else text,
                style=discord.ButtonStyle.secondary,
                custom_id=f"results:without:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        e = await _withdrawal_poll(interaction, self.election_id)
        if e is None:
            return
        if not count_effective_ballots(e):
            return await interaction.followup.send(
                _t(e.guild_id, "Nobody voted."), ephemeral=True
            )
        await interaction.followup.send(
            _t(e.guild_id, "Which options are no longer possible? Only you see the new count "
                           "until you publish it."),
            view=WithdrawView(e).sent_by(interaction),
            ephemeral=True,
        )


_MAX_PAIRS = 10  # shown when several pairs do equally well

# What suits a voter, for each kind of ballot
_SUITED_TEXTS = {
    "ranking": "Voters who get one of their first two choices: **{count} of {total}**.",
    "approval": "Voters who get an option they approved: **{count} of {total}**.",
    "grades": "Voters who get an option they gave their best grade: **{count} of {total}**.",
}


def pairs_embed(e: Election, found: v.PairResult) -> discord.Embed:
    """Suggest the two options that suit the most people."""
    def named(pair) -> str:
        return _t(e.guild_id, "{first} and {second}",
                  **{key: f"**{_option_text(e, c)}**" for key, c in zip(("first", "second"), pair)})

    if not found.suited:
        lines = [_t(e.guild_id, "No two options suit anyone: nobody chose any.")]
    else:
        suited = _t(e.guild_id, _SUITED_TEXTS[e.ballot_kind],
                    count=found.suited, total=found.voters)
        if found.every_pair:
            lines = [_t(e.guild_id, "All pairs of options do equally well."), suited]
        elif len(found.pairs) == 1:
            lines = [named(found.pairs[0]), suited]
        else:
            lines = [_t(e.guild_id, "{count} pairs do equally well:", count=len(found.pairs))]
            lines += [f"- {named(pair)}" for pair in found.pairs[:_MAX_PAIRS]]
            hidden = len(found.pairs) - _MAX_PAIRS
            if hidden > 0:
                lines.append(_t(e.guild_id, "- and {count} more", count=hidden))
            lines.append(suited)
        if found.leading and not found.every_pair:
            if found.leading not in found.pairs:
                lines.append(_t(e.guild_id, "The first two in the ranking would suit {count}.",
                                count=found.leading_suited))
            elif len(found.pairs) == 1:
                lines.append(_t(e.guild_id, "They are also the first two in the ranking."))
            else:
                lines.append(_t(e.guild_id, "The first two in the ranking are one of these "
                                            "pairs."))
    lines.append("\n" + _t(e.guild_id, "This is only a suggestion. The result of the poll "
                                       "doesn't change."))
    return discord.Embed(
        title=_fit_title(e.title, lambda title: _t(e.guild_id, "{title}: two options",
                                                   title=title)),
        description=_test_poll_notice(e) + _missed_quorum(e) + "\n".join(lines),
        color=COLOR,
    )


class PairButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"results:pair:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Two activities?") if e else "Two activities?",
                style=discord.ButtonStyle.secondary,
                custom_id=f"results:pair:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        e = await _shown_poll(interaction, self.election_id)
        if e is None:
            return
        ballots, rules_version = _ballots_to_count(e, False)
        if not services.pairs_are_public(e, effective_ballots(e)) and _publication_refusal(
            interaction, e, False
        ):
            return await interaction.followup.send(
                _t(e.guild_id, "Fewer than {count} people cast ballots that choose something in "
                               "this poll. The answer could reveal how they voted, so only the "
                               "poll creator or someone with **Manage Server** can see it.",
                   count=services.MIN_PEOPLE_FOR_PAIRS),
                ephemeral=True,
            )
        if not ballots:
            return await interaction.followup.send(
                _t(e.guild_id, "Nobody voted."), ephemeral=True
            )
        outcome = await count_closed(e)
        found = await _count_once(e, "pairs", lambda: functools.partial(
            v.best_pairs, e.ballot_kind, ballots, e.candidates, outcome.order, rules_version,
        ))
        await interaction.followup.send(embed=pairs_embed(e, found), ephemeral=True)


def _results_view(e: Election, outcome: v.Outcome, *, requested: bool = False) -> dict:
    """Return the arguments that put buttons under the results of a poll, if it gets any.

    `requested`: for `/election results`, not for the results posted when the poll closes."""
    view = discord.ui.View(timeout=None)
    if not outcome.error:
        nobody = outcome.seats and outcome.seats.empty == outcome.seats.count
        if v.shows_count(e.rule_key) and not nobody:
            view.add_item(CountButton(e.id))
        if v.can_withdraw(e.rule_key):
            view.add_item(WithdrawButton(e.id))
        if requested and v.can_pair(e.rule_key, e.candidates):
            view.add_item(PairButton(e.id))
    return {"view": view} if view.children else {}


# ---- persistent buttons (survive restarts via DynamicItem) -----------------
class ProxyBallotView(_Menu):
    PAGE_SIZE = 24

    def __init__(
        self,
        e: Election,
        givers: list[str],
        include_own: bool = True,
    ):
        super().__init__(e.guild_id)
        self.election_id = e.id
        self.givers = givers
        self.holder_id = e.procurations.get(givers[0])
        self.guild = None
        self.include_own = include_own
        self.giver_labels: dict[str, str] = {}
        self.page = 0
        self.first_edit = None  # edits the message as first sent, however it was used since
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

    def content(self, e: Election) -> str:
        return (
            _t(e.guild_id, "Choose a ballot to cast")
            + "\n"
            + _t(
                e.guild_id,
                "Proxy ballots you have not cast yet: {count}",
                count=sum(not services.proxy_ballot_is_cast(e, giver) for giver in self.givers),
            )
        )

    async def update(self):
        """Show in the menu's message that a ballot has been cast."""
        e = store.get(self.election_id)
        if e is None:
            return
        # Some may have taken back their proxy since the menu was opened.
        self.givers = [g for g in self.givers if e.procurations.get(g) == self.holder_id]
        self.page = min(self.page, self._last_page)
        changes = {"content": self.content(e)}
        if not self.givers and not self.include_own:
            self.stop()
            changes["view"] = None  # a menu can't be empty
        elif not self.is_finished():  # an expired menu stays disabled
            await self.load_names(self.guild)
            changes["view"] = self
        for edit in (self.first_edit, self.edit_message):
            if edit is None:
                continue
            try:
                await edit(**changes)
                return
            except DISCORD_ERRORS as exc:
                log.info("Couldn't update a menu of proxy ballots: %s", exc)

    @property
    def _last_page(self) -> int:
        return max(0, len(self.givers) - 1) // self.PAGE_SIZE

    def _page_givers(self) -> list[str]:
        start = self.page * self.PAGE_SIZE
        return self.givers[start : start + self.PAGE_SIZE]

    async def load_names(self, guild: discord.Guild | None):
        """Look up the names shown on the current page."""
        self.guild = guild
        missing = [giver for giver in self._page_givers() if giver not in self.giver_labels]
        names = await asyncio.gather(*(_display_name(guild, giver) for giver in missing))
        self.giver_labels.update(zip(missing, names))
        self._set_page_options()

    def _set_page_options(self):
        e = store.get(self.election_id)
        if e is None:
            return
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
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return
        choice = self.select.values[0]
        ballot_owner = None if choice == "self" else choice
        current = (
            e.ballots.get(str(interaction.user.id))
            if ballot_owner is None
            else e.proxy_ballots.get(str(interaction.user.id), {}).get(ballot_owner)
        )
        # In dummy mode, only one's own ballots are a list of ballots
        if e.dummy and ballot_owner is None and isinstance(current, list):
            current = current[-1] if current else None

        k = e.ballot_kind
        name = _represented(ballot_owner, self)
        if k in ("single", "veto"):
            await interaction.response.send_message(
                _t(e.guild_id, "Pick one:")
                if name is None
                else _t(e.guild_id, "Ballot for {name}. Pick one:", name=_md(name)),
                view=PickOneView(e, ballot_owner, self).sent_by(interaction),
                ephemeral=True,
            )
        elif k == "approval":
            await interaction.response.send_message(
                _t(e.guild_id, "Pick every option you approve of:")
                if name is None
                else _t(
                    e.guild_id,
                    "Ballot for {name}. Pick every option you approve of:",
                    name=_md(name),
                ),
                view=ApprovalView(e, current, ballot_owner, self).sent_by(interaction),
                ephemeral=True,
            )
        elif k == "grades" and not e.options.get("grade_words"):
            await interaction.response.send_modal(GradesModal(e, current, ballot_owner, self))
        else:
            menu = WordGradesView if k == "grades" else RankingView
            view = menu(e, current, ballot_owner, self).sent_by(interaction)
            await interaction.response.send_message(
                view.content(e), view=view, ephemeral=True
            )

    async def previous_page(self, interaction: discord.Interaction):
        await self._show_page(interaction, self.page - 1)

    async def next_page(self, interaction: discord.Interaction):
        await self._show_page(interaction, self.page + 1)

    async def _show_page(self, interaction: discord.Interaction, page: int):
        if await _poll_or_reply(interaction, self.election_id) is None:
            return
        self.page = min(max(page, 0), self._last_page)
        await interaction.response.defer()
        await self.load_names(interaction.guild)
        await interaction.edit_original_response(view=self)


async def _send_ballot_numbers(
    interaction: discord.Interaction, e: Election, user_id: str
) -> bool:
    """Tell a voter which ballots of a closed poll's published list are theirs.

    Return False, without answering, if the poll turns out not to be closed.
    """
    order = _ensure_ballot_order(e)
    ballots = effective_ballots(e)
    try:
        # Older polls draw the order now: a number must not be given before it is kept.
        await store.save(e)
    except Exception:
        log.exception("Couldn't save the ballot order of election %s", e.id)
        await interaction.response.send_message(
            _t(
                e.guild_id,
                "Your ballot's number couldn't be saved, so it can't be given yet. Please try "
                "again.",
            ),
            ephemeral=True,
        )
        return True
    if e.status != "closed":  # the closure couldn't be saved
        return False
    found = services.published_ballots_of(
        order, _effective_ballot_order_keys(ballots), ballots, user_id
    )
    if not found:
        await interaction.response.send_message(
            _t(
                e.guild_id,
                "No ballot in this poll is recorded as yours. Either none was cast, or you erased "
                "your data with `/privacy erase`, after which DOVE no longer knows which ballot "
                "was yours.",
            ),
            ephemeral=True,
        )
        return True
    by_proxy = user_id in e.procurations and services.proxy_ballot_is_cast(e, user_id)
    if len(found) == 1:
        ((number, data),) = found
        lines = [
            _t(
                e.guild_id,
                "Cast by your proxy: number {number} in the published list: {ballot}"
                if by_proxy
                else "Your ballot is number {number} in the published list: {ballot}",
                number=number,
                ballot=_own_ballot(e, data),
            )
        ]
    else:  # a test poll
        colon = _t(e.guild_id, ": ")
        lines = [
            _t(
                e.guild_id,
                "Your ballots are numbers {numbers} in the published list:",
                numbers=", ".join(str(number) for number, _ in found),
            )
        ]
        lines += [
            f"**{_t(e.guild_id, 'Ballot {number}', number=number)}**{colon}{_own_ballot(e, data)}"
            for number, data in found
        ]
    lines.append(
        _t(
            e.guild_id,
            "-# The poll creator or an admin publishes the list with `/election ballots`. If they "
            "haven't yet, these numbers are the ones it will have. This lets you spot a mistake "
            "in your ballot, but doesn't prove that the bot is honest.",
        )
    )
    await _send_lines(interaction, lines)
    return True


class WithdrawBallotView(_Menu):
    """Under **My ballot**, a button to remove the ballot one cast."""

    def __init__(self, e: Election):
        super().__init__(e.guild_id)
        self.election_id = e.id
        button = discord.ui.Button(
            label=_t(e.guild_id, "Withdraw my ballot"), style=discord.ButtonStyle.danger
        )
        button.callback = self.on_withdraw
        self.add_item(button)

    def expire(self) -> dict:
        return {"view": None}  # the ballot shown above stays

    async def on_withdraw(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if e is None:
            return self.stop()
        await interaction.response.defer()
        user_id = str(interaction.user.id)
        ballot_lock = _ballot_locks.setdefault((e.id, interaction.user.id), asyncio.Lock())
        # The poll doesn't close while a withdrawal may still be undone.
        async with _close_locks.setdefault(e.id, asyncio.Lock()), ballot_lock:
            if self.is_finished():  # clicked twice at once
                return
            if not services.accepts_votes(e):
                text = _not_open_text(e)
            else:
                try:
                    with _undoable_save():
                        undo = services.withdraw_ballot(e, user_id)
                        if undo:
                            try:
                                await store.save(e)
                            except Exception:
                                undo()
                                raise
                except Exception:
                    log.exception("Couldn't save a withdrawal from election %s", e.id)
                    schedule_refresh(interaction.client, e)
                    return await interaction.followup.send(
                        _t(
                            e.guild_id,
                            "Your ballot couldn't be withdrawn, so nothing changed. Please try "
                            "again.",
                        ),
                        ephemeral=True,
                    )
                text = _withdrawal_text(e, user_id, withdrawn=bool(undo))
                if undo:
                    schedule_refresh(interaction.client, e)
            self.stop()
        await interaction.edit_original_response(content=text, view=None)


def _withdrawal_text(e: Election, user_id: str, *, withdrawn: bool) -> str:
    proxy_cast = user_id in e.procurations and services.proxy_ballot_is_cast(e, user_id)
    if not withdrawn:
        if proxy_cast:
            return _t(
                e.guild_id,
                "Your proxy's ballot counts, not one of yours. To remove it, take back your proxy "
                "with **Give my proxy**.",
            )
        return _t(e.guild_id, "You have no ballot to withdraw.")
    if proxy_cast:
        return _t(
            e.guild_id,
            "Your own ballot was withdrawn. Your proxy's ballot still counts: to remove it, take "
            "back your proxy with **Give my proxy**.",
        )
    if user_id in e.procurations:
        return _t(e.guild_id, "Your own ballot was withdrawn. Your proxy can still vote for you.")
    if e.dummy:
        return _t(e.guild_id, "All the ballots you cast yourself were withdrawn.")
    return _t(e.guild_id, "Your ballot was withdrawn. You can vote again while the poll is open.")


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

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "Poll not found."), ephemeral=True
            )
        if not services.accepts_votes(e):
            return await interaction.response.send_message(_not_open_text(e), ephemeral=True)
        user_id = str(interaction.user.id)
        givers = [giver for giver, holder in e.procurations.items() if holder == user_id]
        if user_id in e.procurations and not givers:
            return await interaction.response.send_message(
                _t(
                    e.guild_id,
                    "Take back your proxy before voting yourself.",
                ),
                ephemeral=True,
            )
        if givers:
            await interaction.response.defer(ephemeral=True, thinking=True)
            include_own = user_id not in e.procurations and _is_eligible(interaction, e)
            view = ProxyBallotView(e, givers, include_own=include_own)
            await view.load_names(interaction.guild)
            message = await interaction.followup.send(
                view.content(e), view=view, ephemeral=True
            )
            view.edit_message = view.first_edit = message.edit
            return
        if not _is_eligible(interaction, e):
            return await interaction.response.send_message(
                _not_eligible_text(e),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        current = e.ballots.get(user_id)
        # In dummy mode, current may be a list of ballots; use the last one for display
        if e.dummy and isinstance(current, list):
            current = current[-1] if current else None
        k = e.ballot_kind
        if k in ("single", "veto"):
            view = PickOneView(e).sent_by(interaction)
            msg = (
                _t(e.guild_id, "Pick one:")
                if current is None or v.is_blank(current)
                else _t(
                    e.guild_id,
                    "Your current choice: **{choice}**. Pick again to change it:",
                    choice=_md(current),
                )
            )
            await interaction.response.send_message(msg, view=view, ephemeral=True)
        elif k == "approval":
            await interaction.response.send_message(
                _t(e.guild_id, "Pick every option you approve of:"),
                view=ApprovalView(e, current).sent_by(interaction),
                ephemeral=True,
            )
        elif k == "grades" and not e.options.get("grade_words"):
            await interaction.response.send_modal(GradesModal(e, current))
        else:
            menu = WordGradesView if k == "grades" else RankingView
            view = menu(e, current).sent_by(interaction)
            await interaction.response.send_message(
                view.content(e), view=view, ephemeral=True
            )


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

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "Poll not found."), ephemeral=True
            )
        user_id = str(interaction.user.id)
        if e.status == "closed" and await _send_ballot_numbers(interaction, e, user_id):
            return
        data = effective_ballot_for(e, user_id)
        if data is None:
            text = _t(e.guild_id, "You haven't voted yet.")
        elif user_id not in e.procurations:
            text = _own_ballot(e, data)
        elif services.proxy_ballot_is_cast(e, user_id):
            text = _t(e.guild_id, "Your proxy's ballot: {ballot}", ballot=_own_ballot(e, data))
        else:
            text = (
                _t(e.guild_id, "Your own ballot. It counts until your proxy votes for you.")
                + "\n"
                + _own_ballot(e, data)
            )
        extra = {}
        # With a proxy's ballot, the button also says that it can't be withdrawn this way.
        proxy_cast = user_id in e.procurations and services.proxy_ballot_is_cast(e, user_id)
        if services.accepts_votes(e) and (user_id in e.ballots or proxy_cast):
            extra["view"] = WithdrawBallotView(e).sent_by(interaction)
        await interaction.response.send_message(text, ephemeral=True, **extra)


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

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "Poll not found."), ephemeral=True
            )
        user_id = str(interaction.user.id)
        holder_id = e.procurations.get(user_id)
        eligible = _is_eligible(interaction, e)
        if not eligible and holder_id is None:
            return await interaction.response.send_message(
                _not_eligible_text(e),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        max_revocations = services.proxy_limits(store, e.guild_id)["max_revocations"]
        # Someone who lost the role can still take their proxy back.
        can_give = eligible and services.can_give_proxy(e, user_id, max_revocations)
        try:
            services.check_proxies_can_change(e)
            if holder_id is None:
                services.check_can_give_proxy(e, user_id, max_revocations)
        except v.BallotError as err:
            return await interaction.response.send_message(
                i18n.ballot_error(err, _language(e.guild_id)), ephemeral=True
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
            view=ProxyView(e, holder_id, can_give).sent_by(interaction),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


class DeclineProxyButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"proxy:decline:(?P<election_id>[0-9]+):(?P<giver_id>[0-9]+)",
):
    """Sent by direct message, where interactions have no server: the poll knows its own."""

    def __init__(self, election_id: int, giver_id: str):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Decline this proxy") if e else "Decline this proxy",
                style=discord.ButtonStyle.secondary,
                custom_id=f"proxy:decline:{election_id}:{giver_id}",
            )
        )
        self.election_id = election_id
        self.giver_id = giver_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["election_id"]), match["giver_id"])

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        e = store.get(self.election_id)
        if e:
            try:
                text = await _decline_proxy(interaction, e, self.giver_id)
            except v.BallotError as err:
                text = i18n.ballot_error(err, _language(e.guild_id))
        else:
            text = _t(interaction.guild_id, "Poll not found.")
        await interaction.edit_original_response(view=None)
        await interaction.followup.send(text, allowed_mentions=discord.AllowedMentions.none())


class SuggestModal(_Form):
    def __init__(self, e: Election):
        super().__init__(title=_t(e.guild_id, "Suggest an option"))
        self.election_id = e.id
        self.option = discord.ui.TextInput(label=_t(e.guild_id, "Option"), max_length=60)
        self.description = discord.ui.TextInput(
            label=_t(e.guild_id, "Description or link"),
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=500,
        )
        self.add_item(self.option)
        self.add_item(self.description)

    async def on_submit(self, interaction: discord.Interaction):
        e = store.get(self.election_id)
        if not e:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "Poll not found."), ephemeral=True
            )
        await _suggest(interaction, e, self.option.value, self.description.value)


class SuggestButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"ballot:suggest:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Suggest an option") if e else "Suggest an option",
                style=discord.ButtonStyle.primary,
                custom_id=f"ballot:suggest:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e or e.status not in ("submitting", "nominating"):
            return await interaction.response.send_message(
                _t(interaction.guild_id, "This poll isn't taking suggestions."), ephemeral=True
            )
        await interaction.response.send_modal(SuggestModal(e))


class CloseButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"ballot:close:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Close and count") if e else "Close and count",
                style=discord.ButtonStyle.danger,
                custom_id=f"ballot:close:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e or not e.is_open:
            return await interaction.response.send_message(
                _t(interaction.guild_id, "This poll is already closed, or doesn't exist."), ephemeral=True
            )
        if not can_manage(interaction, e):
            return await interaction.response.send_message(
                _t(
                    e.guild_id, "Only the poll creator or someone with **Manage Server** can "
                                "close this poll."
                ),
                ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True)
        await _close_and_reply(interaction, e)


class AcceptOptionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"^option:accept:(?P<election_id>[0-9]+):(?P<submission_id>[0-9]+)$",
):
    def __init__(self, election_id: int, submission_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Approve") if e else "Approve",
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

    @_explain_failures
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

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        await _review_option(interaction, self.election_id, self.submission_id, accept=False)


class WithdrawSuggestionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"^option:withdraw:(?P<election_id>[0-9]+):(?P<submission_id>[0-9]+)$",
):
    """On a suggestion's message, for the member who made it."""

    def __init__(self, election_id: int, submission_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Withdraw my suggestion") if e else "Withdraw my suggestion",
                style=discord.ButtonStyle.secondary,
                custom_id=f"option:withdraw:{election_id}:{submission_id}",
            )
        )
        self.election_id = election_id
        self.submission_id = submission_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["election_id"]), int(match["submission_id"]))

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        await _withdraw_suggestion(interaction, self.election_id, self.submission_id)


async def _withdraw_suggestion(
    interaction: discord.Interaction, election_id: int, submission_id: int
):
    e = store.get(election_id, interaction.guild_id)
    if not e:
        return await interaction.response.send_message(
            _t(interaction.guild_id, "Poll not found."), ephemeral=True
        )
    await interaction.response.defer(ephemeral=True)
    # Not while the poll is opened or cancelled, or the suggestion reviewed.
    async with (
        _close_locks.setdefault(e.id, asyncio.Lock()),
        _option_approval_locks.setdefault(e.id, asyncio.Lock()),
    ):
        try:
            with _undoable_save():
                proposal, undo = services.withdraw_suggestion(
                    e, str(interaction.user.id), submission_id
                )
                try:
                    await store.save(e)
                except Exception:
                    undo()
                    raise
        except v.BallotError as err:
            return await interaction.followup.send(
                i18n.ballot_error(err, _language(e.guild_id)), ephemeral=True
            )
        except Exception:
            log.exception("Couldn't save a withdrawn suggestion of election %s", e.id)
            return await interaction.followup.send(
                _t(
                    e.guild_id,
                    "Your suggestion couldn't be withdrawn, so nothing changed. Please try again.",
                ),
                ephemeral=True,
            )
    await _update_submission_message(interaction.client, e, proposal)
    await interaction.followup.send(
        _t(e.guild_id, "**{option}** withdrawn.", option=_md(proposal.name)), ephemeral=True
    )


async def _correct_option(interaction: discord.Interaction, election_id: int, change):
    """Apply a correction of the options. Return whether it was made, and what to answer.

    `change` receives the poll, and returns an undo function, the suggestions to update and
    the answer.
    """
    e = store.get(election_id, interaction.guild_id)
    if not e:
        return False, _t(interaction.guild_id, "Poll not found.")
    # The locks of opening, editing and approving: none may happen halfway through.
    async with _close_locks.setdefault(e.id, asyncio.Lock()):
        async with _option_approval_locks.setdefault(e.id, asyncio.Lock()):
            if store.get(e.id) is not e:
                return False, _t(e.guild_id, "Poll not found.")
            if not can_manage(interaction, e):
                return False, _not_manager_text(e)
            try:
                undo, submissions, answer = change(e)
            except v.BallotError as err:
                return False, _refusal_text(e.guild_id, err)
            with _undoable_save():
                try:
                    await store.save(e)
                except Exception:
                    undo()
                    log.exception("Couldn't save the corrected options of election %s", e.id)
                    schedule_refresh(interaction.client, e)  # it may have been shown changed
                    return False, _t(
                        e.guild_id,
                        "The change couldn't be saved, so nothing changed. Please try again.",
                    )
            await _refresh_poll_message(interaction.client, e)
            for submission in submissions:
                await _update_submission_message(interaction.client, e, submission)
    return True, answer


class RenameOptionForm(_Form):
    def __init__(self, menu: "CorrectOptionsView", name: str):
        super().__init__(title=_t(menu.guild_id, "Rename an option")[:45])
        self.menu = menu
        self.name = name
        self.field = discord.ui.TextInput(
            label=_t(menu.guild_id, "New name")[:45], default=name[:60], max_length=60
        )
        self.add_item(self.field)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        new = self.field.value

        def change(e):
            position = e.candidates.index(self.name) if self.name in e.candidates else 0
            undo, submissions = services.rename_option(
                e, self.name, new, i18n.language_for(store, e.guild_id),  # everyone sees it
                _language(e.guild_id),
            )
            answer = _t(
                e.guild_id, "**{old}** renamed to **{new}**.", old=_md(self.name),
                new=_md(e.candidates[position]),
            )
            return undo, submissions, answer

        made, text = await _correct_option(interaction, self.menu.election_id, change)
        await interaction.followup.send(text, ephemeral=True)
        if made:  # the menu shows the old names
            self.menu.stop()
            if self.menu.edit_message is not None:
                try:
                    await self.menu.edit_message(view=None)
                except DISCORD_ERRORS as exc:
                    log.info("Couldn't remove a menu of options: %s", exc)


class CorrectOptionsView(_Menu):
    """Choose an option, then what to correct."""

    def __init__(self, e: Election):
        super().__init__(e.guild_id)
        self.election_id = e.id
        self.names = list(e.candidates)
        self.name = None
        self.select = discord.ui.Select(
            placeholder=_t(e.guild_id, "Choose an option"),
            options=[
                discord.SelectOption(label=name[:100], value=str(number))
                for number, name in enumerate(self.names)
            ],
        )
        self.select.callback = self.on_select
        self.add_item(self.select)
        self.buttons = []
        for label, style, callback in (
            ("Rename", discord.ButtonStyle.primary, self.on_rename),
            ("Remove", discord.ButtonStyle.danger, self.on_remove),
            ("Remove the description", discord.ButtonStyle.secondary, self.on_remove_description),
        ):
            button = discord.ui.Button(label=_t(e.guild_id, label), style=style, disabled=True)
            button.callback = callback
            self.add_item(button)
            self.buttons.append(button)

    async def on_select(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if not e:
            return
        self.name = self.names[int(self.select.values[0])]
        for option in self.select.options:
            option.default = option.value == self.select.values[0]
        rename, remove, description = self.buttons
        rename.disabled = remove.disabled = False
        description.disabled = not e.option_descriptions.get(self.name)
        await interaction.response.edit_message(view=self)

    async def _refused(self, interaction: discord.Interaction, e: Election) -> bool:
        """Refuse at once what `_correct_option` would refuse after the next step."""
        if not can_manage(interaction, e):
            refusal = _not_manager_text(e)
        else:
            try:
                services.check_can_correct(e)
                return False
            except v.BallotError as err:
                refusal = _refusal_text(e.guild_id, err)
        await interaction.response.send_message(refusal, ephemeral=True)
        return True

    async def on_rename(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if not e or await self._refused(interaction, e):
            return
        await interaction.response.send_modal(RenameOptionForm(self, self.name))

    async def on_remove(self, interaction: discord.Interaction):
        e = await _poll_or_reply(interaction, self.election_id)
        if not e or await self._refused(interaction, e):
            return
        name = self.name

        def change(e):
            undo, submissions = services.remove_option(e, name, str(interaction.user.id))
            answer = _t(e.guild_id, "**{option}** removed from the poll.", option=_md(name))
            return undo, submissions, answer

        async def action(click: discord.Interaction) -> str:
            return (await _correct_option(click, self.election_id, change))[1]

        self.stop()
        confirm = ConfirmView(e.guild_id, _t(e.guild_id, "Remove the option"), action)
        await interaction.response.edit_message(
            content=_t(
                e.guild_id,
                "Remove **{option}** from the poll, with its description? This can't be undone.",
                option=_md(name),
            ),
            view=confirm.sent_by(interaction),
        )

    async def on_remove_description(self, interaction: discord.Interaction):
        name = self.name

        def change(e):
            undo, submissions = services.remove_description(e, name)
            answer = _t(e.guild_id, "Description of **{option}** removed.", option=_md(name))
            return undo, submissions, answer

        self.stop()
        await interaction.response.defer()
        _, text = await _correct_option(interaction, self.election_id, change)
        await interaction.edit_original_response(content=text, view=None)


class CorrectButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"ballot:correct:(?P<id>[0-9]+)"
):
    def __init__(self, election_id: int):
        e = store.get(election_id)
        super().__init__(
            discord.ui.Button(
                label=_t(e.guild_id, "Correct options") if e else "Correct options",
                style=discord.ButtonStyle.secondary,
                custom_id=f"ballot:correct:{election_id}",
            )
        )
        self.election_id = election_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]))

    @_explain_failures
    async def callback(self, interaction: discord.Interaction):
        e = store.get(self.election_id, interaction.guild_id)
        if not e:
            refusal = _t(interaction.guild_id, "Poll not found.")
        elif not can_manage(interaction, e):
            refusal = _not_manager_text(e)
        else:
            try:
                services.check_can_correct(e)
                refusal = None if e.candidates else _t(e.guild_id, "No options yet.")
            except v.BallotError as err:
                refusal = _refusal_text(e.guild_id, err)
        if refusal:
            return await interaction.response.send_message(refusal, ephemeral=True)
        await interaction.response.send_message(
            _t(e.guild_id, "Choose the option to correct:"),
            view=CorrectOptionsView(e).sent_by(interaction),
            ephemeral=True,
        )


@_for_everyone
def poll_view(e: Election) -> discord.ui.View | None:
    if e.status == "cancelled":
        return None
    view = discord.ui.View(timeout=None)
    if e.status == "closed":  # voters can still find their ballot in the published list
        view.add_item(MyBallotButton(e.id))
        return view
    if e.is_open:
        view.add_item(VoteButton(e.id))
        view.add_item(MyBallotButton(e.id))
    if e.status in ("submitting", "nominating"):
        view.add_item(SuggestButton(e.id))
    view.add_item(ProxyButton(e.id))
    if services.is_not_started(e) and e.candidates:
        view.add_item(CorrectButton(e.id))
    if e.is_open:
        view.add_item(CloseButton(e.id))
    return view


def can_manage(interaction: discord.Interaction, e: Election) -> bool:
    perms = interaction.permissions if hasattr(interaction, "permissions") else None
    return interaction.user.id == e.creator_id or bool(perms and perms.manage_guild)


def _not_manager_text(e: Election) -> str:
    return _t(
        e.guild_id, "Only the poll creator or someone with **Manage Server** can do that."
    )


def _is_elsewhere(interaction: discord.Interaction, e: Election) -> bool:
    """Tell whether a command is used outside the poll's channel, where others may not see it."""
    return interaction.channel_id != e.channel_id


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
                e.guild_id, "Only the poll creator or someone with **Manage Server** can do "
                            "that."
            )
        if e.status not in ("submitting", "nominating"):
            return None, _t(e.guild_id, "Suggestions can only be approved or rejected before "
                                        "voting opens.")
        proposal = next((item for item in e.pending_options if item.id == submission_id), None)
        if proposal is None:
            return None, _t(e.guild_id, "No suggestion with that number is waiting for "
                                        "approval.")
        if accept and len(e.candidates) >= 25:
            return None, _t(e.guild_id, "This poll already has 25 options, the maximum.")

        if accept:
            try:
                proposal.name = services.approved_name(e, proposal)
            except v.BallotError as err:
                return None, i18n.ballot_error(err, _language(e.guild_id))
            e.candidates.append(proposal.name)
            e.option_submitters[proposal.name] = proposal.user_id
            if proposal.description:
                e.option_descriptions[proposal.name] = proposal.description
        e.pending_options.remove(proposal)
        proposal.review_status = "approved" if accept else "rejected"
        proposal.reviewed_by = str(interaction.user.id)
        await store.save(e)
    return proposal, None


async def _review_option(
    interaction: discord.Interaction, election_id: int, submission_id: int, *, accept: bool
):
    e = store.get(election_id, interaction.guild_id)
    if not e:
        return await interaction.response.send_message(
            _t(interaction.guild_id, "Poll not found."), ephemeral=True
        )
    # Reviewing saves and edits messages, which can take more than Discord's 3 seconds.
    await interaction.response.defer(ephemeral=True)
    proposal, error = await _apply_option_review(interaction, e, submission_id, accept=accept)
    if error:
        return await interaction.followup.send(error, ephemeral=True)
    await _update_submission_message(interaction.client, e, proposal)
    if accept:
        await _refresh_poll_message(interaction.client, e)
        return await interaction.followup.send(
            _t(
                e.guild_id,
                "**{option}** added to the poll.",
                option=_md(proposal.name),
            ),
            ephemeral=True,
        )
    await interaction.followup.send(
        _t(e.guild_id, "**{option}** rejected.", option=_md(proposal.name)),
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

    present = set(keys)
    order = [key for key in e.ballot_order if key in present]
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
            # An empty list holds no ballot, except for approval: approving nothing is one.
            if e.dummy and data == [] and e.ballot_kind != "approval":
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


def count_effective_ballots(e: Election) -> int:
    """Return the number of `effective_ballots` without reading them all, as each vote needs it."""
    if e.dummy:  # one person can cast several ballots
        return len(effective_ballots(e))
    count = e.ballot_count
    for giver, holder in e.procurations.items():
        own = giver in e.ballots
        cast = giver in e.proxy_ballots.get(holder, {}) or e.ballots.get(giver) is not None
        count += cast - own
    return count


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
    """Return the ballots to count: those of `effective_ballots`, without the blank ones."""
    return [data for _, data in effective_ballots(e) if not v.is_blank(data)]


def _ballots_to_count(e: Election, recompute: bool) -> tuple[list, int]:
    """Return the ballots of a poll and the version of the rules that counts them."""
    ballots = _get_proxy_effective_ballots(e)
    if not recompute:
        return ballots, e.rules_version
    if e.ballot_kind == "ranking" and e.rules_version < 1:
        ballots = [v.assume_left_out(ballot) for ballot in ballots]
    return ballots, v.CURRENT_RULES


def _prepare_count(e: Election, recompute: bool):
    """Return a function that counts a poll. It doesn't read the poll, so a thread can run it."""
    ballots, rules_version = _ballots_to_count(e, recompute)
    return functools.partial(
        v.evaluate,
        e.rule_key,
        e.ballot_kind,
        ballots,
        e.candidates,
        e.options,
        seed=e.tie_break_seed,
        rules_version=rules_version,
    )


def tally(e: Election, *, recompute: bool = False) -> v.Outcome:
    """Count a poll with its own rules, or with the current ones if `recompute`."""
    return _prepare_count(e, recompute)()


async def _count_once(e: Election, key: str, prepare, still_wanted=lambda: True):
    """Run a slow count of a closed poll in a thread, or return the result of the last time.

    `prepare` returns the function to run. It is called here, not in the thread, so that the poll
    can't change while it reads the ballots. The result is shared between callers, so they must not change it.
    `still_wanted` is asked after waiting for other counts: if it says no, return None.
    """
    # A closure that couldn't be saved is undone, and people can vote before the next one.
    key = (e.closed_at, e.tie_break_seed, key)
    async with _count_locks.setdefault(e.guild_id, asyncio.Lock()):
        if key not in e._counts:
            if not still_wanted():
                return None
            e._counts[key] = await asyncio.get_running_loop().run_in_executor(
                _count_threads, prepare()
            )
        return e._counts[key]


async def count_closed(e: Election, *, recompute: bool = False) -> v.Outcome:
    """Count a closed poll without blocking the bot. See `tally`."""
    return await _count_once(e, f"result:{recompute}", lambda: _prepare_count(e, recompute))


async def close_election(bot: commands.Bot, e: Election):
    lock = _close_locks.setdefault(e.id, asyncio.Lock())
    async with lock:
        if not e.is_open:
            return
        previous_order = e.ballot_order
        with _undoable_save():
            services.close_election(e)
            await _cancel_refresh(e)
            _ensure_ballot_order(e)
            try:
                await store.save(e)
            except Exception:
                services.undo_close(e)
                e.ballot_order = previous_order
                schedule_refresh(bot, e)
                raise
        await _count_role_members(bot, e)
        await _announce_results(bot, e)


# The last answers of Discord: {server: (time, {role: members})}
_role_counts: dict[int, tuple[float, dict[int, int]]] = {}
_role_count_locks: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


async def _role_counts_of(guild: discord.Guild) -> dict[int, int]:
    """Ask how many members each role has. Polls that close together share the answer.

    Discord allows 3 requests per server, then one every 40 seconds.
    """
    lock = _role_count_locks.setdefault(guild.id, asyncio.Lock())
    async with lock:
        now = time.monotonic()
        for guild_id in [g for g, (asked, _) in _role_counts.items() if now - asked > 60]:
            del _role_counts[guild_id]
        if guild.id not in _role_counts:
            counts = await guild.role_member_counts()
            _role_counts[guild.id] = now, {role.id: count for role, count in counts.items()}
        return _role_counts[guild.id][1]


async def _count_role_members(bot: commands.Bot, e: Election):
    """Note how many members could vote in a poll that just closed, if Discord says so quickly.

    Never raises: the results are posted without the turnout. That also saves the number.
    """
    if e.eligible_role_id is None or e.dummy:
        return
    try:
        guild = bot.get_guild(e.guild_id)
        if guild is None:
            return
        counts = await asyncio.wait_for(_role_counts_of(guild), ROLE_COUNT_TIMEOUT)
        e.role_members = counts.get(e.eligible_role_id) or None
    except Exception as exc:
        log.warning("Couldn't count the members who could vote in election %s: %r", e.id, exc)


async def _announce_results(bot: commands.Bot, e: Election):
    """Update a closed poll's message and post its results. Never raises: the poll is closed."""
    try:
        outcome = await count_closed(e)
        await _refresh_poll_message(bot, e)
        await _publish_results(bot, e, outcome)
    except Exception:
        log.exception("Couldn't announce the results of election %s", e.id)
    if e.pending_results_page is None:
        _publish_retry_at.pop(e.id, None)
    else:
        # Wait as long as has passed since closing, so that retries get further apart.
        now = time.time()
        _publish_retry_at[e.id] = now + min(3600, max(60, now - (e.closed_at or now)))


async def _retry_results(bot: commands.Bot, e: Election):
    lock = _close_locks.setdefault(e.id, asyncio.Lock())
    if lock.locked() or time.time() < _publish_retry_at.get(e.id, 0):
        return
    async with lock:
        if e.pending_results_page is None or store.get(e.id) is None:
            return
        # Always try once after a restart, however long the bot was stopped.
        tried = e.id in _publish_retry_at
        if tried and time.time() - (e.closed_at or 0) > PUBLISH_RETRY_PERIOD:
            log.warning("Giving up on publishing results for election %s", e.id)
            e.pending_results_page = None
            _publish_retry_at.pop(e.id, None)
            await store.save(e)
            return
        await _announce_results(bot, e)


async def _close_and_reply(interaction: discord.Interaction, e: Election):
    """Close a poll for someone whose interaction was already deferred."""
    try:
        await close_election(interaction.client, e)
    except Exception:
        log.exception("Couldn't close election %s", e.id)
        text = _t(e.guild_id, "The poll couldn't be closed, so it is still open. Please try again.")
    else:
        text = _t(e.guild_id, "Poll closed.")
        if e.pending_results_page is not None:
            text += " " + _t(
                e.guild_id,
                "The results couldn't be posted in the poll's channel. Check that DOVE can send "
                "messages and embeds there. It will keep trying for 24 hours, and "
                "`/election results` shows them now.",
            )
    await interaction.followup.send(text, ephemeral=True)


# ============================================================================
# Bot + slash commands
# ============================================================================
class _CommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        _answer_in_language_of(interaction)
        return True


class BallotBot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=commands.when_mentioned,
            tree_cls=_CommandTree,
            intents=discord.Intents.default(),
            # Titles and options are typed by members: they must never ping anyone.
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self._shutdown_task: asyncio.Task | None = None
        self.website = web.Website(web.BotFacts(
            application_id=lambda: self.application_id,
            server_ids=lambda: {guild.id for guild in self.guilds} if self.is_ready() else None,
        ))

    def _on_sigterm(self):
        if self._shutdown_task is None:
            self._shutdown_task = asyncio.create_task(self._shutdown())

    async def _shutdown(self):
        log.info("SIGTERM received, shutting down")
        # Let polls being started or closed finish updating Discord and telling proxy holders.
        # Stay under Docker's 10 s stop timeout.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 8
        await self.website.stop()  # first, so that nobody starts something there
        while (
            _notice_tasks or _closing_tasks or any(lock.locked() for lock in _close_locks.values())
        ) and loop.time() < deadline:
            await asyncio.sleep(0.1)
        # No await since the check above: auto_close can't start or close a poll we'd then cut off.
        self.auto_close.cancel()
        await self.close()

    async def close(self):
        await self.website.stop()  # when the bot stops without a SIGTERM
        await super().close()

    async def setup_hook(self):
        # Without a handler, the kernel ignores SIGTERM for PID 1 (the container's command).
        with contextlib.suppress(NotImplementedError):  # not supported on Windows
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self._on_sigterm)
        self.add_dynamic_items(
            VoteButton,
            MyBallotButton,
            ProxyButton,
            DeclineProxyButton,
            SuggestButton,
            CloseButton,
            AcceptOptionButton,
            RejectOptionButton,
            CountButton,
            WithdrawButton,
            PairButton,
            WithdrawSuggestionButton,
            CorrectButton,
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
        _mark_messages_outdated()
        self.auto_close.start()
        await self.website.start()

    async def on_ready(self):
        log.info("Logged in as %s (%d active elections)", self.user, len(store.open_elections()))

        # Servers may have removed or invited the bot while it was off.
        services.note_present_guilds(store, {guild.id for guild in self.guilds}, time.time())
        await store.save_settings()
        if READY_FILE:
            Path(READY_FILE).touch()

    async def on_guild_join(self, guild: discord.Guild):
        services.note_guild(store, guild.id, None)
        await store.save_settings()

    async def on_guild_remove(self, guild: discord.Guild):
        services.note_guild(store, guild.id, time.time())
        await store.save_settings()

    @tasks.loop(seconds=20)
    async def auto_close(self):
        now = time.time()
        # First, so that opening a poll or posting a reminder doesn't delay a closure.
        for e in store.open_elections():
            if e.status == "open" and e.closes_at and e.closes_at <= now:
                _close_in_background(close_election(self, e), "auto-close failed for %s", e.id)
        for e in store.open_elections():
            if e.status == "scheduled" and e.starts_at and e.starts_at <= now:
                try:
                    # Locked so that shutdown waits for it, like a closure.
                    async with _close_locks.setdefault(e.id, asyncio.Lock()):
                        undo = services.start_election(e)  # `now` may be long past
                        try:
                            await store.save(e)
                        except Exception:
                            undo()  # the next pass opens it
                            schedule_refresh(self, e)  # it may have been shown as open
                            raise
                        _schedule_proxy_notices(self, e)
                        await _refresh_poll_message(self, e)
                        await _announce_opening(self, e)
                except Exception:
                    log.exception("scheduled start failed for %s", e.id)
            elif services.reminder_is_due(e, now):
                try:
                    async with _close_locks.setdefault(e.id, asyncio.Lock()):
                        # It may have been closed, cancelled or edited in the meantime.
                        if store.get(e.id) is e and services.reminder_is_due(e, time.time()):
                            await _send_reminder(self, e)
                except Exception:
                    log.exception("reminder failed for %s", e.id)
        _refresh_outdated_messages(self)
        for e in store.unpublished_elections():
            _close_in_background(
                _retry_results(self, e), "publishing results failed for %s", e.id
            )
        try:
            await store.save_unsaved()
        except Exception:
            log.exception("Couldn't save the polls whose last save failed")
        try:
            left = set()
            if self.is_ready():  # otherwise, the list of servers may be incomplete
                present = {guild.id for guild in self.guilds}
                left = services.guilds_left_for_good(store, now, present)
                left = {guild_id for guild_id in left if await _has_left(self, guild_id)}
            expired = services.expired_elections(store, now, left_guilds=left)
            if expired:
                # A server can invite the bot back while this waits.
                await _delete_elections(*expired, unless=lambda e: (
                    e.guild_id in left and not store.guild_setting(e.guild_id, "left_at")))
                log.info("Deleted %d polls past their retention period", len(expired))
            if left:
                await services.forget_guilds(store, left)
                log.info("Deleted the settings of %d servers that removed the bot", len(left))
        except Exception:
            log.exception("deleting expired polls failed")
        try:
            await store.forget_ballots(now)
        except Exception:
            log.exception("Couldn't take the ballots of finished polls out of memory")
        if _closing_tasks:
            # The slow ones go on by themselves, so that they don't delay the other polls.
            await asyncio.wait(_closing_tasks, timeout=10)

    @auto_close.before_loop
    async def _wait(self):
        await self.wait_until_ready()


bot = BallotBot()
election = app_commands.Group(
    name="election",
    description="Create and run polls / Créer et gérer des sondages",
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
    rule="Voting method / Méthode de vote",
    candidates="Comma-separated, or empty to type one per line / Virgules, ou vide : une par ligne",
    open_submissions="Let members suggest options / Laisser les membres proposer des options",
    k="[k-Approval] top choices, [Phragmén] winners / Choix comptés, ou élus",
    points="[Positional only] points per rank, e.g. 5,3,1 / Points par rang",
    max_grade="[Range / Majority Judgment] highest grade (empty: 10 / words) / Note max. (vide : 10 / mentions)",
    duration_minutes="How long voting lasts, in minutes / Durée du vote en minutes",
    public_ballots="Allow publishing ballots with names / Autoriser la publication avec les noms",
    dummy="Test poll: people can vote several times / Test : votes multiples autorisés",
    start_at="Start time, like 2026-12-25T18:00+00:00 / Heure de début",
    max_suggestions="Suggestions a member can have waiting for approval / Propositions en attente par membre",
    eligible_role="Only members with this role can vote / Seul ce rôle vote",
    reminder_minutes="Post a reminder this long before voting closes / Rappel, en minutes avant la clôture",
    manual_start="Open voting later with /election start / Ouvrir le vote plus tard",
    time_zone="For dates, e.g. Europe/Paris / Pour des dates",
    more_settings="More: quorum, blank ballots, role mention / Plus : quorum, vote blanc, mention",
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
    max_grade: app_commands.Range[int, 1, 100] | None = None,
    duration_minutes: app_commands.Range[int, 1, 60 * 24 * 30] | None = None,
    public_ballots: bool = False,
    dummy: bool = False,
    start_at: app_commands.Range[str, 1, 50] | None = None,
    manual_start: bool = False,
    max_suggestions: app_commands.Range[int, 1, 100] = 5,
    eligible_role: discord.Role | None = None,
    reminder_minutes: app_commands.Range[int, 1, 60 * 24 * 30] | None = None,
    time_zone: app_commands.Range[str, 1, 50] | None = None,
    more_settings: bool = False,
):
    poll = {
        "title": title,
        "rule_key": rule.value,
        "open_submissions": open_submissions,
        "k": k,
        "points": points,
        "max_grade": max_grade,
        "duration_minutes": duration_minutes,
        "public_ballots": public_ballots,
        "dummy": dummy,
        "start_at": start_at,
        "manual_start": manual_start,
        "max_suggestions": max_suggestions,
        "eligible_role_id": eligible_role.id if eligible_role else None,
        "reminder_minutes": reminder_minutes,
        "time_zone": time_zone,
    }
    if (candidates or open_submissions) and not more_settings:
        refusal = await _create_poll(interaction, candidates=candidates, **poll)
    else:
        # A form can only be the first answer: refuse now rather than after the typing.
        refusal = _settings_refusal(interaction, poll)
        if not refusal:
            return await interaction.response.send_modal(
                OptionsForm(
                    interaction.guild_id,
                    functools.partial(_submit_options, poll=poll),
                    "\n".join(name.strip() for name in (candidates or "").split(",")),
                    dates=time_zone is not None,
                    required=not open_submissions,
                    extras=_offered_extras(interaction, poll) if more_settings else None,
                )
            )
    if refusal:
        await interaction.response.send_message(refusal, ephemeral=True)


@create.autocomplete("time_zone")
async def _time_zones(interaction: discord.Interaction, current: str):
    typed = current.casefold().replace(" ", "_")
    return [
        app_commands.Choice(name=name, value=name)
        for key, name in dates.zones().items()
        if typed in key
    ][:25]


def _refusal_text(guild_id: int | None, error: v.BallotError) -> str:
    return i18n.ballot_error(error, _language(guild_id))


def _settings_refusal(
    interaction: discord.Interaction, poll: dict, *, copy: bool = False
) -> str | None:
    """Explain what is wrong with the settings of a poll whose options aren't typed yet."""
    role_id = poll["eligible_role_id"]
    # The role can be deleted while the options are being typed.
    if role_id is not None and interaction.guild.get_role(role_id) is None:
        if copy:
            return _t(
                interaction.guild_id,
                "Only one role could vote in this poll, and it no longer exists. So that the new "
                "poll isn't open to everyone, create it with `/election create`.",
            )
        return _t(
            interaction.guild_id,
            "The role chosen for this poll no longer exists. Use `/election create` again.",
        )
    try:
        services.check_settings_before_options(**{
            name: poll[name]
            for name in ("rule_key", "k", "points", "max_grade", "duration_minutes", "start_at",
                         "manual_start", "reminder_minutes", "open_submissions")
        }, time_zone=poll.get("time_zone"))
    except v.BallotError as err:
        return _refusal_text(interaction.guild_id, err)
    return None


def _can_mention(role: discord.Role | None, permissions: discord.Permissions) -> bool:
    """Say if someone with these permissions could mention this role. @everyone never counts."""
    return (
        role is not None
        and not role.is_default()
        and (role.mentionable or permissions.mention_everyone)
    )


async def _may_mention_in_poll(interaction: discord.Interaction, e: Election) -> bool:
    """Say if someone could mention the poll's role in its channel, which may not be this one."""
    guild = interaction.guild
    try:
        # Archived threads aren't in the cache.
        channel = guild.get_channel_or_thread(e.channel_id) or await guild.fetch_channel(
            e.channel_id
        )
        return _can_mention(
            guild.get_role(e.eligible_role_id), channel.permissions_for(interaction.user)
        )
    except DISCORD_ERRORS as exc:
        log.info("Couldn't check who can mention the role of election %s: %s", e.id, exc)
        return False


def _may_mention_role(interaction: discord.Interaction, poll: dict) -> bool:
    role_id = poll["eligible_role_id"]
    return role_id is not None and _can_mention(
        interaction.guild.get_role(role_id), interaction.permissions
    )


def _offered_extras(interaction: discord.Interaction, poll: dict) -> dict:
    """Return the extra settings that the form offers, with their current values."""
    extras = {"blank_ballots": poll.get("blank_ballots", False), "quorum": poll.get("quorum")}
    if _may_mention_role(interaction, poll):
        extras["mention_role"] = poll.get("mention_role", False)
    return extras


def _shortened(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


class OptionsForm(_Form):
    """Options typed one per line. `submit` receives the interaction and the text.

    With a `title`, the form also asks for one, and `submit` receives it as `title`. With
    `extras`, it shows those settings, and `submit` receives them as `extras`. If `converted`, the
    form comes from one of Discord's polls: it also asks for a method, given as `rule_key`.
    """

    def __init__(
        self, guild_id: int | None, submit, text: str = "", *, title: str | None = None,
        required: bool = True, dates: bool = False, extras: dict | None = None,
        converted: bool = False, rule_key: str | None = None,
    ):
        heading = (
            "Turn into a DOVE poll" if converted else "New poll" if title is None
            else "Copy this poll"
        )
        super().__init__(title=_t(guild_id, heading)[:45])
        self.submit = submit
        self.title_field = None
        if title is not None:
            self.title_field = discord.ui.TextInput(
                label=_t(guild_id, "Title")[:45], default=title[:150], max_length=150
            )
            self.add_item(self.title_field)
        self.field = discord.ui.TextInput(
            label=_t(guild_id, "Dates, one per line" if dates else "Options, one per line")[:45],
            placeholder="2027-01-09 20:00" if dates else None,
            style=discord.TextStyle.paragraph,
            default=text[:4000],
            required=required,
            max_length=4000,
        )
        self.add_item(self.field)
        self.method = None
        if converted:
            self.method = discord.ui.Select(
                placeholder=_t(guild_id, "Choose a voting method"),
                options=[
                    discord.SelectOption(
                        label=_rule_label(v.RULES[key], guild_id)[:100], value=key,
                        description=_shortened(_rule_blurb(v.RULES[key], guild_id), 100),
                        default=key == rule_key,
                    )
                    for key in v.RULES_WITHOUT_SETTINGS
                ],
            )
            self.add_item(discord.ui.Label(
                text=_t(guild_id, "Voting method"), component=self.method
            ))
            self.add_item(discord.ui.TextDisplay(_t(
                guild_id, "Votes already cast in the Discord poll are not copied, and that poll "
                          "doesn't change.",
            )))
        self.extras = extras
        self.quorum = None
        if "quorum" in (extras or {}):
            self.quorum = discord.ui.TextInput(
                label=_t(guild_id, "Quorum: ballots needed (optional)")[:45],
                default=str(extras["quorum"] or ""),
                required=False,
                max_length=20,
            )
            self.add_item(self.quorum)
        self.switches = None
        labels = {
            "blank_ballots": "Allow blank ballots, to take part without choosing",
            "mention_role": "Mention the role when voting opens and with the reminder",
        }
        offered = [name for name in labels if name in (extras or {})]
        if offered:
            self.switches = discord.ui.CheckboxGroup(required=False, min_values=0, max_values=len(offered), options=[
                discord.CheckboxGroupOption(
                    label=_t(guild_id, labels[name])[:100], value=name, default=extras[name]
                )
                for name in offered
            ])
            self.add_item(discord.ui.Label(
                text=_t(guild_id, "More settings"), component=self.switches
            ))

    async def on_submit(self, interaction: discord.Interaction):
        values = {}
        if self.title_field is not None:
            values["title"] = self.title_field.value
        if self.method is not None:
            values["rule_key"] = self.method.values[0]
        if self.extras is not None:
            values["extras"] = dict(self.extras)
            if self.quorum is not None:
                values["extras"]["quorum"] = self.quorum.value
            if self.switches is not None:
                for option in self.switches.options:
                    values["extras"][option.value] = option.value in self.switches.values
        await self.submit(interaction, self.field.value, **values)


class RetryOptionsView(_Menu):
    """Reopen a refused form with what was typed."""

    def __init__(self, guild_id: int | None, submit, text: str, **form):
        super().__init__(guild_id)
        self.submit = submit
        self.text = text
        self.submitted = False
        self.form = form  # the other arguments of `OptionsForm`
        button = discord.ui.Button(
            label=_t(guild_id, "Edit the options"), style=discord.ButtonStyle.primary
        )
        button.callback = self.on_edit
        self.add_item(button)

    async def on_edit(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            OptionsForm(self.guild_id, self.on_resubmit, self.text, **self.form)
        )

    async def on_resubmit(self, interaction: discord.Interaction, text: str, **values):
        if self.submitted:  # the form can be open twice, on a phone and a computer
            return await interaction.response.send_message(
                _t(self.guild_id, "You already sent these options."), ephemeral=True
            )
        self.submitted = True
        try:
            await self.submit(interaction, text, **values)
        except Exception:
            self.submitted = False
            self.text = text
            self.form = self.form | values
            raise
        # The answer has its own button if the options were refused again.
        self.stop()
        if self.edit_message is not None:
            try:
                await self.edit_message(view=None)
            except DISCORD_ERRORS as exc:
                log.info("Couldn't remove the button of a refused form: %s", exc)

    def expire(self) -> dict:
        """Give back what was typed, as nothing else has it."""
        text = _t(self.guild_id, "This menu has expired. Open it again.")
        reply = _with_options(text, self.text)
        if "file" in reply:
            reply["attachments"] = [reply.pop("file")]
        return {**reply, "view": None}


def _with_options(message: str, options: str) -> dict:
    """Return the arguments of a message that repeats typed options, in a file if needed."""
    whole = f"{message}\n```\n{options}\n```"
    if len(whole) <= 2000 and "```" not in options:
        return {"content": whole}
    return {
        "content": message, "file": discord.File(io.BytesIO(options.encode()), "options.txt")
    }


async def _submit_options(
    interaction: discord.Interaction,
    text: str,
    *,
    poll: dict,
    title: str | None = None,
    missing: list[str] | None = None,
    extras: dict | None = None,
    rule_key: str | None = None,
):
    """Create the poll described by `poll` with the options typed in a form.

    A copy of a poll has a `title` field, and `missing` lists what couldn't be copied. So does a
    poll made from one of Discord's, whose `rule_key` was chosen in the form.
    """
    copy = missing is not None
    if rule_key is not None:
        poll = poll | {"rule_key": rule_key}
    if title is not None:
        poll = poll | {"title": title.strip() or poll["title"]}
    if extras is not None:
        poll = poll | extras
    # The person's permissions can have changed since the form was opened.
    refusal = (copy and _create_refusal(interaction)) or _settings_refusal(
        interaction, poll, copy=copy
    )
    if refusal:
        # The command has to be used again: give back what was typed.
        return await interaction.response.send_message(
            **_with_options(refusal, text), ephemeral=True
        )
    notes = list(missing or [])
    allowed = poll
    if poll.get("mention_role") and not _may_mention_role(interaction, poll):
        allowed = poll | {"mention_role": False}
        notes.append("mention")
    refusal = await _create_poll(interaction, option_lines=text, **allowed)
    if refusal:
        form = {
            "dates": poll.get("time_zone") is not None,
            "required": not poll["open_submissions"],
        }
        if copy:
            form["title"] = poll["title"]
        if rule_key is not None:
            form |= {"converted": True, "rule_key": rule_key}
        if extras is not None:
            form["extras"] = _offered_extras(interaction, poll)
        view = RetryOptionsView(
            interaction.guild_id,
            functools.partial(_submit_options, poll=poll, missing=missing),
            text,
            **form,
        )
        await interaction.response.send_message(
            refusal, view=view.sent_by(interaction), ephemeral=True
        )
    elif notes:
        await interaction.followup.send(
            "\n".join(_not_copied_text(interaction.guild_id, what) for what in notes),
            ephemeral=True,
        )


def _not_copied_text(guild_id: int | None, what: str) -> str:
    if what == "suggestions":
        return _t(guild_id, "Not copied: the options that members suggested.")
    if what == "duration":
        return _t(
            guild_id,
            "Not copied: the duration, which the old poll didn't keep. Set it with "
            "`/election edit` if needed.",
        )
    if what == "mention":
        return _t(guild_id, "The role won't be mentioned, because you can't mention it yourself.")
    if what == "reminder":
        return _t(guild_id, "Not copied: the reminder, which needs a longer duration.")
    return _t(guild_id, "Not copied: the start time, so voting is already open.")


def _create_refusal(interaction: discord.Interaction) -> str | None:
    """Say why the person may not use `/election create` here, as far as the bot can know.

    A server's Integrations settings aren't read: they restrict this command separately.
    """
    permissions = interaction.permissions
    channel = interaction.channel
    if isinstance(channel, discord.Thread):
        can_write = permissions.send_messages_in_threads and (
            not channel.locked or permissions.manage_threads
        )
    else:
        can_write = permissions.send_messages
    if permissions.use_application_commands and can_write:
        return None
    return _t(interaction.guild_id, "You can't create polls in this channel.")


async def _create_poll(interaction: discord.Interaction, **poll) -> str | None:
    """Create a poll and post it as the answer. `poll` is given to `services.create_election`.

    If it is refused, nothing is sent: return the reason.
    """
    try:
        e = await services.create_election(
            store,
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            creator_id=interaction.user.id,
            typed_in=_language(interaction.guild_id),
            **poll,
        )
    except v.BallotError as err:
        return _refusal_text(interaction.guild_id, err)

    try:
        response = await interaction.response.send_message(embed=poll_embed(e), view=poll_view(e))
        e.message_id = response.message_id
    except Exception as exc:
        # Discord may have posted the poll all the same, and people may already vote in it.
        try:
            e.message_id = (await interaction.original_response()).id
        except discord.NotFound:
            await _delete_elections(e)  # without a message, nobody could vote in it
            raise exc from None
    try:
        await store.save(e)
    except Exception:
        # The poll works. `auto_close` saves its message number later.
        log.exception("Couldn't save the message number of election %s", e.id)
    if e.is_open:  # before the private notes below, which can fail
        await _announce_opening(interaction.client, e)
    # Creating a poll answers a command, which needs no permission. Updating it does.
    needed = {
        "view_channel": "View Channel",
        "send_messages": "Send Messages",
        "embed_links": "Embed Links",
        "read_message_history": "Read Message History",
    }
    if isinstance(interaction.channel, discord.Thread):
        del needed["send_messages"]
        needed["send_messages_in_threads"] = "Send Messages in Threads"
    missing = [
        _t(e.guild_id, label)
        for name, label in needed.items()
        if not getattr(interaction.app_permissions, name)
    ]
    if missing:
        await interaction.followup.send(
            _t(
                e.guild_id,
                "DOVE can't update this poll or post its results until it has these permissions "
                "in this channel: {permissions}.",
                permissions=", ".join(f"**{label}**" for label in missing),
            ),
            ephemeral=True,
        )
    if e.mention_role:
        role = interaction.guild.get_role(e.eligible_role_id)
        if not _can_mention(role, interaction.app_permissions):
            await interaction.followup.send(
                _t(
                    e.guild_id,
                    "DOVE can't notify <@&{role}> yet. Allow anyone to mention this role, or give "
                    "DOVE the permission **Mention @everyone, @here, and All Roles** in this "
                    "channel.",
                    role=e.eligible_role_id,
                ),
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )


@bot.tree.context_menu(name="Copy this poll")
@app_commands.guild_only()
async def copy_poll(interaction: discord.Interaction, message: discord.Message):
    guild_id = interaction.guild_id
    e = next((e for e in store.in_guild(guild_id) if e.message_id == message.id), None)
    # The same answer for a poll the person can't see, so as not to reveal it.
    if e is None or not await _can_see(interaction, e):
        return await interaction.response.send_message(
            _t(guild_id, "This isn't a poll. Use this on the message where DOVE posted a poll."),
            ephemeral=True,
        )
    poll, names, missing = services.copy_poll(e)
    refusal = _create_refusal(interaction) or _settings_refusal(interaction, poll, copy=True)
    if refusal:
        return await interaction.response.send_message(refusal, ephemeral=True)
    await interaction.response.send_modal(
        OptionsForm(
            guild_id,
            functools.partial(_submit_options, poll=poll, missing=missing),
            "\n".join(names),
            title=poll["title"],
            required=not poll["open_submissions"],
            dates=poll["time_zone"] is not None,
        )
    )


@bot.tree.context_menu(name="Turn into a DOVE poll")
@app_commands.guild_only()
async def convert_poll(interaction: discord.Interaction, message: discord.Message):
    """Discord gives the content of a message to the menu used on it, without any intent."""
    guild_id = interaction.guild_id
    if message.poll is None:
        return await interaction.response.send_message(
            _t(guild_id, "There is no Discord poll in this message. Use this on a poll made with "
                         "Discord's own **Create Poll**."),
            ephemeral=True,
        )
    refusal = _create_refusal(interaction)
    if refusal:
        return await interaction.response.send_message(refusal, ephemeral=True)
    poll, names = services.poll_from_discord(
        message.poll.question,
        # An answer may only have an emoji.
        [answer.text or (answer.emoji.name if answer.emoji else "")
         for answer in message.poll.answers],
    )
    await interaction.response.send_modal(
        OptionsForm(
            guild_id,
            functools.partial(_submit_options, poll=poll, missing=[]),
            "\n".join(names),
            title=poll["title"],
            converted=True,
        )
    )


def _match_choices(choices: list[tuple[str, int]], current) -> list[app_commands.Choice[int]]:
    typed = str(current).lower()
    return [
        app_commands.Choice(name=name[:100], value=value)
        for name, value in choices
        if typed in name.lower()
    ][:25]


def _polls(*statuses: str, managed: bool = False):
    """Suggest the visible polls in one of these states (any state if none is given)."""

    async def autocomplete(interaction: discord.Interaction, current):
        return _match_choices(
            [
                # The state comes first: long names are cut at the end.
                (f"#{e.id} · {_state_label(e)} · {e.title}", e.id)
                for e in store.in_guild(interaction.guild_id)
                if (not statuses or e.status in statuses)
                and (not managed or can_manage(interaction, e))
                and _known_to_see(interaction, e)
            ],
            current,
        )

    return autocomplete


async def _poll_being_typed(interaction: discord.Interaction) -> Election | None:
    election_id = getattr(interaction.namespace, "election_id", None)
    e = store.get(election_id, interaction.guild_id) if isinstance(election_id, int) else None
    return e if e and _known_to_see(interaction, e) else None


async def _option_numbers(interaction: discord.Interaction, current):
    e = await _poll_being_typed(interaction)
    options = e.candidates if e else []
    return _match_choices([(f"{i}. {name}", i) for i, name in enumerate(options, 1)], current)


async def _submission_numbers(interaction: discord.Interaction, current):
    e = await _poll_being_typed(interaction)
    pending = e.pending_options if e else []
    return _match_choices([(f"#{item.id} {item.name}", item.id) for item in pending], current)


def _submission_text(e: Election, proposal: OptionSubmission) -> str:
    description = _md(proposal.description) or _t(e.guild_id, "*none*")
    return f"**{_md(proposal.name)}**\n{_t(e.guild_id, 'Description:')} {description}"


async def _suggest(interaction: discord.Interaction, e: Election, option: str, description: str):
    """Record a suggestion and post it in the poll's channel for approval."""
    # Saving and posting the suggestion can take more than Discord's 3 seconds.
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        proposal = services.suggest_option(
            e,
            str(interaction.user.id),
            option,
            description,
            is_manager=can_manage(interaction, e),
        )
    except v.BallotError as err:
        return await interaction.followup.send(
            i18n.ballot_error(err, _language(e.guild_id)), ephemeral=True
        )
    await store.save(e)
    # Post anonymized submission embed to the channel
    # Build the embed with anonymized submitter
    with _server_language():
        em = discord.Embed(
            title=_t(e.guild_id, "Suggestion #{id}", id=proposal.id),
            description=_submission_text(e, proposal),
            color=0x23395B,
        )
        em.add_field(
            name=_t(e.guild_id, "Suggested by"),
            value=_t(e.guild_id, "A member"),
            inline=True,
        )
        em.set_footer(text=_t(e.guild_id, "Poll #{id}", id=e.id))

        # Only the poll creator and admins can use these buttons
        view = discord.ui.View(timeout=None)
        view.add_item(AcceptOptionButton(e.id, proposal.id))
        view.add_item(RejectOptionButton(e.id, proposal.id))
        view.add_item(WithdrawSuggestionButton(e.id, proposal.id))

    # Post to the channel
    try:
        channel = interaction.client.get_channel(
            e.channel_id
        ) or await interaction.client.fetch_channel(e.channel_id)
        message = await channel.send(embed=em, view=view)
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't post option submission %s: %s", proposal.id, exc)
        # Without a message, this answer is the only place to withdraw it.
        own = discord.ui.View(timeout=None)
        own.add_item(WithdrawSuggestionButton(e.id, proposal.id))
        return await interaction.followup.send(
            _t(
                e.guild_id,
                "**{option}** sent for approval (#{number}), but it couldn't be posted in the "
                "poll's channel. Tell the poll creator, who can find it with `/election "
                "review_options`.",
                option=_md(proposal.name),
                number=proposal.id,
            ),
            view=own,
            ephemeral=True,
        )
    proposal.message_id = message.id
    # Track this message ID so we can wipe it on start
    e.proposal_message_ids.append(message.id)
    await store.save(e)
    if proposal.review_status == "withdrawn":  # by `/privacy erase`, while it was being posted
        await _update_submission_message(interaction.client, e, proposal)

    await interaction.followup.send(
        _t(
            e.guild_id,
            "**{option}** sent for approval (#{number}).",
            option=_md(proposal.name),
            number=proposal.id,
        ),
        ephemeral=True,
    )


@election.command(
    name="suggest", description="Suggest an option for a poll / Proposer une option"
)
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.describe(
    option="The option to add / L'option à ajouter",
    description="Optional short explanation or link / Explication ou lien facultatif",
)
@app_commands.autocomplete(election_id=_polls("submitting", "nominating"))
async def suggest(
    interaction: discord.Interaction,
    election_id: int,
    option: app_commands.Range[str, 1, 60],
    description: app_commands.Range[str, 1, 500] | None = None,
):
    e = await _get(interaction, election_id)
    if not e:
        return
    await _suggest(interaction, e, option, description or "")


@_for_everyone
async def _update_submission_message(bot: commands.Bot, e: Election, proposal: OptionSubmission):
    if not proposal.message_id:
        return
    try:
        channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
        message = await channel.fetch_message(proposal.message_id)
        embed = message.embeds[0].copy()
        # The option can have been renamed, or removed after its approval.
        embed.description = _submission_text(e, proposal)
        for index, shown in reversed(list(enumerate(embed.fields))):
            if shown.name in ("Decision", i18n._FR["Decision"]):
                embed.remove_field(index)
        status = (
            _t(e.guild_id, "Approved")
            if proposal.review_status == "approved"
            else _t(e.guild_id, "Rejected")
        )
        # A withdrawal doesn't name anyone: suggestions are anonymous.
        value = (
            _t(e.guild_id, "Withdrawn by its author")
            if proposal.review_status == "withdrawn"
            else _t(
                e.guild_id,
                "{status} by <@{reviewer}>",
                status=status,
                reviewer=proposal.reviewed_by,
            )
        )
        embed.add_field(name=_t(e.guild_id, "Decision"), value=value, inline=True)
        await message.edit(embed=embed, view=None)
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't update option submission %s: %s", proposal.id, exc)


@election.command(
    name="review_options",
    description="List the suggestions waiting for approval / Lister les propositions à valider",
)
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(election_id=_polls("submitting", "nominating"))
async def review_options(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    is_poller = interaction.user.id == e.creator_id or (
        hasattr(interaction, "permissions") and interaction.permissions.manage_guild
    )
    if not e.pending_options:
        return await interaction.response.send_message(
            _t(e.guild_id, "No suggestions are waiting for approval."), ephemeral=True
        )
    lines = []
    for item in e.pending_options:
        submitter = _mention(e, item.user_id) if is_poller else _t(e.guild_id, "A member")
        status = item.review_status or "pending"
        status_text = {
            "approved": _t(e.guild_id, "Approved"),
            "rejected": _t(e.guild_id, "Rejected"),
            "cancelled": _t(e.guild_id, "Poll cancelled."),
            "pending": _t(e.guild_id, "Waiting for approval"),
        }.get(status, status)
        desc = item.description or ""
        lines.append(
            f"**#{item.id}** {_md(item.name)} ({submitter})\n"
            f"{_t(e.guild_id, 'Status:')} {status_text}" + (f"\n{_md(desc)}" if desc else "")
        )
    await _send_lines(interaction, lines)


@election.command(
    name="approve_option", description="Approve a suggested option / Valider une option proposée"
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    submission_id="The number shown by /election review_options / Numéro de la proposition",
)
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", managed=True),
    submission_id=_submission_numbers,
)
async def approve_option(interaction: discord.Interaction, election_id: int, submission_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    await interaction.response.defer(ephemeral=True)
    proposal, error = await _apply_option_review(interaction, e, submission_id, accept=True)
    if error:
        return await interaction.followup.send(error, ephemeral=True)
    await _update_submission_message(interaction.client, e, proposal)
    schedule_refresh(interaction.client, e)
    await interaction.followup.send(
        _t(
            e.guild_id,
            "**{option}** added to the poll.",
            option=_md(proposal.name),
        ),
        ephemeral=True,
    )


@election.command(
    name="reject_option", description="Reject a suggested option / Refuser une option proposée"
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    submission_id="The number shown by /election review_options / Numéro de la proposition",
    member="Reject everything this member suggested / Refuser toutes ses propositions",
    everything="Reject every suggestion / Refuser toutes les propositions",
)
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", managed=True),
    submission_id=_submission_numbers,
)
async def reject_option(
    interaction: discord.Interaction,
    election_id: int,
    submission_id: int | None = None,
    member: discord.User | None = None,
    everything: bool = False,
):
    e = await _get(interaction, election_id)
    if not e:
        return
    # Before anything else: any other answer would tell who made a suggestion.
    if not can_manage(interaction, e):
        return await interaction.response.send_message(_not_manager_text(e), ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    if (submission_id is not None) + (member is not None) + everything != 1:
        return await interaction.followup.send(
            _t(e.guild_id, "Choose one: a suggestion, a member, or everything."), ephemeral=True
        )
    if submission_id is not None:
        numbers = [submission_id]
    else:
        numbers = [
            item.id
            for item in e.pending_options
            if everything or item.user_id == str(member.id)
        ]
    rejected, error = [], None
    for number in numbers:
        proposal, error = await _apply_option_review(interaction, e, number, accept=False)
        if not error:
            rejected.append(proposal)
        elif submission_id is None and all(item.id != number for item in e.pending_options):
            error = None  # withdrawn by its author or reviewed by someone else meanwhile
        else:
            break
    for proposal in rejected:
        await _update_submission_message(interaction.client, e, proposal)
    if error:
        text = error
    elif not rejected:
        text = _t(e.guild_id, "No suggestions are waiting for approval.")
    elif len(rejected) == 1:
        text = _t(e.guild_id, "**{option}** rejected.", option=_md(rejected[0].name))
    else:
        text = _t(e.guild_id, "{count} suggestions rejected.", count=len(rejected))
    await interaction.followup.send(text, ephemeral=True)


@election.command(
    name="option_recap",
    description="List every suggestion and its status / Lister toutes les propositions",
)
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(election_id=_polls())
async def option_recap(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not e.option_submissions:
        return await interaction.response.send_message(
            _t(e.guild_id, "No suggestions yet."), ephemeral=True
        )
    # Check if user can see submitter info
    is_poller = interaction.user.id == e.creator_id or (
        hasattr(interaction, "permissions") and interaction.permissions.manage_guild
    )
    lines = []
    for submission in e.option_submissions:
        submitter = _mention(e, submission.user_id) if is_poller else _t(e.guild_id, "A member")
        status = submission.review_status or "pending"
        status_text = {
            "approved": _t(e.guild_id, "Approved"),
            "rejected": _t(e.guild_id, "Rejected"),
            "cancelled": _t(e.guild_id, "Poll cancelled."),
            "pending": _t(e.guild_id, "Waiting for approval"),
        }.get(status, status)
        desc = _md(submission.description) or _t(e.guild_id, "*none*")
        lines.append(
            f"**#{submission.id}** {_md(submission.name)} ({submitter})\n"
            f"{_t(e.guild_id, 'Description:')} {desc}\n"
            f"{_t(e.guild_id, 'Status:')} {status_text}"
            + (
                f"\n{_t(e.guild_id, 'Reviewed by:')} <@{submission.reviewed_by}>"
                if submission.reviewed_by
                else ""
            )
        )
    await _send_lines(interaction, lines)


@election.command(
    name="option_info",
    description="Show an option's description / Afficher la description d'une option",
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    option_number="Option number shown in the poll / Numéro de l'option",
)
@app_commands.autocomplete(election_id=_polls(), option_number=_option_numbers)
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
                "**{option}** has no description.",
                option=_md(option),
            ),
            ephemeral=True,
        )
    embed = discord.Embed(title=_md(option), description=_md(description), color=COLOR)
    await interaction.response.send_message(
        embed=embed,
        ephemeral=_is_elsewhere(interaction, e),
        allowed_mentions=discord.AllowedMentions.none(),
    )


@election.command(
    name="describe_option", description="Add or change an option's description / Décrire une option"
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    option_number="Option number shown in the poll / Numéro de l'option",
    description="Short explanation or link, up to 500 characters / Explication ou lien",
)
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", "draft", "scheduled", "open", managed=True),
    option_number=_option_numbers,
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
            _t(e.guild_id, "Only the poll creator or someone with **Manage Server** can do "
                           "that."),
            ephemeral=True,
        )
    if not services.accepts_votes(e) and not services.is_not_started(e):
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "You can't change descriptions once the poll is closed.",
            ),
            ephemeral=True,
        )
    if count_effective_ballots(e):
        return await interaction.response.send_message(
            _t(e.guild_id, "You can't change descriptions once someone has voted."),
            ephemeral=True,
        )
    if not 1 <= option_number <= len(e.candidates):
        return await interaction.response.send_message(
            _t(e.guild_id, "Choose an option number from 1 to {count}.", count=len(e.candidates)),
            ephemeral=True,
        )
    option = e.candidates[option_number - 1]
    e.option_descriptions[option] = description.strip()
    await store.save(e)
    schedule_refresh(interaction.client, e)
    await interaction.response.send_message(
        _t(e.guild_id, "Description of **{option}** saved.", option=_md(option)), ephemeral=True
    )


@election.command(
    name="candidates",
    description="See who suggested each option / Voir qui a proposé chaque option",
)
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(election_id=_polls(managed=True))
async def candidates(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the poll creator or someone with **Manage Server** can do "
                           "that."),
            ephemeral=True,
        )
    submitters = {**e.candidate_users, **e.option_submitters}
    if not submitters:
        return await interaction.response.send_message(
            _t(e.guild_id, "None of the options were suggested by members."),
            ephemeral=True,
        )
    colon = _t(e.guild_id, ": ")
    lines = [f"**{_md(name)}**{colon}{_mention(e, user_id)}" for name, user_id in submitters.items()]
    await _send_lines(interaction, lines)


@election.command(name="start", description="Open voting / Ouvrir le vote")
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", "draft", "scheduled", managed=True),
)
async def start(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the poll creator or someone with **Manage Server** can do "
                           "that."),
            ephemeral=True,
        )
    # Acknowledge first: if that fails, the poll must not have changed.
    await interaction.response.defer(ephemeral=True)
    async with _close_locks.setdefault(e.id, asyncio.Lock()):  # shutdown waits for it
        try:
            if services.is_not_started(e):
                services.check_before_dates(e, time.time())
            undo = services.start_election(e)
        except v.BallotError as err:
            return await interaction.followup.send(
                i18n.ballot_error(err, _language(e.guild_id)), ephemeral=True
            )
        try:
            await store.save(e)
        except Exception:
            undo()
            log.exception("Couldn't save that election %s opened", e.id)
            schedule_refresh(interaction.client, e)  # it may have been shown as open
            return await interaction.followup.send(
                _t(e.guild_id, "Voting couldn't be opened, so nothing changed. Please try again."),
                ephemeral=True,
            )
        _schedule_proxy_notices(interaction.client, e)
        await _refresh_poll_message(interaction.client, e)
        await _announce_opening(interaction.client, e)
        if e.proposal_message_ids:
            await _delete_proposal_messages(interaction.client, e)
            await store.save(e)
    await interaction.followup.send(_t(e.guild_id, "Voting is open."), ephemeral=True)


async def _send_lines(interaction: discord.Interaction, lines: list[str]):
    """Reply privately with lines of text, split to fit Discord's 2,000-character limit."""
    send = interaction.response.send_message
    for chunk in _join_chunks(lines, 1800):
        await send(chunk, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        send = interaction.followup.send


def _can_see_channel(interaction: discord.Interaction, channel) -> bool | None:
    """Tell whether the caller can see a poll's channel. None: only Discord can tell."""
    if channel is None:
        return None
    try:
        permissions = channel.permissions_for(interaction.user)
    except discord.ClientException:  # a thread whose parent channel isn't cached
        return None
    if not permissions.view_channel:
        return False
    # Reading the chat of a voice channel also takes the right to join it.
    if isinstance(channel, discord.VoiceChannel | discord.StageChannel) and not permissions.connect:
        return False
    if isinstance(channel, discord.Thread) and channel.is_private():
        if permissions.manage_threads:
            return True
        # Not channel.members: without the members intent, it can keep people who left.
        return None
    return True


def _known_to_see(interaction: discord.Interaction, e: Election) -> bool | None:
    """Tell whether the caller can see a poll, without asking Discord. None: unknown."""
    if interaction.channel_id == e.channel_id:
        return True
    return _can_see_channel(interaction, interaction.guild.get_channel_or_thread(e.channel_id))


async def _can_see(interaction: discord.Interaction, e: Election) -> bool:
    known = _known_to_see(interaction, e)
    if known is not None:
        return known
    try:
        channel = interaction.guild.get_channel_or_thread(
            e.channel_id
        ) or await interaction.guild.fetch_channel(e.channel_id)
        known = _can_see_channel(interaction, channel)
        if known is None:
            await channel.fetch_member(interaction.user.id)  # NotFound if not in the thread
            known = True
        return known
    except (discord.NotFound, discord.Forbidden) as exc:
        # The channel was deleted or is closed to the bot: its poll can still be managed.
        # Any other NotFound means that the caller isn't in the thread.
        channel_is_gone = isinstance(exc, discord.Forbidden) or exc.code == 10003
        return channel_is_gone and can_manage(interaction, e)
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't check who can see election %s: %s", e.id, exc)
        return False


async def _get(interaction: discord.Interaction, election_id: int) -> Election | None:
    e = store.get(election_id, interaction.guild_id)
    if not e or not await _can_see(interaction, e):
        await interaction.response.send_message(
            _t(interaction.guild_id, "There is no poll #{id} on this server.", id=election_id),
            ephemeral=True,
        )
        return None
    await store.load_ballots(e)
    return e


@election.command(
    name="close",
    description="Close a poll and show its result / Clôturer le sondage et afficher le résultat",
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage"
)
@app_commands.autocomplete(election_id=_polls("open", managed=True))
async def close(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the poll creator or someone with **Manage Server** can do "
                           "that."),
            ephemeral=True,
        )
    if e.status in ("submitting", "nominating", "draft", "scheduled"):
        return await interaction.response.send_message(
            _t(e.guild_id, "Voting isn't open yet. Open it with `/election start`."),
            ephemeral=True,
        )
    if not e.is_open:
        return await interaction.response.send_message(
            _t(e.guild_id, "This poll is already closed."), ephemeral=True
        )
    await interaction.response.defer(ephemeral=True)
    await _close_and_reply(interaction, e)


@election.command(name="edit", description="Change a poll's settings / Modifier un sondage")
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    title="Before voting opens / Avant l'ouverture du vote",
    duration_minutes="How long voting lasts, from now if it is open; 0 for no limit / Durée du vote",
    start_at="Before voting opens, like 2026-12-25T18:00+00:00 / Heure de début",
    reminder_minutes="Reminder this long before voting closes; 0 for none / Rappel avant la clôture",
)
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", "draft", "scheduled", "open", managed=True),
)
async def edit(
    interaction: discord.Interaction,
    election_id: int,
    title: app_commands.Range[str, 1, 150] | None = None,
    duration_minutes: app_commands.Range[int, 0, 60 * 24 * 30] | None = None,
    start_at: app_commands.Range[str, 1, 50] | None = None,
    reminder_minutes: app_commands.Range[int, 0, 60 * 24 * 30] | None = None,
):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the poll creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    await interaction.response.defer(ephemeral=True)
    silenced = False
    may_mention = True
    if e.mention_role:  # before the lock, under which the reminder may be posted
        may_mention = await _may_mention_in_poll(interaction, e)
    async with _close_locks.setdefault(e.id, asyncio.Lock()):  # an opening may be undone
        reminded = e.reminded_for is not None
        try:
            services.edit_election(
                e,
                title=title,
                duration_minutes=duration_minutes,
                start_at=start_at,
                reminder_minutes=reminder_minutes,
            )
        except v.BallotError as err:
            return await interaction.followup.send(
                i18n.ballot_error(err, _language(e.guild_id)), ephemeral=True
            )
        changed = duration_minutes is not None or reminder_minutes is not None
        if e.mention_role and reminded and changed and e.reminder_minutes:
            # The reminder is posted again: that would let them mention a role they can't mention.
            if not may_mention:
                e.mention_role, silenced = False, True
        await store.save(e)
    await _refresh_poll_message(interaction.client, e)
    text = _t(e.guild_id, "Poll updated.")
    if silenced:
        text += " " + _t(
            e.guild_id,
            "The new reminder won't mention the role, because you can't mention it yourself.",
        )
    await interaction.followup.send(text, ephemeral=True)


async def _post_notice(bot: commands.Bot, e: Election, text: str, nonce: str):
    """Post a text about a poll in its channel, mentioning the poll's role if this was asked.

    Discord ignores the same `nonce` sent twice, so a lost answer doesn't mention the role again.
    """
    mentions = discord.AllowedMentions.none()
    if e.mention_role and e.eligible_role_id is not None:
        text = f"<@&{e.eligible_role_id}> {text}"
        # Only this role: the title is typed by a member.
        mentions.roles = [discord.Object(e.eligible_role_id)]
    channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
    await channel.send(f"{text}\n{_poll_link(e)}", allowed_mentions=mentions, nonce=nonce)


@_for_everyone
async def _announce_opening(bot: commands.Bot, e: Election):
    """Tell the poll's role that voting is open. Call it once, after the opening is saved."""
    if not e.mention_role:
        return
    try:
        await _post_notice(
            bot, e, _t(e.guild_id, "Voting is open in **{title}**.", title=_md(e.title)),
            f"o{e.message_id or e.id}",
        )
    except Exception:
        # Voting is open all the same, and trying again could mention the role twice.
        log.warning("Couldn't announce that election %s opened", e.id, exc_info=True)


@_for_everyone
async def _send_reminder(bot: commands.Bot, e: Election):
    # Recorded first: after a failure, no reminder is better than one every 20 seconds.
    e.reminded_for = e.closes_at
    await store.save(e)
    try:
        await _post_notice(
            bot,
            e,
            _t(
                e.guild_id,
                "Voting in **{title}** closes {time}.",
                title=_md(e.title),
                time=f"<t:{int(e.closes_at)}:R>",
            ),
            # The end of the closing time: a nonce has 25 characters at most.
            f"m{e.message_id or e.id}-{int(e.closes_at) % 1000}",
        )
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't send the reminder of election %s: %s", e.id, exc)


class ConfirmView(_Menu):
    """Ask before doing something that can't be undone.

    `action` must check the person's rights again: they can change before the click.
    """

    def __init__(self, guild_id: int, label: str, action):
        super().__init__(guild_id)
        self.action = action
        button = discord.ui.Button(label=label, style=discord.ButtonStyle.danger)
        button.callback = self.on_confirm
        self.add_item(button)

    async def on_confirm(self, interaction: discord.Interaction):
        await self._run(interaction, self.action)

    async def _run(self, interaction: discord.Interaction, action):
        self.stop()
        await interaction.response.defer()
        try:
            text = await action(interaction)
        except v.BallotError as err:
            text = i18n.ballot_error(err, _language(interaction.guild_id))
        except Exception as error:
            await _report_failure(interaction, error, "A confirmation")
            with contextlib.suppress(*DISCORD_ERRORS):
                await interaction.edit_original_response(view=None)
            return
        await interaction.edit_original_response(content=text, view=None)

    def expire(self) -> dict:
        return {
            "content": _t(self.guild_id, "This confirmation has expired. Nothing was changed."),
            "view": None,
        }


class EraseView(ConfirmView):
    """The confirmation of `/privacy erase`, with a second choice for unfinished polls."""

    def __init__(self, guild_id: int, label: str, action, withdraw_label: str, withdraw_action):
        super().__init__(guild_id, label, action)
        self.withdraw_action = withdraw_action
        button = discord.ui.Button(label=withdraw_label, style=discord.ButtonStyle.danger)
        button.callback = self.on_withdraw
        self.add_item(button)

    async def on_withdraw(self, interaction: discord.Interaction):
        await self._run(interaction, self.withdraw_action)


async def _delete_proposal_messages(bot: commands.Bot, e: Election):
    for message_id in e.proposal_message_ids:
        with contextlib.suppress(*DISCORD_ERRORS):  # already deleted, or out of reach
            channel = bot.get_channel(e.channel_id) or await bot.fetch_channel(e.channel_id)
            await (await channel.fetch_message(message_id)).delete()
    e.proposal_message_ids = []


async def cancel_election(bot: commands.Bot, e: Election) -> bool:
    """Cancel a poll. Return False if this couldn't be saved: the poll then goes on."""
    async with _close_locks.setdefault(e.id, asyncio.Lock()):
        try:
            with _undoable_save():
                undo = services.cancel_election(e)
                try:
                    await store.save(e)
                except Exception:
                    undo()
                    raise
        except v.BallotError:
            raise
        except Exception:
            log.exception("Couldn't save that election %s was cancelled", e.id)
            # A refresh in the meantime may have shown it as cancelled.
            await _cancel_refresh(e)
            schedule_refresh(bot, e)
            return False
        await _refresh_poll_message(bot, e)
        await _delete_proposal_messages(bot, e)
        try:
            await store.save(e)
        except Exception:
            # `auto_close` tries again.
            log.exception("Couldn't save the deleted messages of election %s", e.id)
        return True


@election.command(name="cancel", description="Cancel a poll for good / Annuler un sondage")
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", "draft", "scheduled", "open", managed=True),
)
async def cancel(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the poll creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if not e.is_open and not services.is_not_started(e):
        return await interaction.response.send_message(_not_open_text(e), ephemeral=True)

    async def action(click: discord.Interaction) -> str:
        if not can_manage(click, e):
            return _not_manager_text(e)
        if not await cancel_election(click.client, e):
            return _t(
                e.guild_id, "The poll couldn't be cancelled, so nothing changed. Please try again."
            )
        return _t(e.guild_id, "Poll cancelled.")

    await interaction.response.send_message(
        _t(
            e.guild_id,
            "Cancel **{title}**? Voting stops and no results are published. This can't be undone.",
            title=_md(e.title),
        ),
        view=ConfirmView(e.guild_id, _t(e.guild_id, "Cancel the poll"), action).sent_by(interaction),
        ephemeral=True,
    )


@election.command(
    name="delete", description="Delete a finished poll and its ballots / Supprimer un sondage terminé"
)
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(election_id=_polls("closed", "cancelled", managed=True))
async def delete(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Only the poll creator or someone with **Manage Server** can do that."),
            ephemeral=True,
        )
    if e.is_open or services.is_not_started(e):
        return await interaction.response.send_message(
            _t(e.guild_id, "Close or cancel this poll before deleting it."), ephemeral=True
        )

    async def action(click: discord.Interaction) -> str:
        if not can_manage(click, e):
            return _not_manager_text(e)
        await _delete_elections(e)
        return _t(e.guild_id, "Poll deleted.")

    await interaction.response.send_message(
        _t(
            e.guild_id,
            "Delete **{title}** and all its ballots? Messages already posted stay in the channel. "
            "This can't be undone.",
            title=_md(e.title),
        ),
        view=ConfirmView(e.guild_id, _t(e.guild_id, "Delete the poll"), action).sent_by(interaction),
        ephemeral=True,
    )


async def _has_left(client: discord.Client, guild_id: int) -> bool:
    """Ask Discord whether a server removed the bot. The client's own list of servers is out of
    date after a lost connection. If Discord doesn't answer, the bot counts as still there."""
    try:
        async with asyncio.timeout(5):  # the loop also closes polls
            await client.fetch_guild(guild_id, with_counts=False)
    except (discord.NotFound, discord.Forbidden):
        return True
    except DISCORD_ERRORS as exc:
        log.warning("Couldn't check whether a server removed the bot: %s", exc)
        return False
    services.note_guild(store, guild_id, None)
    return False


async def _delete_elections(*elections: Election, unless=lambda e: False):
    """Delete polls, except those for which `unless` is true once nothing else uses them."""
    async with contextlib.AsyncExitStack() as stack:
        for e in sorted(elections, key=lambda e: e.id):
            lock = _publish_locks.setdefault(e.id, asyncio.Lock())
            await stack.enter_async_context(lock)
        elections = [e for e in elections if not unless(e)]
        await store.delete(*elections)
    for e in elections:
        _close_locks.pop(e.id, None)
        _option_approval_locks.pop(e.id, None)
        _publish_retry_at.pop(e.id, None)
        _outdated_messages.pop(e.id, None)


@election.command(
    name="results",
    description="Show the result of a closed poll / Afficher le résultat du sondage clos",
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    compare="Compare other methods, for ranked ballots / Comparer d'autres méthodes",
    recompute="Count again with the current rules / Recompter avec les règles actuelles",
)
@app_commands.autocomplete(election_id=_polls("closed"))
async def results(
    interaction: discord.Interaction,
    election_id: int,
    compare: bool = False,
    recompute: bool = False,
):
    e = await _get(interaction, election_id)
    if not e:
        return
    if e.status == "cancelled":
        return await interaction.response.send_message(
            _t(e.guild_id, "This poll was cancelled."), ephemeral=True
        )
    if e.status in ("submitting", "nominating"):
        return await interaction.response.send_message(
            _t(e.guild_id, "This poll is still collecting options, so there are no results."),
            ephemeral=True,
        )
    if e.status in ("draft", "scheduled"):
        return await interaction.response.send_message(
            _t(e.guild_id, "Voting isn't open yet, so there are no results."),
            ephemeral=True,
        )
    if e.is_open:
        return await interaction.response.send_message(
            _t(e.guild_id, "Results appear when the poll closes."),
            ephemeral=True,
        )
    # The people who run the poll can publish its results anywhere.
    private = _is_elsewhere(interaction, e) and not can_manage(interaction, e)
    await interaction.response.defer(ephemeral=private)
    with _server_language(not private):
        try:
            await _send_results(interaction, e, private, compare=compare, recompute=recompute)
        except Exception as error:  # here, as everyone sees the answer if the results are public
            await _report_failure(interaction, error, "results")


async def _send_results(
    interaction: discord.Interaction, e: Election, private: bool, *, compare: bool, recompute: bool
):
    outcome = await count_closed(e, recompute=recompute)
    pages = _result_pages(results_embed(e, outcome, recompute=recompute), e.guild_id)
    for number, result_page in enumerate(pages, 1):
        # The buttons are about the official result, so a recount gets none.
        buttons = (
            _results_view(e, outcome, requested=True)
            if number == len(pages) and not recompute else {}
        )
        await interaction.followup.send(embed=result_page, ephemeral=private, **buttons)
    if compare:
        ballots, rules_version = _ballots_to_count(e, recompute)
        if not ballots:
            comparison = discord.Embed(
                description=_t(e.guild_id, "There are no ballots to compare."), color=GREY
            )
        elif e.ballot_kind != "ranking":
            comparison = discord.Embed(
                description=_t(
                    e.guild_id,
                    "Only polls with ranked ballots can be compared. Other ballots don't hold "
                    "enough information.",
                ),
                color=GREY,
            )
        else:
            res = await _count_once(
                e,
                f"compare:{recompute}",
                lambda: functools.partial(
                    v.compare_rankings,
                    ballots,
                    e.candidates,
                    seed=e.tie_break_seed,
                    rules_version=rules_version,
                    rule_key=e.rule_key,
                    options=dict(e.options),
                ),
            )
            comparison = compare_embed(e, res, recompute=recompute)
        for comparison_page in _result_pages(comparison, e.guild_id):
            await interaction.followup.send(embed=comparison_page, ephemeral=private)


@election.command(
    name="proxy",
    description="Let someone else vote for you / Donner procuration à quelqu'un",
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    target="Who votes for you / La personne qui votera à votre place",
)
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", "draft", "scheduled", "open"),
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
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", "draft", "scheduled", "open"),
)
async def revoke_proxy(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    await _change_proxy(interaction, e, None)


@election.command(
    name="decline_proxy",
    description="Refuse someone's proxy / Refuser la procuration de quelqu'un",
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    member="Who gave you their proxy / La personne qui vous a donné procuration",
    undo="Let them give it to you again / Permettre une nouvelle procuration",
)
@app_commands.autocomplete(
    election_id=_polls("submitting", "nominating", "draft", "scheduled", "open"),
)
async def decline_proxy(
    interaction: discord.Interaction, election_id: int, member: discord.User, undo: bool = False
):
    e = await _get(interaction, election_id)
    if not e:
        return
    await interaction.response.defer(ephemeral=True)
    try:
        if undo:
            services.accept_proxy_again(e, str(interaction.user.id), str(member.id))
            await store.save(e)
            text = _t(
                e.guild_id,
                "{giver} can give you their proxy again in this poll.",
                giver=f"<@{member.id}>",
            )
        else:
            text = await _decline_proxy(interaction, e, str(member.id))
    except v.BallotError as err:
        text = i18n.ballot_error(err, _language(e.guild_id))
    await interaction.followup.send(
        text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
    )


@election.command(
    name="proxies",
    description="List a poll's proxies / Lister les procurations d'un sondage",
)
@app_commands.describe(election_id="The poll number / Numéro du sondage")
@app_commands.autocomplete(election_id=_polls(managed=True))
async def proxies(interaction: discord.Interaction, election_id: int):
    e = await _get(interaction, election_id)
    if not e:
        return
    if not can_manage(interaction, e):
        return await interaction.response.send_message(
            _t(
                e.guild_id,
                "Only the poll creator or someone with **Manage Server** can see who gave a "
                "proxy.",
            ),
            ephemeral=True,
        )
    if not e.procurations:
        await interaction.response.send_message(
            _t(e.guild_id, "Nobody gave a proxy in this poll."), ephemeral=True
        )
        return
    lines = []
    for giver_id, target_id in e.procurations.items():
        giver_label = _mention(e, giver_id)
        target_label = _mention(e, target_id)
        lines.append(f"{giver_label} → {target_label}")
    header = _t(e.guild_id, "Proxies in poll #{id}:", id=e.id)
    await _send_lines(interaction, [header, *lines])


@election.command(
    name="list", description="List this server's recent polls / Lister les sondages récents"
)
async def list_(interaction: discord.Interaction):
    items = [e for e in store.in_guild(interaction.guild_id) if _known_to_see(interaction, e)][:15]
    if not items:
        return await interaction.response.send_message(
            _t(interaction.guild_id, "No polls yet. Create one with `/election create`."), ephemeral=True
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
    def ballot_count(e: Election) -> str:
        count = count_effective_ballots(e)
        return _tn(e.guild_id, count, "{count} ballot", "{count} ballots", count=count)

    lines = [
        f"{icon[e.status]} **#{e.id}** {_md(e.title[:60])} · {_state_label(e)} · {_rule_label(v.RULES[e.rule_key], e.guild_id)} · "
        f"{ballot_count(e)}"
        for e in items
    ]
    await _send_lines(interaction, lines)


@election.command(
    name="rules", description="List available voting methods / Lister les méthodes de vote"
)
async def rules(interaction: discord.Interaction):
    em = discord.Embed(
        title=_t(interaction.guild_id, "Voting methods"),
        color=COLOR,
        description=_t(
            interaction.guild_id,
            "The kind of ballot is in brackets. Votes are counted by the *whalrus* library.",
        ),
    )
    names = {
        "single": "pick one",
        "veto": "one vote against",
        "ranking": "ranking",
        "approval": "any number of approvals",
        "grades": "grades",
    }
    groups_fr = {
        "Simple": "Simples",
        "Graded": "Par notes",
        "Positional": "Positionnelles",
        "Elimination": "Élimination",
        "Condorcet": "Condorcet",
        "Several winners": "Plusieurs élus",
    }
    is_fr = _language(interaction.guild_id) == "fr"
    for spec in v.RULES.values():
        group_name = groups_fr[spec.group] if is_fr else spec.group
        em.add_field(
            name=f"{group_name} · {_rule_label(spec, interaction.guild_id)}",
            value=f"[{_t(interaction.guild_id, names[spec.ballot])}] "
            f"{_rule_blurb(spec, interaction.guild_id)} · "
            f"[{_t(interaction.guild_id, 'Wikipedia')}]({spec.wikipedia_url})",
            inline=False,
        )
    await interaction.response.send_message(embed=em, ephemeral=True)


@election.command(
    name="learn", description="Learn how a voting method works / Comprendre une méthode de vote"
)
@app_commands.describe(rule="The method to explain / Méthode à expliquer")
@app_commands.choices(rule=RULE_CHOICES)
async def learn(interaction: discord.Interaction, rule: app_commands.Choice[str]):
    spec = v.RULES[rule.value]
    guild_id = interaction.guild_id
    if spec.ballot == "single":
        example = _t(guild_id, "Pick one option.")
    elif spec.ballot == "veto":
        example = _t(guild_id, "Vote against one option.")
    elif spec.ballot == "approval":
        example = _t(guild_id, "Approve as many options as you like.")
    elif spec.key == "majority_judgment":
        example = _t(
            guild_id,
            "Choose a word for every option, such as “Good”. Some polls use numbers instead.",
        )
    elif spec.ballot == "grades":
        example = _t(guild_id, "Grade every option, from 0 to the poll's maximum.")
    else:
        example = _t(guild_id, "Rank the options from best to worst with `>`. Use `=` for ties.")
        if spec.key == "bucklin_rounds":
            example += " " + _t(guild_id, "Options you leave out get no support from you.")

    em = discord.Embed(
        title=_rule_label(spec, guild_id),
        color=COLOR,
        description=_rule_blurb(spec, guild_id),
    )
    em.add_field(
        name=_t(guild_id, "Ballot"),
        value=_t(
            guild_id,
            {
                "single": "pick one",
                "veto": "one vote against",
                "approval": "any number of approvals",
                "grades": "grades",
                "ranking": "ranking",
            }[spec.ballot],
        ),
        inline=True,
    )
    em.add_field(name=_t(guild_id, "How to vote"), value=example, inline=False)
    colon = _t(guild_id, ": ")
    sample = {
        "single": "`1`",
        "veto": "`2`",
        "approval": "`1, 3`",
        "grades": f"`Option A{colon}8\nOption B{colon}5`",
        "ranking": "`1 > 2 = 3`" if not spec.strict_only else "`1 > 2 > 3`",
    }[spec.ballot]
    if spec.key == "majority_judgment":
        words = v.GRADE_WORDS[_language(guild_id)]
        sample = f"`Option A{colon}{words[4]}\nOption B{colon}{words[2]}`"
    em.add_field(name=_t(guild_id, "Example"), value=sample, inline=False)
    if spec.needs:
        option_text = {
            "k": "Set `k`, the number of winners, when you create the poll."
            if spec.key == "phragmen"
            else "Set `k` when you create the poll.",
            "points": "Set `points` when you create the poll, for example `5,3,1`.",
            "max_grade": "Set `max_grade` when you create the poll to grade with numbers instead "
            "of words."
            if spec.key == "majority_judgment"
            else "Set `max_grade` when you create the poll.",
        }
        em.add_field(
            name=_t(guild_id, "Settings"),
            value="\n".join(_t(guild_id, option_text[option]) for option in spec.needs),
            inline=False,
        )
    ties = []
    if v.breaks_ties_while_counting(spec.key):
        ties.append("Ties during the count are settled by a random draw made when voting opens.")
    if spec.key == "phragmen":
        ties.append("If a tie changes who is elected, the options are announced as tied, with what "
                    "a random draw made when voting opens gives.")
    if spec.key in ("irv", "two_round"):
        ties.append(
            "A ballot with several options tied first splits its vote equally between them."
        )
    if spec.key == "bucklin_rounds":
        ties.append("An option left out of a ballot gets no support from it, in any round.")
    if spec.key in ("coombs", "kim_roush"):
        ties.append(
            "A ballot with several options tied for last, including those left out, splits its "
            "vote against between them."
        )
    if spec.key in ("bucklin_instant", "bucklin_rounds"):
        ties.append(
            "The two versions of Bucklin can give different winners when ballots contain ties or "
            "leave options out."
        )
    if ties:
        em.add_field(
            name=_t(guild_id, "Ties"),
            value="\n".join(_t(guild_id, text) for text in ties),
            inline=False,
        )
    em.add_field(
        name=_t(guild_id, "Wikipedia article"),
        value=f"[{_rule_label(spec, guild_id)}]({spec.wikipedia_url})",
        inline=False,
    )
    await interaction.response.send_message(embed=em, ephemeral=True)


def _publication_refusal(
    interaction: discord.Interaction, e: Election, identified: bool
) -> str | None:
    """Explain why the caller can't get this poll's ballots, if they can't."""
    if not can_manage(interaction, e):
        return _t(
            e.guild_id,
            "Only the poll creator or someone with **Manage Server** can publish ballots.",
        )
    if identified and not e.public_ballots:
        return _t(e.guild_id, "This poll doesn't allow publishing names.")
    if e.status == "cancelled":
        return _not_open_text(e)
    if e.status != "closed":
        return _t(e.guild_id, "Ballots can only be published once the poll is closed.")
    return None


def _ballot_list(
    e: Election, ballots: list[tuple[str, object]], order: list[str], identified: bool
) -> list[str]:
    """Write the ballots of a closed poll, in messages of 2,000 characters at most."""
    header = _t(e.guild_id, "Ballots of poll #{id}", id=e.id)
    colon = _t(e.guild_id, ": ")
    lines = []
    by_key = dict(zip(_effective_ballot_order_keys(ballots), ballots))
    for i, key in enumerate(order, 1):
        user_id, data = by_key[key]
        identity = ""
        if identified:  # without names, a proxy would help to guess whose ballot it is
            by_proxy = services.proxy_ballot_is_cast(e, user_id)
            identity = _mention(e, user_id) + (_t(e.guild_id, " (by proxy)") if by_proxy else "")
            identity += colon
        lines.append(
            f"**{_t(e.guild_id, 'Ballot {number}', number=i)}**{colon}"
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
    return chunks


@election.command(name="ballots", description="Publish the ballots of a closed poll / Publier les bulletins d'un sondage clos")
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    identified="Show names, if the poll allows it / Afficher les noms, si le sondage l'autorise",
)
@app_commands.autocomplete(election_id=_polls("closed", managed=True))
async def ballots(interaction: discord.Interaction, election_id: int, identified: bool = False):
    e = await _get(interaction, election_id)
    if not e:
        return
    refusal = _publication_refusal(interaction, e, identified)
    if refusal:
        return await interaction.response.send_message(refusal, ephemeral=True)
    ballots = effective_ballots(e)
    if not ballots:
        return await interaction.response.send_message(
            _t(e.guild_id, "Nobody voted."), ephemeral=True
        )

    order = _ensure_ballot_order(e)
    await store.save(e)
    private = _is_elsewhere(interaction, e)
    with _server_language(not private):
        chunks = _ballot_list(e, ballots, order, identified)
    await interaction.response.send_message(
        chunks[0], ephemeral=private, allowed_mentions=discord.AllowedMentions.none()
    )
    for chunk in chunks[1:]:
        await interaction.followup.send(
            chunk, ephemeral=private, allowed_mentions=discord.AllowedMentions.none()
        )


def export_data(e: Election, outcome: v.Outcome, *, identified: bool) -> dict:
    """Return everything needed to count a closed poll again, in the published ballot order."""
    ballots = effective_ballots(e)
    by_key = {
        # Older ballots kept the order in which their options were typed.
        key: (voter, v.in_poll_order(e.ballot_kind, ballot, e.candidates))
        for key, (voter, ballot) in zip(_effective_ballot_order_keys(ballots), ballots)
    }
    return {
        "poll": {
            "id": e.id,
            "title": e.title,
            "method": e.rule_key,
            "ballot": e.ballot_kind,
            "options": e.candidates,
            "settings": e.options,
            # The words behind the grades 0, 1, 2…
            **({"grade_words": v.GRADE_WORDS[_language(e.guild_id)]}
               if e.options.get("grade_words") else {}),
            "test_poll": e.dummy,
            "blank_ballots": e.blank_ballots,
            "quorum": e.quorum,
            "role_members_at_closing": e.role_members,
            "created_at": e.created_at,
            "closed_at": e.closed_at,
            "tie_break_seed": e.tie_break_seed,
            "rules_version": e.rules_version,
        },
        "results": {
            "winners": outcome.winners,
            "ranking": outcome.order,
            "scores": outcome.scores,
            "rounds": [dataclasses.asdict(round_result) for round_result in outcome.rounds],
            "decided_by_tie_break": outcome.tie_break_decided,
            **({"seats": dataclasses.asdict(outcome.seats)} if outcome.seats else {}),
            "error": outcome.error,
        },
        "ballots": [
            {
                "voter_id": by_key[key][0],
                "by_proxy": services.proxy_ballot_is_cast(e, by_key[key][0]),
                "ballot": by_key[key][1],
            }
            if identified
            else {"ballot": by_key[key][1]}
            for key in _ensure_ballot_order(e)
        ],
    }


@election.command(
    name="export", description="Get a closed poll as a file / Exporter un sondage clos"
)
@app_commands.describe(
    election_id="The poll number / Numéro du sondage",
    identified="Show names, if the poll allows it / Afficher les noms, si le sondage l'autorise",
)
@app_commands.autocomplete(election_id=_polls("closed", managed=True))
async def export(interaction: discord.Interaction, election_id: int, identified: bool = False):
    e = await _get(interaction, election_id)
    if not e:
        return
    refusal = _publication_refusal(interaction, e, identified)
    if refusal:
        return await interaction.response.send_message(refusal, ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    data = export_data(e, await count_closed(e), identified=identified)
    await store.save(e)  # exporting may have drawn the ballot order
    content = json.dumps(data, ensure_ascii=False, indent=2).encode()
    table = services.ballots_csv(
        data,
        labels=tuple(_t(e.guild_id, label) for label in ("Ballot", "Voter", "By proxy")),
        # What a spreadsheet expects where decimals are written with a comma
        delimiter=";" if _language(e.guild_id) == "fr" else ",",
    )
    await interaction.followup.send(
        files=[
            discord.File(io.BytesIO(content), f"dove-poll-{e.id}.json"),
            discord.File(io.BytesIO(table), f"dove-poll-{e.id}.csv"),
        ],
        ephemeral=True,
    )


settings = app_commands.Group(
    name="settings",
    description="Configure DOVE for this server / Configurer DOVE",
    guild_only=True,
    default_permissions=discord.Permissions(manage_guild=True),
)


@settings.command(
    name="language", description="Set the server language / Définir la langue du serveur"
)
@app_commands.describe(language="Language of the polls and other public messages / Langue des messages publics")
@app_commands.choices(
    language=[
        app_commands.Choice(name="English", value="en"),
        app_commands.Choice(name="Français", value="fr"),
    ]
)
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
        schedule_refresh(interaction.client, active_election)
    language_name = _t(interaction.guild_id, "French" if language.value == "fr" else "English")
    await interaction.response.send_message(
        _t(
            interaction.guild_id,
            "Polls and other public messages are now in **{language}**. Private answers are in "
            "each member's Discord language if it is English or French, and in this one otherwise.",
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


@settings.command(
    name="retention", description="Delete finished polls after a time / Supprimer les sondages terminés"
)
@app_commands.describe(
    days="Days to keep a poll once it ends; 0 to keep it / Jours de conservation ; 0 pour garder",
)
async def set_retention(
    interaction: discord.Interaction, days: app_commands.Range[int, 0, 3650]
):
    guild_id = interaction.guild_id
    if not interaction.permissions.manage_guild:
        return await interaction.response.send_message(
            _t(guild_id, "Only someone with **Manage Server** can change this setting."),
            ephemeral=True,
        )

    async def action(click: discord.Interaction) -> str:
        if not click.permissions.manage_guild:
            return _t(guild_id, "Only someone with **Manage Server** can change this setting.")
        await services.set_retention(store, guild_id, days)
        return _tn(
            guild_id, days, "Polls are now deleted {days} day after they end.",
            "Polls are now deleted {days} days after they end.", days=days,
        )

    if not days:
        await services.set_retention(store, guild_id, 0)
        return await interaction.response.send_message(
            _t(guild_id, "Finished polls are now kept."), ephemeral=True
        )
    await interaction.response.send_message(
        _tn(
            guild_id,
            days,
            "Delete polls and their ballots {days} day after they end? Older polls are deleted "
            "right away: {count}. This can't be undone.",
            "Delete polls and their ballots {days} days after they end? Older polls are deleted "
            "right away: {count}. This can't be undone.",
            days=days,
            count=len(services.expired_elections(store, time.time(), {guild_id: days})),
        ),
        view=ConfirmView(guild_id, _t(guild_id, "Delete old polls"), action).sent_by(interaction),
        ephemeral=True,
    )


privacy = app_commands.Group(
    name="privacy", description="See or erase what DOVE knows about you / Vos données dans DOVE"
)


@privacy.command(name="export", description="Get your data as a file / Exporter vos données")
async def privacy_export(interaction: discord.Interaction):
    data = services.member_data(store, str(interaction.user.id))
    content = json.dumps(data, ensure_ascii=False, indent=2).encode()
    await interaction.response.send_message(
        file=discord.File(io.BytesIO(content), "dove-my-data.json"), ephemeral=True
    )


@privacy.command(name="erase", description="Erase your data from finished polls / Effacer vos données")
async def privacy_erase(interaction: discord.Interaction):
    guild_id = interaction.guild_id

    async def action(click: discord.Interaction) -> str:
        text = await erase(click)
        if services.closing_polls_of(store, str(click.user.id)):
            text += "\n" + _t(
                guild_id,
                "Some polls are closing right now and still contain your data. Use "
                "`/privacy erase` again in a minute.",
            )
        return text

    async def erase(click: discord.Interaction) -> str:
        bot.website.forget(click.user.id)
        await _saves_settled()
        changed = services.erase_member(store, str(click.user.id))
        try:
            if changed:
                await store.save(*changed)
            else:
                await store.save_unsaved()  # maybe an earlier erasure
        except Exception:
            log.exception("Couldn't save an erasure")
            return _t(
                guild_id,
                "Your data was erased, but this isn't saved yet. DOVE will keep trying. Use "
                "`/privacy erase` again in a few minutes to check.",
            )
        if not changed:
            return _t(guild_id, "Finished polls no longer contain any of your data.")
        return _tn(
            guild_id, len(changed), "Your data was erased from {count} finished poll.",
            "Your data was erased from {count} finished polls.", count=len(changed),
        )

    async def withdraw(click: discord.Interaction) -> str:
        # First, so that a poll that closes meanwhile is then erased with the finished ones.
        withdrawn = await _withdraw_from_unfinished(click, guild_id)
        return "\n".join([await action(click), *withdrawn])

    text = _t(
        guild_id,
        "Erase your identity from every finished poll, on all servers? Your ballots stay "
        "without your name, so results don't change, and you lose control of the polls you "
        "created. Polls that aren't finished and messages already posted are not affected. "
        "This can't be undone.",
    )
    label = _t(guild_id, "Erase my data")
    unfinished = services.unfinished_polls_of(store, str(interaction.user.id))
    if not unfinished:
        view = ConfirmView(guild_id, label, action)
    else:
        text += "\n\n" + _t(
            guild_id,
            "Polls taking votes or not started yet where you have a ballot, a proxy or a waiting "
            "suggestion: {count}. **Erase and withdraw** also takes you out of them: it removes "
            "your ballots, your proxies given and received and your waiting suggestions, which "
            "changes those polls and their results. A proxy you gave counts as revoked. To keep "
            "the limits, your revocations and refusals of proxies stay there, as do the polls you "
            "created and your approved or rejected suggestions: use this command again once those "
            "polls are finished.",
            count=len(unfinished),
        )
        view = EraseView(
            guild_id, label, action, _t(guild_id, "Erase and withdraw"), withdraw
        )
    await interaction.response.send_message(text, view=view.sent_by(interaction), ephemeral=True)


async def _withdraw_from_unfinished(
    interaction: discord.Interaction, guild_id: int | None
) -> list[str]:
    """Take someone out of the polls that aren't finished. Return what to tell them."""
    user_id = str(interaction.user.id)
    numbers = sorted(e.id for e in services.unfinished_polls_of(store, user_id))
    async with contextlib.AsyncExitStack() as stack:
        # Nothing else changes these polls for them until this is saved or undone.
        for number in numbers:
            for lock in (
                _close_locks.setdefault(number, asyncio.Lock()),
                _option_approval_locks.setdefault(number, asyncio.Lock()),
                _ballot_locks.setdefault((number, interaction.user.id), asyncio.Lock()),
            ):
                await stack.enter_async_context(lock)
        await _saves_settled()
        polls = [
            e for e in services.unfinished_polls_of(store, user_id) if e.id in numbers
        ]
        if not polls:
            return []
        try:
            with _undoable_save():
                withdrawals = [services.withdraw_member(e, user_id) for e in polls]
                try:
                    await store.save(*polls)
                except Exception:
                    for withdrawal in withdrawals:
                        withdrawal.undo()
                    raise
        except Exception:
            log.exception("Couldn't save a withdrawal from unfinished polls")
            for e in polls:
                schedule_refresh(interaction.client, e)
            return [
                _t(
                    guild_id,
                    "You couldn't be withdrawn from the polls that aren't finished, so nothing "
                    "changed there. Please try again.",
                )
            ]
    untold = []
    for withdrawal in withdrawals:
        e = withdrawal.election
        schedule_refresh(interaction.client, e)
        for proposal in withdrawal.suggestions:
            await _update_submission_message(interaction.client, e, proposal)
        untold += await _tell_of_withdrawal(interaction, withdrawal)
    lines = [
        _tn(
            guild_id,
            len(polls),
            "You were withdrawn from {count} poll that isn't finished.",
            "You were withdrawn from {count} polls that aren't finished.",
            count=len(polls),
        )
    ]
    if untold:
        listed = list(dict.fromkeys(untold))
        mentions = ", ".join(f"<@{other}>" for other in listed[:20])
        if len(listed) > 20:
            mentions += f" (+{len(listed) - 20})"
        lines.append(
            _t(
                guild_id,
                "{holder} could not be told by direct message. Please tell them yourself.",
                holder=mentions,
            )
        )
    return lines


@_for_everyone
async def _tell_of_withdrawal(
    interaction: discord.Interaction, withdrawal: services.Withdrawal
) -> list[str]:
    """Tell the other side of the proxies removed. Return those who couldn't be told."""
    e = withdrawal.election
    names = {"title": _md(e.title)}
    guild = interaction.client.get_guild(e.guild_id)
    user = interaction.user
    # Their name on the poll's server: a nickname from another one may be private.
    name = await _display_name(guild, str(user.id), timeout=MEMBER_TIMEOUT)
    if name == str(user.id):
        name = user.global_name or user.name
    name = _md(name)
    messages = []
    if withdrawal.holder is not None:
        messages.append(
            (
                withdrawal.holder,
                _t(
                    e.guild_id,
                    "{giver} took back their proxy for the poll **{title}**. You no longer vote "
                    "for them.",
                    giver=name,
                    **names,
                ),
            )
        )
    for giver in withdrawal.givers:
        messages.append(
            (
                giver,
                _t(
                    e.guild_id,
                    "{holder} declined your proxy for the poll **{title}**. Vote yourself, or give "
                    "your proxy to someone else.",
                    holder=name,
                    **names,
                ),
            )
        )
    untold = []
    for other, text in messages:
        if not await _member_can_see(guild, e, other) or not await _send_dm(
            interaction.client, e, other, text
        ):
            untold.append(other)
    return untold


method = app_commands.Group(
    name="method",
    description="Choose a voting method / Choisir une méthode de vote",
    guild_only=True,
)


class ChooseMethodForm(_Form):
    """The three questions of `voting.QUESTIONS`. Nothing about the answers is kept."""

    def __init__(self, guild_id: int | None):
        language = _language(guild_id)
        super().__init__(title=_t(guild_id, "Choose a voting method"))
        self.guild_id = guild_id
        self.answers = {}
        for key, question, question_fr, answers in v.QUESTIONS:
            group = discord.ui.RadioGroup(options=[
                discord.RadioGroupOption(label=fr if language == "fr" else en, value=value)
                for value, en, fr in answers
            ])
            self.answers[key] = group
            self.add_item(discord.ui.Label(
                text=question_fr if language == "fr" else question, component=group
            ))

    async def on_submit(self, interaction: discord.Interaction):
        suggestions = v.suggest_methods(**{key: group.value for key, group in self.answers.items()})
        await interaction.response.send_message(
            embed=_suggestion_embed(self.guild_id, suggestions), ephemeral=True
        )


def _suggestion_embed(guild_id: int | None, suggestions) -> discord.Embed:
    language = _language(guild_id)
    french = language == "fr"
    em = discord.Embed(
        title=_t(guild_id, "Voting methods to consider"),
        color=COLOR,
        description=_t(
            guild_id,
            "Every method has drawbacks. Copy a command, then replace the title and the options.",
        ),
    )
    for heading, advice in zip(("Suggestion: {method}", "Alternative: {method}"), suggestions):
        label = _rule_label(v.RULES[advice.rule_key], guild_id)
        em.add_field(
            name=_t(guild_id, heading, method=label),
            value=_t(
                guild_id,
                "**Why:** {reason}\n**Drawback:** {drawback}\n```\n{command}\n```",
                reason=advice.reason_fr if french else advice.reason,
                drawback=advice.drawback_fr if french else advice.drawback,
                command=v.create_command(advice, language),
            ),
            inline=False,
        )
    return em


@method.command(
    name="choose",
    description="Three questions to find a voting method / Trois questions pour choisir",
)
async def choose_method(interaction: discord.Interaction):
    await interaction.response.send_modal(ChooseMethodForm(interaction.guild_id))


bot.tree.add_command(method)
bot.tree.add_command(privacy)
bot.tree.add_command(settings)
bot.tree.add_command(election)


@bot.tree.error
async def on_tree_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    cause = error.__cause__ if isinstance(error, app_commands.CommandInvokeError) else error
    if isinstance(error, app_commands.CommandNotFound):  # its name was removed or changed
        command = " ".join([*error.parents, error.name])
    else:
        command = interaction.command.qualified_name if interaction.command else "unknown"
    await _report_failure(interaction, cause or error, f"/{command}")


def main():
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set DISCORD_TOKEN (environment variable or .env file).")
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
