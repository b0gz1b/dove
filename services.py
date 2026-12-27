"""Discord-independent election workflows."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import dates
import voting as v
from store import FINISHED, Election, OptionSubmission, Store


# Ballots one person can cast in a test poll. They all count, and long counts slow the bot down.
MAX_TEST_BALLOTS = 100
MAX_QUORUM = 100_000
# Discord's command and forms refuse larger values before they get here. A web page can't.
MAX_TITLE = 150
MAX_MINUTES = 60 * 24 * 30  # for a duration or a reminder
MAX_GRADE = 100
MAX_K = 24
MAX_SUGGESTIONS = 100  # that one member can have waiting for approval


def _parse_start_at(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        start_at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise v.BallotError("Write the start time like `2026-12-25T18:00+00:00`.") from exc
    if start_at.tzinfo is None or start_at.utcoffset() is None:
        raise v.BallotError("Add a timezone to the start time, such as `+00:00`.")
    timestamp = start_at.timestamp()
    if timestamp <= time.time():
        raise v.BallotError("The start time must be in the future.")
    return timestamp


def _check_settings_are_used(spec: v.RuleSpec, settings: dict) -> None:
    """Refuse a setting that the method ignores: the creator would believe that it applies."""
    for name, value in settings.items():
        if value is not None and name not in spec.needs:
            methods = ", ".join(rule.label for rule in v.RULES.values() if name in rule.needs)
            raise v.BallotError(f"`{name}` only applies to these methods: {methods}. Remove it, or "
                                "choose one of them.")


def build_rule_options(
    spec: v.RuleSpec,
    count: int,
    k: int | None,
    points: str | None,
    max_grade: int | None,
) -> dict:
    options: dict = {}
    if "k" in spec.needs:
        if k is None and spec.key == "phragmen":  # 1 would be Approval voting
            raise v.BallotError("This method needs `k`, the number of winners.")
        kk = k or 1
        if kk >= count:
            raise v.BallotError(f"`k` must be smaller than the number of options ({count}).")
        options["k"] = kk
    if "points" in spec.needs:
        if not points:
            raise v.BallotError("This method needs `points`, like `5,3,1`.")
        options["points"] = v.parse_points(points, count)
    if "max_grade" in spec.needs:
        options |= _grade_scale(spec, max_grade)
    return options


def _grade_scale(spec: v.RuleSpec, max_grade: int | None) -> dict:
    """Majority Judgment uses words unless a highest grade is chosen. They are saved as numbers."""
    if max_grade is None and spec.key == "majority_judgment":
        return {"max_grade": v.BEST_WORD, "grade_words": True}
    return {"max_grade": 10 if max_grade is None else max_grade}


def _check_reminder(reminder_minutes: int | None, duration_minutes: float | None) -> None:
    if reminder_minutes and not duration_minutes:
        raise v.BallotError("A reminder needs a duration, so that voting has a closing time. Set "
                            "`duration_minutes`.")
    if reminder_minutes and reminder_minutes >= duration_minutes:
        raise v.BallotError("The reminder must come after voting opens and before it closes.")


def parse_title(title: str) -> str:
    title = " ".join(title.splitlines())  # a line break could pass for a message from DOVE
    if not title.strip() or len(title) > MAX_TITLE:
        raise v.BallotError("The title must have from 1 to 150 characters.")
    return title


def _check_minutes(duration_minutes: int | None, reminder_minutes: int | None) -> None:
    if duration_minutes is not None and not 1 <= duration_minutes <= MAX_MINUTES:
        raise v.BallotError("Voting must last from 1 minute to 30 days (43200 minutes).")
    if reminder_minutes is not None and not 1 <= reminder_minutes <= MAX_MINUTES:
        raise v.BallotError("The reminder must come from 1 minute to 30 days (43200 minutes) "
                            "before voting closes.")


def parse_quorum(quorum: int | str | None) -> int | None:
    """Read a number of ballots, as typed in a form. Empty: no quorum."""
    text = re.sub(r"\s", "", str(quorum or ""))
    if not text and quorum != 0:
        return None
    if not text.isdecimal() or len(text) > 6 or not 1 <= int(text) <= MAX_QUORUM:
        raise v.BallotError("The quorum must be a whole number of ballots, from 1 to 100000.")
    return int(text)


def check_settings(
    *,
    rule_key: str,
    open_submissions: bool = False,
    k: int | None = None,
    points: str | None = None,
    max_grade: int | None = None,
    duration_minutes: int | None = None,
    start_at: str | None = None,
    manual_start: bool = False,
    reminder_minutes: int | None = None,
    time_zone: str | None = None,
) -> float | None:
    """Refuse settings that are out of range or don't fit together.

    Return the time at which voting is to open.
    """
    if rule_key not in v.RULES:
        raise v.BallotError("Choose a voting method from the list.")
    _check_minutes(duration_minutes, reminder_minutes)
    if k is not None and not 1 <= k <= MAX_K:
        raise v.BallotError("`k` must be from 1 to 24.")
    if max_grade is not None and not 1 <= max_grade <= MAX_GRADE:
        raise v.BallotError("The highest grade must be from 1 to 100.")
    if time_zone is not None:
        dates.find_zone(time_zone)
        if rule_key != "approval":
            raise v.BallotError("Polls about dates use Approval voting.")
        if open_submissions:
            raise v.BallotError("A poll about dates can't collect options.")
    _check_reminder(reminder_minutes, duration_minutes)
    scheduled_start = _parse_start_at(start_at)
    if open_submissions and (scheduled_start is not None or manual_start):
        raise v.BallotError("A poll that collects options can't have a start time or a manual "
                            "start. Start it with `/election start`.")
    if manual_start and scheduled_start is not None:
        raise v.BallotError("Choose a start time or a manual start, not both.")
    _check_settings_are_used(
        v.RULES[rule_key], {"k": k, "points": points, "max_grade": max_grade}
    )
    return scheduled_start


def check_settings_before_options(
    *,
    rule_key: str,
    open_submissions: bool = False,
    k: int | None = None,
    points: str | None = None,
    max_grade: int | None = None,
    duration_minutes: int | None = None,
    start_at: str | None = None,
    manual_start: bool = False,
    reminder_minutes: int | None = None,
    time_zone: str | None = None,
) -> None:
    """Refuse what can be refused before the options are typed.

    `create_election` checks everything again, with the number of options.
    """
    check_settings(
        rule_key=rule_key, open_submissions=open_submissions, k=k, points=points, max_grade=max_grade,
        duration_minutes=duration_minutes, start_at=start_at, manual_start=manual_start,
        reminder_minutes=reminder_minutes, time_zone=time_zone,
    )
    build_rule_options(v.RULES[rule_key], 25, k, points, max_grade)


async def create_election(
    election_store: Store,
    *,
    guild_id: int,
    channel_id: int,
    creator_id: int,
    title: str,
    rule_key: str,
    candidates: str | None = None,
    option_lines: str | None = None,
    open_submissions: bool = False,
    k: int | None = None,
    points: str | None = None,
    max_grade: int | None = None,
    duration_minutes: int | None = None,
    public_ballots: bool = False,
    dummy: bool = False,
    start_at: str | None = None,
    manual_start: bool = False,
    max_suggestions: int | None = None,
    eligible_role_id: int | None = None,
    mention_role: bool = False,
    blank_ballots: bool = False,
    quorum: int | str | None = None,
    reminder_minutes: int | None = None,
    option_descriptions: dict[str, str] | None = None,
    time_zone: str | None = None,
    typed_in: str | None = None,
    closes_at: float | None = None,
) -> Election:
    """Create a poll. If it opens at once, `closes_at` can replace `duration_minutes`."""
    if closes_at is not None:
        if open_submissions or manual_start or start_at is not None:
            raise ValueError("closes_at is for a poll that opens at once")
        duration_minutes = (closes_at - time.time()) / 60
    scheduled_start = check_settings(
        rule_key=rule_key, open_submissions=open_submissions, k=k, points=points,
        max_grade=max_grade, duration_minutes=duration_minutes, start_at=start_at,
        manual_start=manual_start, reminder_minutes=reminder_minutes, time_zone=time_zone,
    )
    title = parse_title(title)
    if max_suggestions is not None and not 1 <= max_suggestions <= MAX_SUGGESTIONS:
        raise v.BallotError("A member can have from 1 to 100 suggestions waiting for approval.")
    quorum = parse_quorum(quorum)
    spec = v.RULES[rule_key]
    date_options = {}
    if open_submissions:
        # Members add more options; `start_election` checks the final number.
        if option_lines is not None:
            names = v.parse_option_lines(option_lines, minimum=0)
        else:
            names = v.parse_candidates(candidates, minimum=0) if candidates else []
        build_rule_options(spec, 25, k, points, max_grade)
        options = {
            "pending_k": k,
            "pending_points": points,
            "duration_minutes": duration_minutes,
        }
        scale = _grade_scale(spec, max_grade)
        options["pending_max_grade"] = scale.pop("max_grade")
        options |= scale
    else:
        if time_zone is not None:
            if candidates or option_lines is None:
                raise v.BallotError(
                    "With `time_zone`, leave `candidates` out and type one date per line."
                )
            zone = dates.find_zone(time_zone)
            language = election_store.guild_setting(guild_id, "language", "en")
            times = dates.parse_dates(option_lines, zone, language, typed_in)
            names = list(times)
            date_options = {"zone": zone, "times": times}
            if scheduled_start is not None:
                _check_before(date_options, scheduled_start)
        elif option_lines is not None:
            names = v.parse_option_lines(option_lines)
        elif candidates:
            names = v.parse_candidates(candidates)
        else:
            raise v.BallotError("List the options, or turn on `open_submissions` to let "
                                "members suggest them.")
        options = build_rule_options(spec, len(names), k, points, max_grade)
        if manual_start or scheduled_start is not None:
            options["duration_minutes"] = duration_minutes
        elif closes_at is not None:
            options["planned_duration"] = round(duration_minutes)  # for copies of the poll

    opens_now = not (open_submissions or manual_start or scheduled_start is not None)
    descriptions = {v.name_key(name): text for name, text in (option_descriptions or {}).items()}

    return await election_store.create(
        tie_break_seed=_draw_seed() if opens_now else None,
        guild_id=guild_id,
        channel_id=channel_id,
        creator_id=creator_id,
        title=title,
        rule_key=spec.key,
        ballot_kind=spec.ballot,
        candidates=names,
        options=options,
        option_descriptions={
            name: descriptions[v.name_key(name)] for name in names if v.name_key(name) in descriptions
        },
        public_ballots=public_ballots,
        dummy=dummy,
        status=(
            "submitting"
            if open_submissions
            else "scheduled"
            if scheduled_start is not None
            else "draft"
            if manual_start
            else "open"
        ),
        closes_at=closes_at if closes_at is not None else (
            time.time() + duration_minutes * 60
            if duration_minutes and not open_submissions
            and scheduled_start is None and not manual_start
            else None
        ),
        starts_at=scheduled_start,
        max_suggestions=max_suggestions,
        eligible_role_id=eligible_role_id,
        mention_role=mention_role and eligible_role_id is not None,
        blank_ballots=blank_ballots,
        quorum=quorum,
        reminder_minutes=reminder_minutes,
        rules_version=v.CURRENT_RULES,
        date_options=date_options,
    )


def _planned_duration(election: Election) -> tuple[int | None, bool]:
    """Return the minutes voting was set to last, and whether that is unknown."""
    duration = election.options.get("duration_minutes") or election.options.get("planned_duration")
    if duration or not election.closes_at:
        return duration, False
    # A poll that opened when it was created, and whose closing time hasn't been changed, shows
    # it exactly. Others keep it when voting opens, except those opened by older versions.
    minutes = (election.closes_at - election.created_at) / 60
    if 1 <= round(minutes) <= MAX_MINUTES and abs(minutes - round(minutes)) * 60 < 0.01:
        return round(minutes), False
    return None, True


def copy_poll(election: Election) -> tuple[dict, list[str], list[str]]:
    """Read what a new poll takes from this one.

    Return the settings for `create_election`, the options to propose, and what can't be copied
    among "duration", "reminder", "start_time" and "suggestions". Ballots, proxies, suggestions,
    names and the start time are never copied, and the new poll uses the current rules.
    """
    spec = v.RULES[election.rule_key]
    saved = election.options
    approved = [s.name for s in election.option_submissions if s.review_status == "approved"]
    suggested = set(map(v.name_key, (
        *approved, *election.option_submitters, *election.candidate_users
    )))
    collecting = election.status in ("submitting", "nominating") or bool(
        election.option_submissions or election.option_submitters or election.candidate_users
        or "pending_max_grade" in saved  # cancelled while it collected options
    )
    # Voting never opened in a cancelled poll that still has this setting.
    draft = election.status == "draft" or (
        election.status == "cancelled" and "duration_minutes" in saved
    )
    names = [name for name in election.candidates if v.name_key(name) not in suggested]
    missing = ["suggestions"] if len(names) < len(election.candidates) else []

    k = points = max_grade = None
    if "k" in spec.needs:
        k = saved.get("k") or saved.get("pending_k")
    if "points" in spec.needs:
        points = saved.get("pending_points")
        if saved.get("points"):
            scale = list(saved["points"])
            while scale and not scale[-1]:  # zeros are added back to suit the number of options
                scale.pop()
            points = ",".join(map(str, scale))
    if "max_grade" in spec.needs and not saved.get("grade_words"):
        max_grade = saved.get("max_grade") or saved.get("pending_max_grade")

    duration, unknown = _planned_duration(election)
    if unknown:
        missing.append("duration")
    reminder = election.reminder_minutes
    if reminder and (not duration or reminder >= duration):
        reminder = None
        missing.append("reminder")
    if election.status == "scheduled":
        missing.append("start_time")

    settings = {
        "title": election.title,
        "rule_key": election.rule_key,
        "open_submissions": collecting,
        "k": k,
        "points": points,
        "max_grade": max_grade,
        "duration_minutes": duration,
        "public_ballots": election.public_ballots,
        "dummy": election.dummy,
        "start_at": None,
        "manual_start": draft and not collecting,
        "max_suggestions": election.max_suggestions,
        "eligible_role_id": election.eligible_role_id,
        "mention_role": election.mention_role,
        "blank_ballots": election.blank_ballots,
        "quorum": election.quorum,
        "time_zone": election.date_options.get("zone"),
        "reminder_minutes": reminder,
        "option_descriptions": {
            name: text for name, text in election.option_descriptions.items()
            if v.name_key(name) not in suggested
        },
    }
    return settings, names, missing


def poll_from_discord(question: str, answers: list[str]) -> tuple[dict, list[str]]:
    """Read what a new poll takes from one of Discord's own polls (#220).

    Return the settings for `create_election`, except the method, and the options to propose.
    Votes are never read. Names are checked once the form is sent, so that people can correct
    them there."""
    def one_line(text: str) -> str:
        return " ".join(text.split())

    settings = {
        "title": one_line(question)[:MAX_TITLE].rstrip(),  # Discord allows 300 characters
        "rule_key": None,
        "open_submissions": False,
        "k": None,
        "points": None,
        "max_grade": None,
        "duration_minutes": None,
        "start_at": None,
        "manual_start": False,
        "eligible_role_id": None,
        "reminder_minutes": None,
        "time_zone": None,
    }
    return settings, [name for name in map(one_line, answers) if name]


def is_not_started(election: Election) -> bool:
    return election.status in ("submitting", "nominating", "draft", "scheduled")


def accepts_votes(election: Election) -> bool:
    """Say if voting is going on. It stops at the closing time, even if the poll isn't closed yet."""
    return election.is_open and not (election.closes_at and election.closes_at <= time.time())


def _check_enough_options(election: Election) -> None:
    if len(election.candidates) < 2:
        raise v.BallotError("The poll needs at least two options before voting can open.")


def check_can_start(election: Election) -> None:
    """Refuse to open a vote that has already started, or that isn't ready."""
    if not is_not_started(election):
        raise v.BallotError("This poll has already started or ended.")
    if election.status in ("submitting", "nominating") and election.pending_options:
        raise v.BallotError("Approve or reject every suggestion before opening the vote.")
    _check_enough_options(election)


def start_election(election: Election, *, now: float | None = None):
    """Open the vote. Return a function that undoes it if it can't be saved."""
    check_can_start(election)  # before settings that depend on the number of options
    if election.status in ("submitting", "nominating"):
        duration = election.options.get("duration_minutes")
        options = build_rule_options(
            v.RULES[election.rule_key],
            len(election.candidates),
            election.options.get("pending_k"),
            election.options.get("pending_points"),
            None if election.options.get("grade_words")
            else election.options.get("pending_max_grade", 10),
        )
    else:
        duration = election.options.get("duration_minutes")
        options = {
            key: value for key, value in election.options.items() if key != "duration_minutes"
        }

    if duration:
        options["planned_duration"] = duration  # for copies of the poll

    before = {
        name: getattr(election, name)
        for name in ("options", "closes_at", "starts_at", "status", "tie_break_seed")
    }
    election.options = options
    election.tie_break_seed = _draw_seed()
    election.closes_at = (
        (time.time() if now is None else now) + duration * 60 if duration else None
    )
    election.starts_at = None
    election.status = "open"

    def undo():
        for name, value in before.items():
            setattr(election, name, value)

    return undo


def check_can_correct(election: Election) -> None:
    """Refuse to change options once voting has opened or a ballot exists."""
    if election.status == "cancelled":
        raise v.BallotError("This poll was cancelled.")
    if not is_not_started(election):
        raise v.BallotError("Options can only be corrected before voting opens.")
    if election.ballots or any(election.proxy_ballots.values()):
        raise v.BallotError("Options can't be corrected once someone has voted.")


def _check_still_there(election: Election, name: str) -> None:
    check_can_correct(election)
    if name not in election.candidates:
        raise v.BallotError("That option changed in the meantime. Open the menu again.")


# What a correction can change. Each is replaced, never changed in place, so that it can be undone.
_NAMED = ("candidates", "option_descriptions", "option_submitters", "candidate_users", "options",
          "date_options")


def _correction_undo(election: Election, submissions: list[OptionSubmission]):
    before = {name: getattr(election, name) for name in _NAMED}
    records = [(s, s.name, s.review_status, s.reviewed_by) for s in submissions]

    def undo():
        for name, value in before.items():
            setattr(election, name, value)
        for submission, *values in records:
            submission.name, submission.review_status, submission.reviewed_by = values

    return undo


def _approved_suggestions(election: Election, name: str) -> list[OptionSubmission]:
    key = v.name_key(name)
    return [
        s for s in election.option_submissions
        if s.review_status == "approved" and v.name_key(s.name) == key
    ]


def _move_date(election: Election, name: str, new: str | None, timestamp: int = 0) -> None:
    """Keep the date of an option under its new name, or forget it."""
    times = dict(election.date_options.get("times", {}))
    times.pop(name, None)
    if new is not None:
        times[new] = timestamp
    election.date_options = election.date_options | {"times": times}


def rename_option(
    election: Election, name: str, new: str, language: str = "en", typed_in: str | None = None
):
    """Rename an option before voting opens. Everything kept under its name follows.

    Return a function that undoes it, and the suggestions whose message must be updated.
    """
    _check_still_there(election, name)
    timestamp = None
    if election.date_options:  # the new name must be a date too
        new, timestamp = dates.parse_date(new, election.date_options["zone"], language, typed_in)
        if election.starts_at is not None and election.starts_at >= timestamp:
            raise v.BallotError(_OPENS_TOO_LATE)
        times = election.date_options.get("times", {})
        if any(times.get(option) == timestamp for option in election.candidates if option != name):
            raise v.BallotError("That option is already in the poll or waiting for approval.")
    new = v.parse_candidate_name(new)
    key = v.name_key(new)
    others = [option for option in election.candidates if option != name]
    if key in map(v.name_key, [*others, *(s.name for s in election.pending_options)]):
        raise v.BallotError("That option is already in the poll or waiting for approval.")
    submissions = _approved_suggestions(election, name)
    undo = _correction_undo(election, submissions)
    election.candidates = [new if option == name else option for option in election.candidates]
    for field in ("option_descriptions", "option_submitters", "candidate_users"):
        setattr(election, field, {
            new if option == name else option: value
            for option, value in getattr(election, field).items()
        })
    for submission in submissions:
        submission.name = new
    if timestamp is not None:
        _move_date(election, name, new, timestamp)
    return undo, submissions


def remove_option(election: Election, name: str, manager_id: str):
    """Remove an option before voting opens. A suggestion it came from stays, as rejected.

    Return a function that undoes it, and the suggestions whose message must be updated.
    """
    _check_still_there(election, name)
    remaining = [option for option in election.candidates if option != name]
    options = election.options
    # A poll that collects options is checked when voting opens: more can still be added.
    if election.status in ("draft", "scheduled"):
        if len(remaining) < 2:
            raise v.BallotError("The poll needs at least two options before voting can open.")
        spec = v.RULES[election.rule_key]
        if {"k", "points"} & set(spec.needs):
            scale = list(options.get("points", ()))
            while scale and not scale[-1]:  # zeros are added back to suit the number of options
                scale.pop()
            options = options | build_rule_options(
                spec, len(remaining), options.get("k"), ",".join(map(str, scale)),
                options.get("max_grade", 10),
            )
    submissions = _approved_suggestions(election, name)
    undo = _correction_undo(election, submissions)
    election.candidates = remaining
    election.options = options
    for field in ("option_descriptions", "option_submitters", "candidate_users"):
        setattr(election, field, {
            option: value for option, value in getattr(election, field).items() if option != name
        })
    for submission in submissions:
        submission.review_status = "rejected"
        submission.reviewed_by = manager_id
    if election.date_options:
        _move_date(election, name, None)
    return undo, submissions


def remove_description(election: Election, name: str):
    """Remove an option's description before voting opens. A suggestion keeps its own record."""
    _check_still_there(election, name)
    undo = _correction_undo(election, [])
    election.option_descriptions = {
        option: text for option, text in election.option_descriptions.items() if option != name
    }
    return undo, []


# Tells these seeds from those that older versions draw at closing. It is part of the seed.
_DRAWN_AT_OPENING = "opening-"


def _draw_seed() -> str:
    """Draw the seed that settles ties inside the voting method, when voting opens."""
    return _DRAWN_AT_OPENING + secrets.token_hex(16)


def seed_fingerprint(election: Election) -> str | None:
    """Return the SHA-256 shown on the poll from its opening, if the seed was drawn then.

    It proves that the seed wasn't drawn again after the votes.
    """
    seed = election.tie_break_seed or ""
    if not seed.startswith(_DRAWN_AT_OPENING):
        return None
    return hashlib.sha256(seed.encode()).hexdigest()


def close_election(election: Election) -> None:
    """Stop the vote."""
    if seed_fingerprint(election) is None:  # opened by an older version
        election.tie_break_seed = secrets.token_hex(16)
    election.status = "closed"
    election.closed_at = time.time()
    election.pending_results_page = 0


def undo_close(election: Election) -> None:
    """Reopen a poll whose closure couldn't be saved."""
    if seed_fingerprint(election) is None:
        election.tie_break_seed = None  # the next closure draws it
    election.status = "open"
    election.closed_at = None
    election.pending_results_page = None


_OPENS_TOO_LATE = "Voting must open before the first date."


def check_before_dates(election: Election, opening: float) -> None:
    """Refuse to open the vote of a poll about dates once one of them has passed."""
    if election.date_options:
        _check_before(election.date_options, opening)


def _check_before(date_options: dict, opening: float) -> None:
    if opening >= min(date_options.get("times", {}).values(), default=math.inf):
        raise v.BallotError(_OPENS_TOO_LATE)


def settings_version(election: Election) -> str:
    """Name the settings that `edit_election` changes, to notice that they changed."""
    settings = (
        election.status, election.title, election.starts_at, election.closes_at,
        election.options.get("duration_minutes"), election.reminder_minutes,
    )
    return hashlib.sha256(repr(settings).encode()).hexdigest()[:16]


def edit_election(
    election: Election,
    *,
    title: str | None = None,
    duration_minutes: int | None = None,
    start_at: str | None = None,
    reminder_minutes: int | None = None,
    closes_at: float | None = None,
):
    """Change a poll. A duration or reminder of 0 removes it.

    Once voting is open, the title is fixed, and the duration counts from now or `closes_at`
    replaces it. Return a function that undoes the change, in case it can't be saved.
    """
    if not accepts_votes(election) and not is_not_started(election):
        raise v.BallotError(
            "This poll was cancelled." if election.status == "cancelled" else "This poll is closed."
        )
    if election.is_open and (title is not None or start_at is not None):
        raise v.BallotError("Once voting is open, only the closing time and reminder can change.")
    if start_at is not None and election.status in ("submitting", "nominating"):
        raise v.BallotError(
            "A poll that collects options can't have a start time or a manual start. Start it "
            "with `/election start`."
        )
    if title is not None:
        title = parse_title(title)
    now = time.time()
    if closes_at is not None:
        duration_minutes = (closes_at - now) / 60
    _check_minutes(None if duration_minutes == 0 else duration_minutes, reminder_minutes or None)
    starts_at = _parse_start_at(start_at)
    reminder = election.reminder_minutes if reminder_minutes is None else reminder_minutes or None
    if not election.is_open:
        duration = election.options.get("duration_minutes")
    else:
        duration = (election.closes_at - now) / 60 if election.closes_at else None
    if duration_minutes is not None:
        duration = duration_minutes or None
        if duration is None and reminder_minutes is None:
            reminder = None  # nothing left to remind of
    if reminder_minutes is not None or duration_minutes is not None:
        _check_reminder(reminder, duration)

    if starts_at is not None:
        check_before_dates(election, starts_at)

    before = {name: getattr(election, name) for name in (
        "title", "starts_at", "status", "reminded_for", "reminder_minutes", "closes_at",
        "mention_role",  # the bot may change it too
    )} | {"options": election.options.copy()}

    def undo():
        for name, value in before.items():
            setattr(election, name, value)

    if title is not None:
        election.title = title
    if starts_at is not None:
        election.starts_at = starts_at
        election.status = "scheduled"
    if reminder and reminder != election.reminder_minutes:  # a removed one was still posted
        election.reminded_for = None
    election.reminder_minutes = reminder
    if duration_minutes is not None:
        if election.is_open:
            planned = _planned_duration(election)[0]  # read before the closing time changes
            if not duration:
                election.options.pop("planned_duration", None)
            elif planned:
                election.options["planned_duration"] = planned
            election.closes_at = closes_at or (now + duration * 60 if duration else None)
        else:
            election.options["duration_minutes"] = duration
    return undo


def reminder_is_due(election: Election, now: float) -> bool:
    return bool(
        election.is_open
        and election.closes_at
        and election.reminder_minutes
        and election.reminded_for != election.closes_at
        and election.closes_at - election.reminder_minutes * 60 <= now < election.closes_at
    )


def put_ballot(election: Election, user_id: str, ballot, ballot_owner: str | None = None):
    """Store a ballot. Return a function that takes it back if it can't be saved.

    That function does nothing if the ballot was removed or replaced in the meantime.
    """
    if ballot_owner is not None:
        ballots, key = election.proxy_ballots.setdefault(user_id, {}), ballot_owner
    else:
        ballots, key = election.ballots, user_id
    existed, previous = key in ballots, ballots.get(key)
    # In a test poll, each vote adds a ballot instead of replacing the last one.
    stored = [*(previous or []), ballot] if election.dummy and ballot_owner is None else ballot
    ballots[key] = stored

    def undo():
        if ballots.get(key) is not stored:
            return
        if existed:
            ballots[key] = previous
        else:
            del ballots[key]
            if ballot_owner is not None and not ballots:
                election.proxy_ballots.pop(user_id, None)

    return undo


def _order_voter(key: str) -> str:
    """Return whose ballot an entry of `ballot_order` is."""
    # A list: one of several ballots of the same person.
    return json.loads(key)[1] if key.startswith("[") else key


def withdraw_ballot(election: Election, user_id: str):
    """Remove the ballots someone cast themselves. Return a function that puts them back if this
    can't be saved, or None if there is none.

    A ballot cast by their proxy holder stays: taking back the proxy removes it.
    """
    if user_id not in election.ballots:
        return None
    ballot, order = election.ballots.pop(user_id), election.ballot_order
    # With a proxy ballot, their place in the order is that of the proxy ballot.
    if order is not None and not proxy_ballot_is_cast(election, user_id):
        election.ballot_order = [key for key in order if _order_voter(key) != user_id]

    def undo():
        if user_id not in election.ballots:
            election.ballots[user_id] = ballot
            election.ballot_order = order

    return undo


# With fewer people, numbers about combinations of options tell too much about each of them.
MIN_PEOPLE_FOR_PAIRS = 5


def pairs_are_public(election: Election, ballots: list[tuple[str, object]]) -> bool:
    """Tell whether everyone may see which two options suit the most people (#215). If not, only
    those who can publish the ballots may.

    `ballots` are the counted ballots with their voters. This counts the people who cast them: a
    proxy holder, or someone who votes again in a test poll, knows what all their ballots say.
    Ballots that choose nothing don't count, since they hide nobody."""
    people = {
        election.procurations[voter] if proxy_ballot_is_cast(election, voter) else voter
        for voter, ballot in ballots
        if not v.is_blank(ballot) and v.suitable_options(election.ballot_kind, ballot)
    }
    return len(people) >= MIN_PEOPLE_FOR_PAIRS


def check_can_publish(election: Election, identified: bool, *, is_manager: bool) -> None:
    """Refuse to give a poll's ballots, or their voters' names if `identified`.

    `is_manager` tells whether the person created the poll or manages the server.
    """
    if not is_manager:
        raise v.BallotError(
            "Only the poll creator or someone with **Manage Server** can publish ballots."
        )
    if identified and not election.public_ballots:
        raise v.BallotError("This poll doesn't allow publishing names.")
    if election.status == "cancelled":
        raise v.BallotError("This poll was cancelled.")
    if election.status != "closed":
        raise v.BallotError("Ballots can only be published once the poll is closed.")


def published_ballots_of(
    order: list[str], keys: list[str], ballots: list[tuple[str, object]], user_id: str
) -> list[tuple[int, object]]:
    """Return someone's counted ballots with their numbers in the published list.

    `keys` names each of `ballots`, the counted ballots with their voters, as `order` does.
    """
    by_key = dict(zip(keys, ballots))
    return [
        (number, by_key[key][1])
        for number, key in enumerate(order, 1)
        if by_key[key][0] == user_id
    ]


def cancel_election(election: Election):
    """Abandon a poll that isn't closed. Its ballots are kept until it is deleted.

    Return a function that puts the poll back if this can't be saved.
    """
    if election.status == "cancelled":
        raise v.BallotError("This poll was cancelled.")
    if not election.is_open and not is_not_started(election):
        raise v.BallotError("This poll is closed.")
    status, pending = election.status, election.pending_options
    election.status = "cancelled"
    election.closed_at = time.time()
    for submission in pending:
        submission.review_status = "cancelled"
    election.pending_options = []

    def undo():
        election.status = status
        election.closed_at = None
        for submission in pending:
            submission.review_status = None
        election.pending_options = pending

    return undo


def suggest_option(
    election: Election, user_id: str, option: str, description: str = "", *, is_manager: bool = False
) -> OptionSubmission:
    """Add a member's suggestion to those waiting for approval."""
    if election.status not in ("submitting", "nominating"):
        raise v.BallotError("This poll isn't taking suggestions.")
    name = v.parse_candidate_name(option)
    key = v.name_key(name)
    if any(key == v.name_key(taken) for taken in election.candidates) or any(
        key == v.name_key(item.name) for item in election.pending_options
    ):
        raise v.BallotError("That option is already in the poll or waiting for approval.")
    if len(election.pending_options) >= 100:
        raise v.BallotError("This poll already has 100 suggestions waiting for approval.")
    if not is_manager:
        if any(
            item.review_status == "rejected" and v.name_key(item.name) == key
            for item in election.option_submissions
        ):
            raise v.BallotError("That option was already rejected.")
        waiting = sum(item.user_id == user_id for item in election.pending_options)
        if election.max_suggestions is not None and waiting >= election.max_suggestions:
            raise v.BallotError(
                "You already have the maximum number of suggestions waiting for approval in this "
                "poll."
            )
    submission = OptionSubmission(
        id=election.next_option_submission_id,
        name=name,
        description=description.strip(),
        user_id=user_id,
    )
    election.next_option_submission_id += 1
    election.pending_options.append(submission)
    election.option_submissions.append(submission)
    return submission


def withdraw_suggestion(election: Election, user_id: str, submission_id: int):
    """Remove someone's own suggestion that is waiting for approval.

    Return it, and a function that puts it back if this can't be saved.
    """
    proposal = next((item for item in election.pending_options if item.id == submission_id), None)
    if election.status not in ("submitting", "nominating") or proposal is None:
        raise v.BallotError("This suggestion is no longer waiting for approval.")
    if proposal.user_id != user_id:
        raise v.BallotError("Only the person who made this suggestion can withdraw it.")
    return proposal, _remove_suggestion(election, proposal)


def _remove_suggestion(election: Election, proposal: OptionSubmission):
    election.pending_options.remove(proposal)
    election.option_submissions.remove(proposal)
    status = proposal.review_status
    proposal.review_status = "withdrawn"

    def undo():
        proposal.review_status = status
        for items in (election.pending_options, election.option_submissions):
            items.append(proposal)
            items.sort(key=lambda item: item.id)

    return undo


def approved_name(election: Election, proposal: OptionSubmission) -> str:
    """Return the name under which a suggestion joins the poll.

    It is checked again: an older version may have accepted it.
    """
    name = v.parse_candidate_name(proposal.name)
    if v.name_key(name) in map(v.name_key, election.candidates):
        raise v.BallotError("That option is already in the poll or waiting for approval.")
    return name


def review_suggestion(election: Election, submission_id: int, reviewer_id: str, *, accept: bool):
    """Approve or reject a suggestion. Return it, and a function that undoes this.

    Other suggestions can arrive before it is undone: they stay.
    """
    if election.status not in ("submitting", "nominating"):
        raise v.BallotError("Suggestions can only be approved or rejected before voting opens.")
    proposal = next((s for s in election.pending_options if s.id == submission_id), None)
    if proposal is None:
        raise v.BallotError("No suggestion with that number is waiting for approval.")
    if accept and len(election.candidates) >= 25:
        raise v.BallotError("This poll already has 25 options, the maximum.")
    before = proposal.name, proposal.review_status, proposal.reviewed_by
    position = election.pending_options.index(proposal)
    if accept:
        name = proposal.name = approved_name(election, proposal)
        election.candidates.append(name)
        election.option_submitters[name] = proposal.user_id
        if proposal.description:
            election.option_descriptions[name] = proposal.description
    election.pending_options.remove(proposal)
    proposal.review_status = "approved" if accept else "rejected"
    proposal.reviewed_by = reviewer_id

    def undo():
        if accept:
            election.candidates.remove(name)
            election.option_submitters.pop(name, None)
            election.option_descriptions.pop(name, None)
        proposal.name, proposal.review_status, proposal.reviewed_by = before
        election.pending_options.insert(position, proposal)

    return proposal, undo


def _drop_proxy(election: Election, giver_id: str, *, by_giver: bool = True) -> str | None:
    """Remove a voter's proxy, with any ballot its holder cast. Return the holder."""
    holder = election.procurations.pop(giver_id, None)
    if holder is not None and by_giver:
        revocations = election.proxy_revocations.get(giver_id, 0)
        election.proxy_revocations[giver_id] = revocations + 1
    if holder is not None and holder in election.proxy_ballots:
        election.proxy_ballots[holder].pop(giver_id, None)
        if not election.proxy_ballots[holder]:
            del election.proxy_ballots[holder]
    return holder


def proxy_limits(election_store: Store, guild_id: int) -> dict[str, int]:
    """Return a server's limits, as keyword arguments for `give_proxy`."""
    return {
        "max_received": election_store.guild_setting(guild_id, "max_proxies_received", 1),
        "max_revocations": election_store.guild_setting(guild_id, "max_proxy_revocations", 1),
    }


def can_give_proxy(election: Election, giver_id: str, max_revocations: int) -> bool:
    """Tell whether the voter may give a proxy, or change the one they gave.

    Changing it counts as a revocation, so that it doesn't get around the limit.
    """
    revocations = election.proxy_revocations.get(giver_id, 0)
    if giver_id in election.procurations:
        revocations += 1
    return revocations < max_revocations


def check_can_give_proxy(election: Election, giver_id: str, max_revocations: int) -> None:
    if can_give_proxy(election, giver_id, max_revocations):
        return
    if giver_id in election.procurations:
        raise v.BallotError(
            "You can't change who holds your proxy in this poll. You can only revoke it."
        )
    raise v.BallotError(
        "You can no longer give a proxy in this poll, because you already revoked yours."
    )


def proxy_ballot_is_cast(election: Election, giver_id: str) -> bool:
    """Tell whether the proxy holder has cast this voter's ballot."""
    holder = election.procurations.get(giver_id)
    return giver_id in election.proxy_ballots.get(holder, {})


def ballot_limit_reached(election: Election, user_id: str, giver_id: str | None = None) -> bool:
    """Tell whether someone has no ballot left to cast in a test poll, for `giver_id` if given.

    Their own ballots add up, and each proxy ballot they cast counts as one more. Casting a proxy
    ballot again replaces it, so that is always allowed.
    """
    if not election.dummy:
        return False
    proxy_ballots = election.proxy_ballots.get(user_id, {})
    if giver_id in proxy_ballots:
        return False
    return len(election.ballots.get(user_id, [])) + len(proxy_ballots) >= MAX_TEST_BALLOTS


def check_proxies_can_change(election: Election) -> None:
    if election.status == "cancelled":
        raise v.BallotError("This poll was cancelled.")
    if not accepts_votes(election) and not is_not_started(election):
        raise v.BallotError("This poll is closed.")


def give_proxy(
    election: Election,
    giver_id: str,
    holder_id: str,
    *,
    is_member: bool = True,
    is_bot: bool = False,
    max_received: int = 1,
    max_revocations: int = 1,
) -> str | None:
    """Give a voter's proxy to someone. Return the previous holder, if there was one."""
    check_proxies_can_change(election)
    if holder_id == giver_id:
        raise v.BallotError("You can't give your proxy to yourself.")
    if not is_member:
        raise v.BallotError("That person isn't on this server.")
    if is_bot:
        raise v.BallotError("You can't give your proxy to a bot.")
    if election.procurations.get(giver_id) == holder_id:
        raise v.BallotError("This person already has your proxy.")
    if giver_id in election.proxy_declines.get(holder_id, []):
        raise v.BallotError("This person declined your proxy in this poll. Choose someone else.")
    check_can_give_proxy(election, giver_id, max_revocations)
    if list(election.procurations.values()).count(holder_id) >= max_received:
        raise v.BallotError(
            "This person already holds the maximum number of proxies for this poll."
        )
    seen = {giver_id}
    current = holder_id
    while current is not None:
        if current in seen:
            raise v.BallotError("This person's proxy already leads back to you.")
        seen.add(current)
        current = election.procurations.get(current)
    previous = _drop_proxy(election, giver_id)
    election.procurations[giver_id] = holder_id
    return previous


def revoke_proxy(election: Election, giver_id: str) -> str:
    """Take back a voter's proxy. Return the person who held it."""
    check_proxies_can_change(election)
    if giver_id not in election.procurations:
        raise v.BallotError("You haven't given anyone your proxy.")
    return _drop_proxy(election, giver_id)


def decline_proxy(election: Election, holder_id: str, giver_id: str) -> None:
    """Refuse a proxy received, and further ones from this voter in this poll.

    It doesn't count as a revocation: the voter can still choose someone else.
    """
    check_proxies_can_change(election)
    if election.procurations.get(giver_id) != holder_id:
        raise v.BallotError("You no longer have this person's proxy.")
    _drop_proxy(election, giver_id, by_giver=False)
    election.proxy_declines.setdefault(holder_id, []).append(giver_id)


def accept_proxy_again(election: Election, holder_id: str, giver_id: str) -> None:
    """Let a voter whose proxy was declined offer it again."""
    check_proxies_can_change(election)
    if giver_id not in election.proxy_declines.get(holder_id, []):
        raise v.BallotError("You haven't declined this person's proxy in this poll.")
    election.proxy_declines[holder_id].remove(giver_id)


# ---- retention and personal data --------------------------------------------
REMOVED_GUILD_DAYS = 30
ERASED_PREFIX = "erased-"


async def set_retention(election_store: Store, guild_id: int, days: int) -> None:
    settings = election_store.guild_settings.setdefault(str(guild_id), {})
    if not settings.get("retention_days"):
        settings["retention_set_at"] = time.time()
    await election_store.set_guild_setting(guild_id, "retention_days", days)


def guilds_left_for_good(election_store: Store, now: float, present: set[int]) -> set[int]:
    """Return the servers that removed the bot long enough ago to delete what they stored.

    `present` is where the bot is now. A removal date there is wrong, so it is cleared: a later
    removal must start a new period.
    """
    left = set()
    for key, settings in list(election_store.guild_settings.items()):
        guild_id, left_at = int(key), settings.get("left_at")
        if guild_id in present:
            note_guild(election_store, guild_id, None)
        elif left_at and now - left_at > REMOVED_GUILD_DAYS * 86400:
            left.add(guild_id)
    return left


async def forget_guilds(election_store: Store, guild_ids: set[int]) -> None:
    """Delete the settings of servers left for good, once none of their polls remain."""
    keep = {election.guild_id for election in election_store.elections.values()}
    for guild_id in guild_ids - keep:
        # The date is gone if the server invited the bot back in the meantime.
        if election_store.guild_setting(guild_id, "left_at"):
            del election_store.guild_settings[str(guild_id)]
    await election_store.save_unsaved()


def website_is_on(election_store: Store, guild_id: int) -> bool:
    """Tell whether the website, if the bot has one, shows a server's polls. Its admins can say no."""
    return election_store.guild_setting(guild_id, "website", True)


def expired_elections(
    election_store: Store,
    now: float,
    retention: dict[int, int] | None = None,
    left_guilds: set[int] = frozenset(),
) -> list[Election]:
    """Return the polls to delete: those kept long enough, and those of `left_guilds`.

    `retention` tells how many days other settings would keep polls, instead of the saved ones.
    """
    expired = []
    for election in election_store.elections.values():
        guild_id = election.guild_id
        if guild_id in left_guilds:
            expired.append(election)
            continue
        if retention is None:
            days = election_store.guild_setting(guild_id, "retention_days", 0)
        else:
            days = retention.get(guild_id, 0)
        if not days or election.status not in FINISHED:
            continue
        # Polls closed by older versions have no closing time: count from when this was set.
        ended_at = election.closed_at or election_store.guild_setting(
            guild_id, "retention_set_at", now
        )
        if now - ended_at > days * 86400 and election.pending_results_page is None:
            expired.append(election)
    return expired


def note_guild(election_store: Store, guild_id: int, left_at: float | None) -> None:
    """Record when a server removed the bot, or that it is there."""
    settings = election_store.guild_settings.get(str(guild_id), {})
    if left_at is None:
        settings.pop("left_at", None)
    elif "left_at" not in settings:
        election_store.guild_settings.setdefault(str(guild_id), settings)["left_at"] = left_at


def note_present_guilds(election_store: Store, present: set[int], now: float) -> None:
    known = {election.guild_id for election in election_store.elections.values()}
    for guild_id in known | {int(guild_id) for guild_id in election_store.guild_settings}:
        note_guild(election_store, guild_id, None if guild_id in present else now)


def ballots_csv(data: dict, *, labels: tuple[str, str, str], delimiter: str = ",") -> bytes:
    """Write the ballots of `counting.export_data` for a spreadsheet, one row per ballot.

    Each option has a column: its rank (tied options share it), its grade, or 1 and 0. It is
    empty if the ballot leaves the option out, so a blank ballot has empty cells only. `labels` name the first columns.
    """
    poll, ballots = data["poll"], data["ballots"]
    named = any("voter_id" in entry for entry in ballots)
    text = io.StringIO()
    writer = csv.writer(text, delimiter=delimiter)
    writer.writerow([*(labels if named else labels[:1]), *map(_not_a_formula, poll["options"])])
    for number, entry in enumerate(ballots, 1):
        row = [number]
        if named:
            voter = entry["voter_id"]
            # As a bare number, a spreadsheet would round it.
            row += [f"<@{voter}>" if voter.isdecimal() else voter, int(entry["by_proxy"])]
        row += _ballot_cells(poll["ballot"], entry["ballot"], poll["options"])
        writer.writerow(row)
    return text.getvalue().encode("utf-8-sig")  # Excel needs the byte order mark


def _not_a_formula(name: str) -> str:
    """Members choose the names of options: a spreadsheet must not run them.

    A spreadsheet may split names on another separator than the file's.
    """
    return re.sub(r"(^|[,;\t])(\s*[=+\-@])", r"\1'\2", name)


def _ballot_cells(kind: str, ballot, options: list[str]) -> list:
    if v.is_blank(ballot):
        return [""] * len(options)
    if kind == "ranking":
        ranks = {name: rank for rank, level in enumerate(ballot, 1) for name in level}
        return [ranks.get(name, "") for name in options]
    if kind == "grades":
        return [ballot.get(name, "") for name in options]
    chosen = ballot if kind == "approval" else [ballot]
    return [int(name in chosen) for name in options]


def member_data(election_store: Store, user_id: str) -> dict:
    """Return everything stored about someone, without revealing who else is involved.

    The only other person named is the proxy holder they chose: not those who gave them a proxy
    or declined theirs. Every field that `_erase_from` handles must show up here.

    The title is left out if all they did is receive or decline proxies: they may never have been
    able to see the poll.
    """
    polls = []
    voted = election_store.ballots_of(user_id)
    for election in election_store.elections.values():
        read = election.has_ballots_in_memory or election.id in voted
        data = {
            "ballot": election.ballots.get(user_id) if read else None,
            "gave_a_proxy": user_id in election.procurations or None,
            "proxy_holder": election.procurations.get(user_id),
            "ballot_cast_by_proxy": election.proxy_ballots.get(
                election.procurations.get(user_id), {}
            ).get(user_id),
            "proxies_received": list(election.procurations.values()).count(user_id) or None,
            # A ballot cast for someone else stays theirs: it is given without their name.
            "ballots_cast_for_others": list(election.proxy_ballots.get(user_id, {}).values())
            or None,
            # Kept at 0 once they accept someone again: their ID is still stored.
            "proxies_declined": len(election.proxy_declines[user_id])
            if user_id in election.proxy_declines
            else None,
            "your_proxy_declined": sum(
                user_id in givers for givers in election.proxy_declines.values()
            )
            or None,
            "published_ballot_numbers": [
                number
                for number, key in enumerate(election.ballot_order or [], 1)
                if user_id == _order_voter(key)
            ]
            or None,
            "proxy_revocations": election.proxy_revocations.get(user_id),
            "suggestions": [
                {
                    "option": item.name,
                    "description": item.description,
                    "status": item.review_status or "pending",
                }
                for item in election.option_submissions
                if item.user_id == user_id
            ]
            or None,
            "suggestions_reviewed": sum(
                item.reviewed_by == user_id for item in election.option_submissions
            )
            or None,
            # Older polls credit options without keeping the suggestion.
            "options_credited_to_you": list(
                dict.fromkeys(
                    option
                    for credits in (election.candidate_users, election.option_submitters)
                    for option, author in credits.items()
                    if author == user_id
                )
            )
            or None,
            "created_this_poll": str(election.creator_id) == user_id or None,
        }
        data = {key: value for key, value in data.items() if value is not None}
        if data:
            took_part = data.keys() - {"proxies_received", "proxies_declined"}
            polls.append(
                {
                    "server_id": str(election.guild_id),
                    "poll": election.id,
                    **({"title": election.title} if took_part else {}),
                    "status": election.status,
                    **data,
                }
            )
    return {"user_id": user_id, "polls": polls}


def unfinished_polls_of(election_store: Store, user_id: str) -> list[Election]:
    """Return the polls someone can still be withdrawn from: those taking votes or not started,
    where they have a ballot, a proxy given or received, or a waiting suggestion.
    """
    return [
        e
        for e in election_store.elections.values()
        if (accepts_votes(e) or is_not_started(e)) and _takes_part(e, user_id)
    ]


def closing_polls_of(election_store: Store, user_id: str) -> list[Election]:
    """Return the polls with someone's data whose time is up, but that aren't closed yet.

    They can neither be withdrawn from nor erased until the bot closes them, seconds later.
    """
    return [
        e
        for e in election_store.elections.values()
        if e.status == "open" and not accepts_votes(e) and _takes_part(e, user_id)
    ]


def _takes_part(election: Election, user_id: str) -> bool:
    return (
        user_id in election.ballots
        or user_id in election.procurations
        or user_id in election.procurations.values()
        or any(item.user_id == user_id for item in election.pending_options)
    )


@dataclass
class Withdrawal:
    """What `withdraw_member` removed from a poll, and how to put it back."""

    election: Election
    holder: str | None  # who held their proxy
    givers: list[str]  # who had given them their proxy
    suggestions: list[OptionSubmission]
    undo: Callable[[], None]


def withdraw_member(election: Election, user_id: str) -> Withdrawal:
    """Take someone out of a poll that isn't finished.

    Their ballots, their proxy, those they hold and their waiting suggestions are removed. The
    proxy they gave counts as revoked, and their revocations and refusals of proxies are kept:
    otherwise withdrawing would get around the limits.
    """
    holder = election.procurations.get(user_id)
    givers = [giver for giver, other in election.procurations.items() if other == user_id]
    suggestions = [item for item in election.pending_options if item.user_id == user_id]
    revocations = election.proxy_revocations.get(user_id)
    proxies = []  # (giver, holder, ballot cast, its value)
    for giver, other in [(user_id, holder)] * (holder is not None) + [(g, user_id) for g in givers]:
        cast = election.proxy_ballots.get(other, {})
        proxies.append((giver, other, giver in cast, cast.get(giver)))

    # Before the proxy goes, so that the ballot order keeps matching the ballots.
    undo_ballot = withdraw_ballot(election, user_id)
    for giver, *_ in proxies:
        _drop_proxy(election, giver, by_giver=giver == user_id)
    undo_suggestions = [_remove_suggestion(election, item) for item in suggestions]

    def undo():
        for undo_suggestion in undo_suggestions:
            undo_suggestion()
        for giver, other, cast, ballot in proxies:
            if giver in election.procurations:  # changed in the meantime
                continue
            election.procurations[giver] = other
            if cast:
                election.proxy_ballots.setdefault(other, {})[giver] = ballot
            if giver == user_id:
                if revocations is None:
                    election.proxy_revocations.pop(user_id, None)
                else:
                    election.proxy_revocations[user_id] = revocations
        if undo_ballot:
            undo_ballot()

    return Withdrawal(election, holder, givers, suggestions, undo)


def erase_member(election_store: Store, user_id: str) -> list[Election]:
    """Replace someone's ID with a random alias in finished polls. Return the polls changed.

    Their ballots and proxies still count, so that results stay the same.
    """
    changed = []
    voted = election_store.ballots_of(user_id)
    for number in voted:
        # Read them all first: a failure after some changes would leave those unsaved.
        election_store.elections[number].ballots
    for election in election_store.elections.values():
        if election.status in FINISHED and _erase_from(
            election, user_id, voted=election.has_ballots_in_memory or election.id in voted
        ):
            changed.append(election)
    return changed


def _erase_from(election: Election, user_id: str, *, voted: bool) -> bool:
    """`voted` tells whether they may have a ballot, so that others aren't read for nothing."""
    alias = ERASED_PREFIX + secrets.token_hex(8)

    def renamed(value):
        return alias if value == user_id else value

    def order_key(key: str) -> str:
        if key.startswith("["):  # one of several ballots of the same person
            kind, voter, occurrence = json.loads(key)
            return json.dumps([kind, renamed(voter), occurrence])
        return renamed(key)

    changed = voted and user_id in election.ballots
    if changed:  # only this one: assigning `ballots` would save every ballot again
        election.ballots[alias] = election.ballots.pop(user_id)
    replacements = {
        "ballot_order": election.ballot_order and [order_key(k) for k in election.ballot_order],
        "procurations": {
            renamed(giver): renamed(holder) for giver, holder in election.procurations.items()
        },
        "proxy_ballots": {
            renamed(holder): {renamed(giver): ballot for giver, ballot in cast.items()}
            for holder, cast in election.proxy_ballots.items()
        },
        "proxy_revocations": {
            renamed(giver): count for giver, count in election.proxy_revocations.items()
        },
        "proxy_declines": {
            renamed(holder): [renamed(giver) for giver in givers]
            for holder, givers in election.proxy_declines.items()
        },
        "option_submitters": {
            name: author for name, author in election.option_submitters.items() if author != user_id
        },
        "candidate_users": {
            name: author for name, author in election.candidate_users.items() if author != user_id
        },
        "creator_id": 0 if str(election.creator_id) == user_id else election.creator_id,
    }
    for name, value in replacements.items():
        if getattr(election, name) != value:
            setattr(election, name, value)
            changed = True
    for item in election.option_submissions:
        if user_id in (item.user_id, item.reviewed_by):
            item.user_id = renamed(item.user_id)
            item.reviewed_by = None if item.reviewed_by == user_id else item.reviewed_by
            changed = True
    return changed
