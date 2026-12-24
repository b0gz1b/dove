"""Discord-independent election workflows."""

from __future__ import annotations

import secrets
import time
from datetime import datetime

import voting as v
from store import Election, Store


def _parse_start_at(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        start_at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise v.BallotError("Start time must be an ISO 8601 date-time with a timezone.") from exc
    if start_at.tzinfo is None or start_at.utcoffset() is None:
        raise v.BallotError("Start time must include a timezone, such as +00:00.")
    timestamp = start_at.timestamp()
    if timestamp <= time.time():
        raise v.BallotError("Start time must be in the future.")
    return timestamp


def build_rule_options(
    spec: v.RuleSpec,
    count: int,
    k: int | None,
    points: str | None,
    max_grade: int,
) -> dict:
    options: dict = {}
    if "k" in spec.needs:
        kk = k or 1
        if kk >= count:
            raise v.BallotError(f"k must be smaller than the number of candidates ({count}).")
        options["k"] = kk
    if "points" in spec.needs:
        if not points:
            raise v.BallotError("This rule needs the `points` option, e.g. `5,3,1`.")
        options["points"] = v.parse_points(points, count)
    if "max_grade" in spec.needs:
        options["max_grade"] = max_grade
    return options


async def create_election(
    election_store: Store,
    *,
    guild_id: int,
    channel_id: int,
    creator_id: int,
    title: str,
    rule_key: str,
    candidates: str | None,
    open_submissions: bool = False,
    k: int | None = None,
    points: str | None = None,
    max_grade: int = 10,
    duration_minutes: int | None = None,
    public_ballots: bool = False,
    dummy: bool = False,
    start_at: str | None = None,
    manual_start: bool = False,
) -> Election:
    spec = v.RULES[rule_key]
    scheduled_start = _parse_start_at(start_at)
    if open_submissions and (scheduled_start is not None or manual_start):
        raise v.BallotError("Start scheduling is only available when option submissions are closed.")
    if manual_start and scheduled_start is not None:
        raise v.BallotError("Choose either a scheduled start time or manual start.")

    if open_submissions:
        names = v.parse_candidates(candidates) if candidates else []
        build_rule_options(spec, 25, k, points, max_grade)
        options = {
            "pending_k": k,
            "pending_points": points,
            "pending_max_grade": max_grade,
            "duration_minutes": duration_minutes,
        }
    else:
        if not candidates:
            raise v.BallotError("Provide candidates or enable open submissions.")
        names = v.parse_candidates(candidates)
        options = build_rule_options(spec, len(names), k, points, max_grade)
        if manual_start or scheduled_start is not None:
            options["duration_minutes"] = duration_minutes

    return await election_store.create(
        guild_id=guild_id,
        channel_id=channel_id,
        creator_id=creator_id,
        title=title,
        rule_key=spec.key,
        ballot_kind=spec.ballot,
        candidates=names,
        options=options,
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
        closes_at=(
            time.time() + duration_minutes * 60
            if duration_minutes and not open_submissions
            and scheduled_start is None and not manual_start
            else None
        ),
        starts_at=scheduled_start,
    )


def is_not_started(election: Election) -> bool:
    return election.status in ("submitting", "nominating", "draft", "scheduled")


def start_election(election: Election, *, now: float | None = None) -> None:
    if election.status in ("submitting", "nominating"):
        if election.pending_options:
            raise v.BallotError("Review or reject all pending options before starting the vote.")
        duration = election.options.get("duration_minutes")
        options = build_rule_options(
            v.RULES[election.rule_key],
            len(election.candidates),
            election.options.get("pending_k"),
            election.options.get("pending_points"),
            election.options.get("pending_max_grade", 10),
        )
    elif election.status in ("draft", "scheduled"):
        duration = election.options.get("duration_minutes")
        options = {
            key: value for key, value in election.options.items() if key != "duration_minutes"
        }
    else:
        raise v.BallotError("This election is not waiting to start.")

    if len(election.candidates) < 2:
        raise v.BallotError("At least two candidates are required before voting can start.")

    election.options = options
    election.closes_at = (
        (time.time() if now is None else now) + duration * 60 if duration else None
    )
    election.starts_at = None
    election.status = "open"


def close_election(election: Election) -> None:
    """Stop the vote and draw the seed that settles ties inside the voting method.

    Drawing it any earlier would let someone who can read it predict who wins ties.
    """
    election.tie_break_seed = secrets.token_hex(16)
    election.status = "closed"


def _drop_proxy(election: Election, giver_id: str) -> str | None:
    """Remove a voter's proxy, with any ballot its holder cast. Return the holder."""
    holder = election.procurations.pop(giver_id, None)
    if holder is not None:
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


def check_proxies_can_change(election: Election) -> None:
    if election.status == "cancelled":
        raise v.BallotError("That election was cancelled.")
    if not election.is_open and not is_not_started(election):
        raise v.BallotError("This election is closed.")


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
        raise v.BallotError("You cannot give your proxy to yourself.")
    if not is_member:
        raise v.BallotError("That user is not a member of this server.")
    if is_bot:
        raise v.BallotError("You cannot give your proxy to a bot.")
    if election.procurations.get(giver_id) == holder_id:
        raise v.BallotError("This person already has your proxy.")
    check_can_give_proxy(election, giver_id, max_revocations)
    if list(election.procurations.values()).count(holder_id) >= max_received:
        raise v.BallotError(
            "This person already holds the maximum number of proxies for this poll."
        )
    seen = {giver_id}
    current = holder_id
    while current is not None:
        if current in seen:
            raise v.BallotError("That proxy assignment would create a cycle.")
        seen.add(current)
        current = election.procurations.get(current)
    previous = _drop_proxy(election, giver_id)
    election.procurations[giver_id] = holder_id
    return previous


def revoke_proxy(election: Election, giver_id: str) -> str:
    """Take back a voter's proxy. Return the person who held it."""
    check_proxies_can_change(election)
    if giver_id not in election.procurations:
        raise v.BallotError("You don't have an active proxy.")
    return _drop_proxy(election, giver_id)
