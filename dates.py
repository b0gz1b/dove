"""Options that are dates, typed in a time zone. Each keeps a plain written name."""

from __future__ import annotations

import functools
import re
import time
import unicodedata
import zoneinfo
from datetime import datetime, timezone

from voting import BallotError, clean_name

_ENGLISH_MONTHS = ("january february march april may june july august september october "
                   "november december").split()
_FRENCH_MONTHS = ("janvier fevrier mars avril mai juin juillet aout septembre octobre novembre "
                  "decembre").split()
_DAYS = [
    "monday tuesday wednesday thursday friday saturday sunday".split(),
    "lundi mardi mercredi jeudi vendredi samedi dimanche".split(),
]
# How names are written, by language.
_WRITTEN = {
    "en": ("Mon Tue Wed Thu Fri Sat Sun".split(),
           "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()),
    "fr": ("lun. mar. mer. jeu. ven. sam. dim.".split(),
           "janv. févr. mars avr. mai juin juill. août sept. oct. nov. déc.".split()),
}

_DATES = (
    r"(?P<year>\d{4})-(?P<month>\d{1,2})-(?P<day>\d{1,2})",
    r"(?P<first>\d{1,2})/(?P<second>\d{1,2})/(?P<year>\d{4})",
    r"(?P<day>\d{1,2})(?:er|st|nd|rd|th)? (?P<name>[a-z]+)\.? (?P<year>\d{4})",
    r"(?P<name>[a-z]+)\.? (?P<day>\d{1,2})(?:st|nd|rd|th)? (?P<year>\d{4})",
)
_TIMES = (
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d\d)| ?h ?(?P<french>\d\d)?)(?: ?(?P<half>[ap])\.?m\.?)?",
    r"(?P<hour>\d{1,2}) ?(?P<half>[ap])\.?m\.?",
)
_PATTERNS = [re.compile(f"{date} {hour}") for date in _DATES for hour in _TIMES]


@functools.cache
def zones() -> dict[str, str]:
    """Return the time zones known here, by their name in lower case."""
    return {name.casefold(): name for name in sorted(zoneinfo.available_timezones())}


def find_zone(text: str) -> str:
    try:
        return zones()[text.strip().casefold()]
    except KeyError:
        raise BallotError("Unknown time zone. Use a name such as `Europe/Paris` or "
                          "`America/Montreal`.") from None


def label(timestamp: float, zone: str, language: str) -> str:
    """Write a date and its time, as in the name of an option."""
    when = datetime.fromtimestamp(timestamp, zoneinfo.ZoneInfo(zone))
    hour = f"{when:%Hh%M}" if language == "fr" else f"{when:%H:%M}"
    return f"{day_label(timestamp, zone, language)} {hour} ({zone})"


def day_label(timestamp: float, zone: str, language: str) -> str:
    """Write a date without its time."""
    when = datetime.fromtimestamp(timestamp, zoneinfo.ZoneInfo(zone))
    days, months = _WRITTEN["fr" if language == "fr" else "en"]
    return f"{days[when.weekday()]} {when.day} {months[when.month - 1]} {when.year}"


def _number_of(word: str, *names: list[str]) -> int | None:
    """Return the position of the only month or day that `word` begins, if there is one."""
    found = {
        number for language in names for number, name in enumerate(language)
        if len(word) >= 3 and name.startswith(word)
    }
    return found.pop() if len(found) == 1 else None


def _match(text: str):
    for pattern in _PATTERNS:
        match = pattern.fullmatch(text)
        if match:
            return match
    return None


def _shown(line: str) -> str:
    return clean_name(line).replace("`", "'").replace("*", "")[:40]


def _day_and_month(first: int, second: int, language: str, line: str) -> tuple[int, int]:
    if language == "fr" or first > 12 or first == second:
        return first, second
    if second > 12:
        return second, first
    raise BallotError(f"“{_shown(line)}” can be read two ways. Write the month in words, or the "
                      "date like `2027-01-09`.")


def parse_date(
    line: str, zone: str, language: str, typed_in: str | None = None
) -> tuple[str, int]:
    """Read one date and time, in French or in English. Return its name and its timestamp.

    `language` writes the name. `typed_in` is the language of the person who typed the date, if it
    may differ: `03/04` is only read as 3 April if both are French.
    """
    unreadable = BallotError(f"Couldn't read “{_shown(line)}” as a date and a time. Write it "
                             "like `2027-01-09 20:00`.")
    text = unicodedata.normalize("NFD", clean_name(line).casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    written_zone = re.search(r"\(([^()]*)\)$", text)
    if written_zone:
        if written_zone[1].strip() != zone.casefold():
            raise BallotError(f"“{_shown(line)}” names another time zone. All dates of a poll "
                              "are in the same one.")
        text = text[:written_zone.start()]
    text = re.sub(r"(?<=\d)t(?=\d)", " ", text.replace(",", " "))
    text = " ".join(word for word in text.split() if word not in ("a", "at"))
    weekday = None
    match = _match(text)
    if match is None:  # it may start with a day of the week
        first_word, _, rest = text.partition(" ")
        weekday = _number_of(first_word.rstrip("."), *_DAYS)
        match = None if weekday is None else _match(rest)
    if match is None:
        raise unreadable
    parts = match.groupdict()

    if parts.get("first"):
        day, month = _day_and_month(int(parts["first"]), int(parts["second"]),
                                    language if typed_in in (None, language) else "en", line)
    else:
        day = int(parts["day"])
        if parts.get("name"):
            number = _number_of(parts["name"], _ENGLISH_MONTHS, _FRENCH_MONTHS)
            if number is None:
                raise unreadable
            month = number + 1
        else:
            month = int(parts["month"])
    hour = int(parts["hour"])
    if parts.get("half"):
        if not 1 <= hour <= 12:
            raise unreadable
        hour = hour % 12 + (12 if parts["half"] == "p" else 0)
    try:
        year = int(parts["year"])
        if not 1970 <= year <= 2200:
            raise unreadable
        naive = datetime(year, month, day, hour,
                         int(parts.get("minute") or parts.get("french") or 0))
    except ValueError:
        raise unreadable from None

    if weekday is not None and weekday != naive.weekday():
        raise BallotError(f"In “{_shown(line)}”, the date doesn't fall on that day of the week.")
    local = zoneinfo.ZoneInfo(zone)
    early, late = (naive.replace(tzinfo=local, fold=fold) for fold in (0, 1))
    if early.astimezone(timezone.utc).astimezone(local).replace(tzinfo=None) != naive:
        raise BallotError(f"“{_shown(line)}” doesn't exist in this time zone, as clocks skip "
                          "that hour. Choose another time.")
    if early.utcoffset() != late.utcoffset():
        raise BallotError(f"“{_shown(line)}” happens twice in this time zone, as clocks go "
                          "back. Choose another time.")
    timestamp = int(early.timestamp())
    if timestamp <= time.time():
        raise BallotError(f"“{_shown(line)}” is in the past.")
    return label(timestamp, zone, language), timestamp


def parse_dates(
    text: str, zone: str, language: str, typed_in: str | None = None
) -> dict[str, int]:
    """Read dates typed one per line. Return the timestamp of each, under its name."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not 2 <= len(lines) <= 25:
        raise BallotError("Give between 2 and 25 options, one per line.")
    result: dict[str, int] = {}
    for line in lines:
        name, timestamp = parse_date(line, zone, language, typed_in)
        if timestamp in result.values():
            raise BallotError(f"**{name}** is listed twice.")
        result[name] = timestamp
    return result


def time_of(date_options: dict, name: str) -> int | None:
    """Return the timestamp of an option of a poll about dates.

    None if the name doesn't write that time: a version that doesn't know dates may have renamed
    options.
    """
    try:
        zone, timestamp = date_options["zone"], date_options["times"][name]
        if name in (label(timestamp, zone, "en"), label(timestamp, zone, "fr")):
            return timestamp
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        pass
    return None
