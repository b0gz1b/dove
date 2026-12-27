"""Changing a poll on the website (#231): what the form shows, and what it asks to change."""

from __future__ import annotations

import copy
import zoneinfo
from collections.abc import Mapping
from datetime import UTC, datetime

import dates
import new_poll
import services
import voting as v
from store import Election

# In minutes. The longest comes first, to write a duration with the smallest number.
UNITS = {"days": 1440, "hours": 60, "minutes": 1}
FIELDS = ("title", "start_date", "start_time", "date", "time", "zone", "length", "unit", "reminder")


def read(form: Mapping) -> dict[str, str]:
    """Read the fields of the form. Anything else in it is ignored."""
    typed = {name: form.get(name, "") for name in FIELDS}
    return {name: text[:new_poll.MAX_TYPED] if isinstance(text, str) else ""
            for name, text in typed.items()}


def shown(e: Election, zone: str) -> dict[str, str]:
    """Return what the form shows before anything is typed."""
    minutes = e.options.get("duration_minutes")
    unit = next((unit for unit, size in UNITS.items() if minutes and not minutes % size), "days")
    start_date, start_time = _moment(e.starts_at, zone)
    date, time = _moment(e.closes_at, zone)
    return {
        "title": e.title, "zone": zone, "reminder": str(e.reminder_minutes or ""),
        "start_date": start_date, "start_time": start_time, "date": date, "time": time,
        "length": f"{minutes // UNITS[unit]}" if minutes else "", "unit": unit,
    }


def reminders(e: Election) -> list[int]:
    """Return the reminders to choose from, with the one that the poll has."""
    return sorted({*new_poll.REMINDERS, *([e.reminder_minutes] if e.reminder_minutes else [])})


def _moment(timestamp: float | None, zone: str) -> tuple[str, str]:
    if timestamp is None:
        return "", ""
    when = datetime.fromtimestamp(timestamp, zoneinfo.ZoneInfo(zone))
    return f"{when:%Y-%m-%d}", f"{when:%H:%M}"


def _is_new(typed: Mapping[str, str], prefix: str, timestamp: float | None) -> bool:
    """Tell whether another time than the poll's was typed. The form doesn't show the seconds."""
    return _moment(timestamp, typed["zone"]) != (typed[f"{prefix}date"], typed[f"{prefix}time"])


def _new_moment(typed: Mapping[str, str], prefix: str) -> float | None:
    return new_poll.closing_time({
        "date": typed[f"{prefix}date"], "time": typed[f"{prefix}time"], "zone": typed["zone"],
    })


def _minutes(typed: Mapping[str, str]) -> int:
    if not typed["length"].strip():
        return 0
    number = new_poll.number(typed["length"].strip())
    if not number or typed["unit"] not in UNITS:
        raise v.BallotError("Write a whole number, 1 or more.")
    return number * UNITS[typed["unit"]]


def changes(e: Election, typed: Mapping[str, str]) -> tuple[dict, new_poll.Errors]:
    """Return what to change, for `services.edit_election`, and what is wrong, by field."""
    found: dict = {}
    errors: new_poll.Errors = {}
    if not e.is_open and typed["title"] != e.title:
        found["title"] = typed["title"]
    typed = dict(typed)
    try:
        typed["zone"] = dates.find_zone(typed["zone"])
    except v.BallotError as error:
        return {}, {"zone": error}
    try:
        if e.is_open:
            if _is_new(typed, "", e.closes_at):
                closes_at = _new_moment(typed, "")
                found |= {"closes_at": closes_at} if closes_at else {"duration_minutes": 0}
        else:
            minutes = _minutes(typed)
            if minutes != (e.options.get("duration_minutes") or 0):
                found["duration_minutes"] = minutes
    except v.BallotError as error:
        errors["date" if e.is_open else "length"] = error
    if e.status in ("draft", "scheduled"):
        try:
            if _is_new(typed, "start_", e.starts_at):
                starts_at = _new_moment(typed, "start_")
                if starts_at is None:
                    raise v.BallotError("Give the date and the time when voting opens.")
                found["start_at"] = datetime.fromtimestamp(starts_at, UTC).isoformat()
        except v.BallotError as error:
            errors["start_date"] = error
    if typed["reminder"] not in ("", *map(str, reminders(e))):
        errors["reminder"] = v.BallotError("Choose a reminder from the list.")
    elif typed["reminder"] and not (typed["date"] if e.is_open else typed["length"].strip()):
        errors["reminder"] = v.BallotError("A reminder needs a closing time.")
    elif typed["reminder"] != str(e.reminder_minutes or ""):
        found["reminder_minutes"] = int(typed["reminder"] or 0)
    _check_together(e, found, errors)
    return found, errors


def _check_together(e: Election, found: dict, errors: new_poll.Errors) -> None:
    """Note what the poll refuses, next to the field that causes it."""
    def refusal(settings: dict) -> v.BallotError | None:
        tried = copy.copy(e)
        tried.options = e.options.copy()
        try:
            services.edit_election(tried, **settings)
        except v.BallotError as error:
            return error
        return None

    fields = {"title": "title", "start_at": "start_date", "closes_at": "date",
              "duration_minutes": "date" if e.is_open else "length"}
    for name, field in fields.items():
        # Without the reminder, which can be what doesn't suit the new closing time.
        error = refusal({name: found[name], "reminder_minutes": 0}) if name in found else None
        if error:
            errors.setdefault(field, error)
    error = None if errors else refusal(found)
    if error:
        errors["reminder"] = error
