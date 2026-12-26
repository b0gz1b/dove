"""Creating a poll on the website (#231): what someone answered on each page, and what is wrong
with it. Answers stay in memory with the person's session until the poll is posted.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import discord

import access
import dates
import services
import voting as v

if TYPE_CHECKING:
    from sign_in import Session
    from store import Election

log = logging.getLogger("ballotbot")

STEPS = ("about", "voting", "method", "numbers", "place")
MAX_DRAFTS = 5  # for each session: the oldest is dropped
MAX_TYPED = 4000  # characters kept from a field, as in Discord's form
POST_TIMEOUT = 15  # seconds to wait for Discord before showing a page that says so
REMINDERS = (60, 180, 1440, 2880, 10080)  # minutes before the closing time
MAX_SUGGESTIONS = 5  # as the command does; only used by polls that collect options
_REGIONS = ("Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe",
            "Indian", "Pacific")

# The first two questions of `/method choose`. The third is left out, to keep the page short.
QUESTIONS = v.QUESTIONS[:2]

Errors = dict[str, v.BallotError]  # what is wrong, by field


class MaybePosted(Exception):
    """Discord didn't say whether it posted a poll. The poll is kept: people may be voting."""

    def __init__(self, e: Election):
        super().__init__(f"Discord didn't confirm the message of election {e.id}")
        self.election = e


@dataclass
class Draft:
    guild_id: int
    key: str = field(default_factory=lambda: secrets.token_urlsafe(9))
    # What was typed on each page. A page that isn't there wasn't answered yet.
    answers: dict[str, dict[str, str]] = field(default_factory=dict)
    revision: int = 0  # so that nobody posts something else than what they checked
    posting: asyncio.Task | None = None
    failure: Exception | None = None  # why the last attempt to post it failed


@dataclass(frozen=True)
class Place:
    """Where someone creates a poll: the server, and the channels they can choose."""

    guild: discord.Guild
    member: discord.Member
    channels: list


def keep(session: Session, draft: Draft) -> None:
    """Keep a new draft until the person signs out."""
    session.drafts[draft.key] = draft
    while len(session.drafts) > MAX_DRAFTS:
        del session.drafts[next(iter(session.drafts))]


# ---- what each page asks ----------------------------------------------------
OTHER_SETTINGS = ("reminder", "role", "mention", "quorum", "blank", "names")
FIELDS = {
    "about": ("title", "options"),
    "voting": ("ballot", "priority"),
    "method": ("use", "rule"),
    "numbers": ("k", "points"),
    "place": ("channel", "date", "time", "zone", *OTHER_SETTINGS),
}


def read(step: str, form: Mapping) -> dict[str, str]:
    """Read the fields of a page. Anything else in the form is ignored."""
    typed = {name: form.get(name, "") for name in FIELDS[step]}
    return {name: text[:MAX_TYPED] if isinstance(text, str) else "" for name, text in typed.items()}


def suggestions(draft: Draft) -> tuple[v.Advice, v.Advice]:
    voting = draft.answers["voting"]
    # "no": the count doesn't have to be simple enough to redo by hand
    return v.suggest_methods(voting["ballot"], voting["priority"], "no")


def method_of(draft: Draft) -> tuple[v.RuleSpec, int | None]:
    """Return the chosen method, and its highest grade if it isn't the usual one."""
    chosen = draft.answers["method"]
    if chosen["use"] in ("first", "second"):
        advice = suggestions(draft)[chosen["use"] == "second"]
        return v.RULES[advice.rule_key], advice.max_grade
    return v.RULES[chosen["rule"]], None


def option_names(draft: Draft) -> list[str]:
    return v.parse_option_lines(draft.answers["about"]["options"])


def needs_numbers(draft: Draft) -> bool:
    return bool({"k", "points"} & set(method_of(draft)[0].needs))


def _numbers(draft: Draft) -> tuple[int | None, str | None]:
    """Return the settings `k` and `points` that the method needs."""
    needs, typed = method_of(draft)[0].needs, draft.answers.get("numbers", {})
    k = points = None
    if "k" in needs:
        k = _number(typed["k"].strip())
        if not k:
            raise v.BallotError("Write a whole number, 1 or more.")
        if k >= len(option_names(draft)):
            raise v.BallotError("This number must be smaller than the number of options.")
    if "points" in needs:
        points = typed["points"]
        v.parse_points(points, len(option_names(draft)))
    return k, points


def zones() -> dict[str, list[str]]:
    """Return the time zones to choose from, by region."""
    regions = {region: [] for region in _REGIONS}
    for name in dates.zones().values():
        region, _, city = name.partition("/")
        if city and region in regions:
            regions[region].append(name)
    return regions


def closing_time(place: Mapping[str, str]) -> float | None:
    day, hour = place["date"].strip(), place["time"].strip()
    if not day and not hour:
        return None
    if not (day and hour):
        raise v.BallotError("Give both a date and a time, or leave both empty.")
    return dates.parse_date(f"{day} {hour}", dates.find_zone(place["zone"]), "en")[1]


def usual_zone(session: Session, language: str) -> str:
    """Guess someone's time zone: that of their last poll, or else that of most French speakers."""
    for draft in reversed(session.drafts.values()):
        if draft.answers.get("place", {}).get("zone"):
            return draft.answers["place"]["zone"]
    return "Europe/Paris" if language == "fr" else ""


def _number(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdecimal() and len(text) <= 20 else None


def channel_of(place: Mapping[str, str], where: Place):
    number = _number(place["channel"])
    return next((channel for channel in where.channels if channel.id == number), None)


def roles(guild: discord.Guild) -> list[discord.Role]:
    """Return the roles that a poll can require, in Discord's order. Not the bots' own ones."""
    return [role for role in reversed(guild.roles)
            if not role.is_default() and not role.is_bot_managed()]


def role_of(place: Mapping[str, str], where: Place) -> discord.Role | None:
    number = _number(place["role"])
    return next((role for role in roles(where.guild) if role.id == number), None)


def _check(errors: Errors, name: str, check: Callable, *args, **settings):
    """Run a check, and note what it refuses. Only the first problem of a field counts."""
    try:
        return check(*args, **settings)
    except v.BallotError as error:
        errors.setdefault(name, error)
        return None


def _place_errors(place: Mapping[str, str], where: Place) -> Errors:
    errors: Errors = {}
    channel = channel_of(place, where)
    if channel is None:
        errors["channel"] = v.BallotError("Choose a channel from the list.")
    if not place["zone"]:
        if place["date"] or place["time"]:
            errors["zone"] = v.BallotError("Choose the time zone of the closing time.")
        closes_at = None
    else:
        _check(errors, "zone", dates.find_zone, place["zone"])
        closes_at = None if errors.get("zone") else _check(errors, "date", closing_time, place)
    minutes = (closes_at - time.time()) / 60 if closes_at else None
    if minutes is not None:
        _check(errors, "date", services.check_settings, rule_key="approval", duration_minutes=minutes)
    if place["reminder"]:
        reminder = _number(place["reminder"])
        if reminder not in REMINDERS:
            errors["reminder"] = v.BallotError("Choose a reminder from the list.")
        elif minutes is None and not ({"date", "zone"} & errors.keys()):
            errors["reminder"] = v.BallotError("A reminder needs a closing time.")
        elif minutes is not None and "date" not in errors:
            _check(errors, "reminder", services.check_settings, rule_key="approval",
                   duration_minutes=minutes, reminder_minutes=reminder)
    role = role_of(place, where)
    if place["role"] and role is None:
        errors["role"] = v.BallotError(
            "The role chosen for this poll no longer exists. Choose another one."
        )
    if place["mention"]:
        if not place["role"]:
            errors["mention"] = v.BallotError("Choose the role to mention.")
        elif role and channel:
            if not access.can_mention(role, channel.permissions_for(where.member)):
                errors["mention"] = v.BallotError("You can't mention this role in this channel.")
            elif not access.can_mention(role, channel.permissions_for(where.guild.me)):
                errors["mention"] = v.BallotError("DOVE can't mention this role in this channel.")
    _check(errors, "quorum", services.parse_quorum, place["quorum"])
    return errors


def problems(draft: Draft, step: str, where: Place) -> Errors:
    """Say what is wrong with the answers of a page. The pages before it must be right."""
    errors: Errors = {}
    typed = draft.answers[step]
    if step == "about":
        _check(errors, "title", services.parse_title, typed["title"])
        _check(errors, "options", v.parse_option_lines, typed["options"])
    elif step == "voting":
        for name, _, _, choices in QUESTIONS:
            if typed[name] not in [value for value, _, _ in choices]:
                errors[name] = v.BallotError("Choose one of the answers.")
    elif step == "method":
        if typed["use"] not in ("first", "second") and typed["rule"] not in v.RULES:
            errors["rule"] = v.BallotError("Choose a voting method from the list.")
    elif step == "numbers":
        _check(errors, "points" if "points" in method_of(draft)[0].needs else "k", _numbers, draft)
    else:
        errors = _place_errors(typed, where)
    return errors


def next_step(draft: Draft, where: Place) -> str:
    """Return the first page that isn't answered properly, or "check"."""
    for step in STEPS:
        if step == "numbers" and not needs_numbers(draft):
            continue
        if step not in draft.answers or problems(draft, step, where):
            return step
    return "check"


def save(draft: Draft, step: str, typed: dict[str, str], where: Place) -> Errors:
    """Keep the answers of a page, unless something is wrong with them."""
    before = draft.answers.copy()
    draft.answers[step] = typed
    errors = problems(draft, step, where)
    if errors:
        draft.answers = before
        return errors
    if step == "voting" and before.get(step) != typed:
        draft.answers.pop("method", None)  # it was suggested for other answers
    if step == "method" and before.get(step) != typed:
        draft.answers.pop("numbers", None)
    draft.revision += 1
    draft.failure = None
    return {}


def settings(draft: Draft) -> dict:
    """Return the channel and the settings of the poll. All pages must be right."""
    spec, max_grade = method_of(draft)
    k, points = _numbers(draft)
    about, place = draft.answers["about"], draft.answers["place"]
    return {
        "channel_id": int(place["channel"]),
        "title": about["title"],
        "option_lines": about["options"],
        "rule_key": spec.key,
        "k": k,
        "points": points,
        "max_grade": max_grade,
        "closes_at": closing_time(place),
        "reminder_minutes": _number(place["reminder"]),
        "eligible_role_id": _number(place["role"]),
        "mention_role": bool(place["mention"]),
        "quorum": place["quorum"],
        "blank_ballots": bool(place["blank"]),
        "public_ballots": bool(place["names"]),
        "max_suggestions": MAX_SUGGESTIONS,
    }


# ---- posting ----------------------------------------------------------------
async def post(draft: Draft, create: Callable[..., Coroutine], user_id: int) -> None:
    """Post the poll, once however many times this is called, and wait a little for Discord."""
    if draft.posting is None:
        draft.failure = None
        draft.posting = asyncio.create_task(
            create(draft.guild_id, user_id, **settings(draft))
        )
        # Look at its error even if nobody comes back, or Python would log what was typed.
        draft.posting.add_done_callback(lambda task: task.cancelled() or task.exception())
    await asyncio.wait({draft.posting}, timeout=POST_TIMEOUT)  # this doesn't cancel it


def outcome(draft: Draft) -> tuple[str, Election | None]:
    """Say what became of a poll being posted: "sending", "posted", "unsure" or "failed".

    After a failure, the poll doesn't exist and the draft can be corrected and posted again.
    """
    if not draft.posting.done():
        return "sending", None
    error = None if draft.posting.cancelled() else draft.posting.exception()
    if draft.posting.cancelled() or error:
        if isinstance(error, MaybePosted):
            return "unsure", error.election
        if not isinstance(error, v.BallotError):
            # Its message could repeat what was typed.
            log.error("Couldn't post a poll from the website: %s", type(error).__name__)
        draft.failure = error or asyncio.CancelledError()
        draft.posting = None
        return "failed", None
    return "posted", draft.posting.result()


def plain(text: str) -> str:
    """Remove Discord's formatting from the text of a refusal."""
    text = re.sub(r"(?<!\\)(\*\*|`)", "", text)
    return re.sub(r"\\([\\*_~`|\[])", r"\1", text)
