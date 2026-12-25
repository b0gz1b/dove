"""
Tell whether another tie-break draw would change the result of an elimination method.

Instead of trying whole tie-break orders, this follows every option that a draw could remove,
and visits each set of remaining options once. It only decides what to say under the results:
whalrus still does the count. Options are the bits of an integer.
"""
from __future__ import annotations

import math
from collections import Counter
from itertools import combinations

ELIMINATION_RULES = {"irv", "two_round", "coombs", "baldwin"}

# Bound on the search, as (sets of remaining options visited) x (distinct ballots + options):
# 25 options allow millions of sets. It is about a second of work. Beyond it, the caller only
# tries a few other draw orders, which may miss a rare case.
MAX_SEARCH_WORK = 1_000_000


def _bits(mask: int):
    while mask:
        bit = mask & -mask
        yield bit
        mask ^= bit


class Search:
    """The ties of one count. `ballots` are rankings that include every option."""

    def __init__(self, rule_key: str, ballots: list, options: list[str], rules_version: int):
        self.rule_key = rule_key
        self.split = rules_version >= 1
        self.bit = {c: 1 << i for i, c in enumerate(options)}
        self.full = (1 << len(options)) - 1
        # Each distinct ballot, as the masks of its levels, with how many times it was cast
        self.ballots = list(Counter(
            tuple(sum(self.bit[c] for c in level) for level in ballot) for ballot in ballots
        ).items())
        self.total = len(ballots)
        self.unit = math.lcm(*range(1, len(options) + 1))  # one vote, so that shares are whole
        if rule_key == "baldwin":
            self.points = self._pairwise()

    def _pairwise(self) -> dict[int, dict[int, int]]:
        """Borda points of each option against each other one: 2 per ballot above, 1 per tie."""
        points = {c: {d: 0 for d in _bits(self.full)} for c in _bits(self.full)}
        for levels, count in self.ballots:
            below = self.full
            for level in levels:
                below &= ~level
                for c in _bits(level):
                    for d in _bits(below):
                        points[c][d] += 2 * count
                    for d in _bits(level & ~c):
                        points[c][d] += count
        return points

    def _firsts(self, remaining: int) -> tuple[dict[int, int], int, int]:
        """Return the first choices of each remaining option, the votes of the ballots that tie
        them all (since version 1), and the options that are first on some other ballot."""
        votes = dict.fromkeys(_bits(remaining), 0)
        shared = listed = 0
        for levels, count in self.ballots:
            for level in levels:
                top = level & remaining
                if top:
                    break
            if self.split and top == remaining:
                shared += count * self.unit
                continue
            listed |= top
            size = top.bit_count()
            if size == 1 or self.split:
                for c in _bits(top):
                    votes[c] += count * self.unit // size
        return votes, shared, listed

    def _lasts(self, remaining: int) -> dict[int, int]:
        """Return the votes against each remaining option, split between those tied for last."""
        votes = dict.fromkeys(_bits(remaining), 0)
        for levels, count in self.ballots:
            for level in reversed(levels):
                last = level & remaining
                if last:
                    break
            for c in _bits(last):
                votes[c] += count * self.unit // last.bit_count()
        return votes

    def _winner(self, remaining: int) -> int:
        """Return the option that wins whatever happens next, if it is already known, else 0."""
        if remaining.bit_count() == 1:
            return remaining
        if self.rule_key == "baldwin":  # an option that beats all others is never eliminated
            for c in _bits(remaining):
                if all(self.points[c][d] > self.total for d in _bits(remaining & ~c)):
                    return c
        elif self.rule_key == "irv" or self.split:  # Coombs only stops at a majority since 1
            votes, shared, _ = self._firsts(remaining)
            size = len(votes)
            for c, first in votes.items():
                if 2 * (first * size + shared) > self.total * self.unit * size:
                    return c
        return 0

    def _step(self, remaining: int) -> tuple[list[int], int]:
        """Return the options tied to be eliminated next, and those that can be removed all at
        once because every draw removes them first, without moving any vote (IRV)."""
        if self.rule_key == "irv":
            votes, _, listed = self._firsts(remaining)
            worst = min(votes.values())
            tied = [c for c, score in votes.items() if score == worst]
            dead = remaining & ~listed
            if dead and dead != remaining and sum(tied) == dead:
                return tied, dead
        elif self.rule_key == "coombs":
            votes = self._lasts(remaining)
            worst = max(votes.values())
            tied = [c for c, score in votes.items() if score == worst]
        else:
            scores = {c: sum(self.points[c][d] for d in _bits(remaining & ~c))
                      for c in _bits(remaining)}
            worst = min(scores.values())
            tied = [c for c, score in scores.items() if score == worst]
        return tied, 0

    def _twins(self) -> dict[int, int]:
        """Group options that every ballot ties: swapping them changes nothing."""
        groups: dict[tuple, int] = {}
        for c in _bits(self.full):
            key = tuple(next(i for i, level in enumerate(levels) if level & c)
                        for levels, _ in self.ballots)
            groups[key] = groups.get(key, 0) | c
        return {c: group for group in groups.values() for c in _bits(group)}

    def _finalists(self) -> list[int]:
        """Return every pair of options that a draw could send to the runoff."""
        if self.full.bit_count() <= 2:
            return [self.full]
        votes = self._firsts(self.full)[0]
        second = sorted(votes.values())[-2]
        above = sum(c for c, score in votes.items() if score > second)
        tied = [c for c, score in votes.items() if score == second]
        return [above | sum(chosen) for chosen in combinations(tied, 2 - above.bit_count())]

    def other_order(self, winners: list[str]) -> bool:
        """Tell whether some draw changes the order shown under the results. Only call this when
        every draw gives these winners. It needs no bound."""
        if self.rule_key == "two_round":  # other finalists, other first places
            return len(self._finalists()) > 1
        if self.rule_key == "coombs" and self.split:
            return self._elimination_order(self.full, self.bit[winners[0]], {}) is None
        # The order is that of the eliminations, so any tie along the way changes it
        remaining = self.full
        while remaining.bit_count() > 1:
            tied = self._step(remaining)[0]
            if len(tied) > 1:
                return True
            remaining &= ~tied[0]
        return False

    def _elimination_order(self, remaining: int, winner: int, known: dict) -> tuple | None:
        """Return the order in which the options other than `winner` are eliminated, or None
        if it depends on the draw. Coombs moves a majority winner to the top (since version 1),
        so a tie between the winner and one other option may not change anything."""
        if remaining.bit_count() == 1:
            return () if remaining == winner else (remaining,)
        if remaining not in known:
            tied = self._step(remaining)[0]
            orders = set()
            if sum(c != winner for c in tied) < 2:  # else two options can swap places
                for c in tied:
                    rest = self._elimination_order(remaining & ~c, winner, known)
                    orders.add(rest if rest is None or c == winner else (c, *rest))
            known[remaining] = orders.pop() if len(orders) == 1 else None
        return known[remaining]

    def other_winner(self, winners: list[str]) -> bool | None:
        """Tell whether some draw gives other winners, or None if the search is too long."""
        actual = sum(self.bit[c] for c in winners)
        if self.rule_key == "two_round":
            for pair in self._finalists():
                votes = self._firsts(pair)[0]
                best = max(votes.values())
                if sum(c for c, score in votes.items() if score == best) != actual:
                    return True
            return False
        twins = self._twins()
        if twins[actual] != actual:
            return True
        cost = len(self.ballots) + len(self.bit)
        work = 0
        seen = {self.full}
        stack = [self.full]
        while stack:
            remaining = stack.pop()
            work += cost
            if work > MAX_SEARCH_WORK:
                return None
            winner = self._winner(remaining)
            if winner:
                if winner != actual:
                    return True
                continue
            tied, dead = self._step(remaining)
            if dead:
                following = [remaining & ~dead]
            else:  # removing one twin or the other leads to the same winners, up to a swap
                following = [remaining & ~c for c in {twins[c]: c for c in tied}.values()]
            for after in following:
                if after not in seen:
                    seen.add(after)
                    stack.append(after)
        return False
