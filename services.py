"""Discord-independent election workflows."""
from __future__ import annotations

import time

import voting as v
from store import Election, Store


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
) -> Election:
    spec = v.RULES[rule_key]
    if open_submissions:
        names = v.parse_candidates(candidates) if candidates else []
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
        status="submitting" if open_submissions else "open",
        closes_at=(
            time.time() + duration_minutes * 60
            if duration_minutes and not open_submissions
            else None
        ),
    )
